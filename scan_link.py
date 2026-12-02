#!/usr/bin/env python3
"""Paste a YouTube link (or a local video file) and get participant presence rows.

MeetPresence web and command-line tool.

Examples
--------
    .venv/bin/python scan_link.py "https://youtu.be/VIDEOID"
    .venv/bin/python scan_link.py "https://www.youtube.com/watch?v=VIDEOID"
    .venv/bin/python scan_link.py --list new-links.txt
    .venv/bin/python scan_link.py --local recording.mp4

The first run downloads a temporary copy, scans, then deletes the video;
later runs reuse the cached scan. Every run rebuilds one cumulative details
CSV and one summary CSV, seeded with the already-reviewed recordings in
output/reviewed_batch_12.json.

This is an OCR estimate of visible main-tile time, not an attendance record.
Overview contact sheets are written next to the scans for a quick visual check.
"""

import argparse
from math import ceil
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from batch_scan import scan_one
from keyframes import visible_roll
from review import (
    ROOT, ffmpeg_path, is_judge, name_key, parse_source, read_sources, timestamp, write_csv,
)
from session_report import DETAIL_FIELDS, SUMMARY_FIELDS, build_report


WORK_DEFAULT = ROOT / "output" / "auto"
TITLE_NOISE = re.compile(r"(?i)(?:^|[\s|\-–—])tds(?:$|[\s|\-–—])")


def clean_title(title):
    """Drop the course acronym from a recording title; keep the rest."""
    cleaned = TITLE_NOISE.sub(" ", title or "")
    cleaned = re.sub(r"^[\s|\-–—]+|[\s|\-–—]+$", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned or (title or "Untitled recording")
SEED_DEFAULT = ROOT / "output" / "reviewed_batch_12.json"
DETAILS_DEFAULT = Path.home() / "Downloads" / "MeetPresence-details.csv"
SUMMARY_DEFAULT = Path.home() / "Downloads" / "MeetPresence-summary.csv"


def run(command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"command failed: {command[0]}")
    return result


def ytdlp(arguments):
    command = [
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
        "--no-progress", "--socket-timeout", "20", "--retries", "2",
    ]
    if shutil.which("node"):
        command += ["--js-runtimes", "node"]
    return run([*command, *map(str, arguments)])


def metadata(source):
    """Return (title, duration_seconds or None) without downloading the media."""
    if source.local_path is not None:
        return source.local_path.stem, None
    output = ytdlp([
        "--skip-download", "--print", "%(title)s\t%(duration)s", source.value,
    ]).stdout.strip().splitlines()
    line = output[-1] if output else ""
    parts = line.split("\t")
    title = " ".join(parts[0].split()) if parts else source.key
    duration = None
    if len(parts) > 1:
        try:
            duration = float(parts[1])
        except ValueError:
            pass
    return title, duration


def media_duration(path):
    result = subprocess.run(
        [ffmpeg_path(), "-hide_banner", "-i", str(path)],
        capture_output=True, text=True,
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        raise RuntimeError(f"could not read duration of {path.name}")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def download_media(source, work):
    """Download into a temporary folder; the caller deletes it after scanning."""
    folder = work / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob(f"{source.key}.media.*"):
        old.unlink()
    print("  downloading (video only, <=720p, temporary) ...", flush=True)
    try:
        ytdlp([
            "-f",
            "bestvideo[height<=720][ext=mp4][protocol=https]/"
            "best[height<=720][ext=mp4][protocol=https]/best[height<=720]",
            "-o", folder / f"{source.key}.media.%(ext)s", source.value,
        ])
    except Exception:
        for leftover in folder.glob(f"{source.key}.media.*"):
            leftover.unlink(missing_ok=True)
        raise
    files = [p for p in folder.glob(f"{source.key}.media.*") if p.suffix != ".part"]
    if len(files) != 1:
        raise RuntimeError("yt-dlp did not produce exactly one video file")
    return files[0]


def ensure_scan(source, work, refresh, keep_media, duration):
    """Return (scan_data, duration). Cached scans need no download at all.

    A downloaded video is deleted immediately after the scan unless
    --keep-media is given. Local input files are never deleted.
    """
    folder = work / "scans"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{source.key}.scan.json"
    if not refresh and target.is_file():
        data = json.loads(target.read_text(encoding="utf-8"))
        if duration is None and data["track"]:
            duration = data["track"][-1][0]
        return data, duration

    temporary = source.local_path is None
    media = download_media(source, work) if temporary else source.local_path
    try:
        if duration is None:
            duration = media_duration(media)
        for old in folder.glob(f"{source.key}.overview-*.jpg"):
            old.unlink()
        summary = scan_one(source.key, {"path": str(media), "duration_seconds": duration}, folder)
        print(f"  scanned: {summary}", flush=True)
    finally:
        if temporary and not keep_media:
            media.unlink(missing_ok=True)
    return json.loads(target.read_text(encoding="utf-8")), duration


def build_record(source, scan, title, duration, excludes):
    excluded = {name_key(name) for name in excludes}
    names = [
        item for item in scan["names"]
        if not is_judge(item["name"]) and name_key(item["name"]) not in excluded
    ]
    rolls = []
    for candidate in scan.get("roll_candidates", []):
        name, roll = candidate["name"], candidate["roll"]
        if (
            not name or is_judge(name) or name_key(name) in excluded
            or visible_roll(roll) != roll
        ):
            continue
        sample = candidate["examples"][0] if candidate["examples"] else 0
        rolls.append((name, roll, sample, "main tile"))
    gap = scan.get("max_gap") or 0
    return {
        "video_url": source.value,
        "video_title": clean_title(title),
        "duration_seconds": round(duration),
        "method": f"automatic main-tile scan (keyframes, up to {ceil(gap)} seconds apart)",
        "main_tile_observations": names,
        "sightings": [],
        "roll_checks": rolls,
    }


def load_records(work, seed, use_seed):
    records = {}
    if use_seed and seed.is_file():
        for record in json.loads(seed.read_text(encoding="utf-8")):
            key = parse_source(record["video_url"], Path.cwd()).key
            records[key] = record
    folder = work / "records"
    folder.mkdir(parents=True, exist_ok=True)
    for path in sorted(folder.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        key = parse_source(record["video_url"], Path.cwd()).key
        records[key] = record
    return records


def show_one(details, source):
    rows = [row for row in details if row["video_url"] == source.value]
    rows.sort(key=lambda row: -float(row.get("estimated_main_tile_minutes") or 0))
    people = [row for row in rows if row["participant_name"] or row["roll_number_shown_in_this_video"]]
    if not people:
        print("  No readable non-judge main-tile name found.")
        return 0
    print(f"  {'name':34} {'roll':13} {'min':>6}  {'first':8}  {'last':8}")
    over = 0
    for row in people:
        minutes = row.get("estimated_main_tile_minutes") or "-"
        if row["evidence_status"] == "estimated_main_tile_at_least_15m":
            over += 1
        print(
            f"  {(row['participant_name'] or '(roll only)')[:34]:34.34} "
            f"{row['roll_number_shown_in_this_video']:13} {minutes:>6}  "
            f"{row.get('first_seen', ''):8}  {row.get('last_seen', ''):8}"
        )
    return over


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("links", nargs="*", help="YouTube link(s) or local video file(s)")
    parser.add_argument("--list", type=Path, help="file with one link/path per line")
    parser.add_argument("--local", action="append", default=[], help="local video file (repeatable)")
    parser.add_argument("--work", type=Path, default=WORK_DEFAULT, help="media/scan cache directory")
    parser.add_argument("--details", type=Path, default=DETAILS_DEFAULT)
    parser.add_argument("--summary", type=Path, default=SUMMARY_DEFAULT)
    parser.add_argument("--seed", type=Path, default=SEED_DEFAULT, help="earlier reviewed recordings JSON")
    parser.add_argument("--no-seed", action="store_true", help="report only recordings scanned by this tool")
    parser.add_argument("--refresh", action="store_true", help="rescan even if a cached scan exists")
    parser.add_argument("--keep-media", action="store_true", help="keep the downloaded video after scanning")
    parser.add_argument("--exclude", action="append", default=[], help="extra display name to ignore (repeatable)")
    args = parser.parse_args()

    values = [*args.links, *args.local]
    if not values and not args.list:
        parser.error("give a link, --local FILE, or --list FILE")
    try:
        sources, bad = read_sources(values, args.list)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for entry in bad:
        print(f"skip: {entry}")
    if not sources:
        parser.error("no usable links or files")

    args.work.mkdir(parents=True, exist_ok=True)
    records_folder = args.work / "records"
    records_folder.mkdir(parents=True, exist_ok=True)

    failed = bool(bad)
    for index, source in enumerate(sources, 1):
        print(f"[{index}/{len(sources)}] {source.key}  {source.value}", flush=True)
        try:
            title, duration = metadata(source)
            scan, duration = ensure_scan(
                source, args.work, args.refresh, args.keep_media, duration,
            )
            record = build_record(source, scan, title, duration, args.exclude)
            (records_folder / f"{source.key}.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            print(f"  title: {title}  ({timestamp(round(duration))})")
            single_details, _ = build_report([record])
            over = show_one(single_details, source)
            print(f"  => {over} person(s) at/over 15 minutes in this recording")
            overviews = sorted((args.work / "scans").glob(f"{source.key}.overview-*.jpg"))
            if overviews:
                print(f"  overview sheets: {overviews[0].parent} ({len(overviews)} page(s))")
            suspicious = [
                item["name"] for item in record["main_tile_observations"]
                if any(token in name_key(item["name"]) for token in ("anand", "anant", "ananda"))
            ]
            for name in suspicious:
                print(f"  ! possible judge-tile OCR, check overview: {name}")
        except Exception as exc:  # one bad link must not stop the rest
            failed = True
            print(f"  FAILED: {exc}", flush=True)

    records = load_records(args.work, args.seed, not args.no_seed)
    if not records:
        print("nothing to report")
        return 1
    details, summary = build_report(list(records.values()))
    args.details.parent.mkdir(parents=True, exist_ok=True)
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    write_csv(args.details, DETAIL_FIELDS, details)
    write_csv(args.summary, SUMMARY_FIELDS, summary)

    print(f"\nCumulative: {len(records)} recordings, {len(details)} detail rows, {len(summary)} people/rolls")
    print(f"  details: {args.details}")
    print(f"  summary: {args.summary}")
    print("\nTop 5 by total visible main-tile time:")
    for row in summary[:5]:
        print(
            f"  {row['participant_name'][:36]:36.36} "
            f"{row['total_estimated_main_tile_minutes_across_recordings']:>6} min  "
            f"{row['recordings_seen']:>2} recording(s)  {row['fifteen_minute_result']}"
        )
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
