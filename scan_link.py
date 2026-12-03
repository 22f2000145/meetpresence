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
from datetime import date
from math import ceil
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlparse

from batch_scan import scan_one
from keyframes import visible_roll
from review import (
    ROOT, THRESHOLD_MINUTES, ffmpeg_path, is_judge, name_key, parse_source, timestamp,
)
from session_report import MAIN_STATUS, QUALIFIED_COUNT, build_report, session_date, write_reports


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
PER_VIDEO_DEFAULT = Path.home() / "Downloads" / "MeetPresence-per-video"


DOWNLOAD_ATTEMPTS = 3
STALE_TEMP_SECONDS = 6 * 3600


def run(command, timeout=None):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{command[0]} timed out after {timeout} seconds") from None
    if result.returncode:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"command failed: {command[0]}")
    return result


def retry(action, what, attempts=DOWNLOAD_ATTEMPTS):
    """Retry a network step; YouTube errors are often transient."""
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except Exception as exc:
            if attempt == attempts:
                raise RuntimeError(f"{what} failed after {attempts} attempts: {exc}") from exc
            print(f"  {what} failed ({exc}); retrying ({attempt + 1}/{attempts}) ...", flush=True)
            time.sleep(3 * attempt)


def ytdlp(arguments, timeout=None):
    command = [
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
        "--no-progress", "--socket-timeout", "20", "--retries", "2",
    ]
    if shutil.which("node"):
        command += ["--js-runtimes", "node"]
    return run([*command, *map(str, arguments)], timeout=timeout)


def metadata(source):
    """Return (title, duration_seconds or None, upload_date YYYYMMDD or "") without downloading."""
    if source.local_path is not None:
        return source.local_path.stem, None, ""
    output = retry(lambda: ytdlp([
        "--skip-download", "--print", "%(title)s\t%(duration)s\t%(upload_date)s", source.value,
    ], timeout=180), "reading the video details").stdout.strip().splitlines()
    line = output[-1] if output else ""
    parts = line.split("\t")
    title = " ".join(parts[0].split()) if parts and parts[0].strip() not in {"", "NA"} else source.key
    duration = None
    if len(parts) > 1:
        try:
            duration = float(parts[1])
        except ValueError:
            pass
    if duration is not None and duration <= 0:
        duration = None
    date = parts[2].strip() if len(parts) > 2 and re.fullmatch(r"\d{8}", parts[2].strip()) else ""
    return title, duration, date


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


YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL_PATH = re.compile(r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)(?:/([a-z]+))?/?$")


def split_links(text):
    """Links pasted any way: one per line, or separated by spaces or commas."""
    return [part for part in re.split(r"[\s,]+", text or "") if part]


def collection_urls(value):
    """Listing URLs for a channel or playlist link, or None for anything else."""
    url = urlparse(value)
    if url.scheme not in {"http", "https"} or (url.hostname or "").lower() not in YOUTUBE_HOSTS:
        return None
    if url.path.rstrip("/") == "/playlist" and parse_qs(url.query).get("list"):
        return [value]
    match = CHANNEL_PATH.match(url.path)
    if not match:
        return None
    base = f"https://www.youtube.com/{match[1]}"
    tab = match[2] or ""
    if tab in {"", "featured", "home"}:
        return [f"{base}/videos", f"{base}/streams"]  # uploads and past live streams
    if tab == "live":
        tab = "streams"
    if tab not in {"videos", "streams"}:
        raise ValueError(f"use the channel's Videos or Live tab, not /{tab}")
    return [f"{base}/{tab}"]


def list_collection(value):
    """[{id, url, title, date}] for every finished video in a channel or playlist."""
    found, errors = {}, []
    for listing in collection_urls(value):
        try:
            output = retry(lambda: ytdlp([
                "--flat-playlist", "--extractor-args", "youtubetab:approximate_date",
                "--print", "%(id)s\t%(live_status)s\t%(upload_date)s\t%(title)s", listing,
            ], timeout=600), "listing videos").stdout
        except RuntimeError as exc:
            errors.append(str(exc))  # e.g. a channel with no Live tab
            continue
        for line in output.splitlines():
            parts = line.split("\t", 3)
            if len(parts) < 4 or not VIDEO_ID.fullmatch(parts[0]) or parts[1] in {"is_upcoming", "is_live"}:
                continue
            found.setdefault(parts[0], (" ".join(parts[3].split()), parts[2]))
    if not found and errors:
        raise RuntimeError(errors[0])
    return [{
        # Date in the title first; otherwise YouTube's approximate upload date.
        "id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": title,
        "date": session_date({"title": title, "upload_date": uploaded}),
    } for vid, (title, uploaded) in found.items()]


def parse_day(text):
    """YYYY-MM-DD (or YYYYMMDD) to YYYYMMDD."""
    try:
        return date.fromisoformat(text.strip()).strftime("%Y%m%d")
    except ValueError:
        raise ValueError(f"use a date like 2026-10-01, not {text!r}") from None


def keep_video(item, since="", match=""):
    """Filters for channel/playlist items. Undated videos pass a date filter."""
    if match and match.casefold() not in item["title"].casefold():
        return False
    return not (since and item["date"] and item["date"] < since)


def expand_links(entries, since="", match="", youtube_only=False):
    """entries: [(value, base_dir, where)]. Returns (sources, bad, listed).

    Channel and playlist links become their videos (filtered by since/match);
    plain links and files are kept as they are. Duplicates are dropped.
    """
    sources, bad, listed = {}, [], 0
    for value, base, where in entries:
        try:
            collection = collection_urls(value)
            if collection is not None:
                items = list_collection(value)
                kept = [item for item in items if keep_video(item, since, match)]
                listed += len(items)
                print(f"{where}: {len(items)} videos in {value}; {len(kept)} match the filters", flush=True)
                for item in kept:
                    source = parse_source(item["url"], base)
                    sources.setdefault(source.key, source)
                continue
            if youtube_only and (urlparse(value).hostname or "").lower() not in YOUTUBE_HOSTS:
                raise ValueError("not a YouTube link")
            source = parse_source(value, base)
            sources.setdefault(source.key, source)
        except (ValueError, RuntimeError) as exc:
            bad.append(f"{where}: {value}: {exc}")
    return list(sources.values()), bad, listed


def sweep_stale_media(work, older_than=STALE_TEMP_SECONDS):
    """Delete temporary downloads left behind by a crashed or killed run."""
    folder = work / "tmp"
    if not folder.is_dir():
        return 0
    now, removed = time.time(), 0
    for entry in folder.iterdir():
        try:
            if now - entry.stat().st_mtime < older_than:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed += not entry.exists()
        except OSError:
            pass
    return removed


def delete_media_folder(folder):
    """Delete a temporary download folder and confirm nothing is left."""
    for _ in range(3):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            print("  temporary video deleted", flush=True)
            return True
        time.sleep(1)
    print(f"  ! could not delete temporary video folder {folder}", flush=True)
    return False


def download_media(source, folder):
    """Download into a private temporary folder; the caller deletes the folder."""
    pattern = f"{source.key}.media.*"

    def attempt():
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.iterdir():  # partial files from a failed attempt
            if old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
            else:
                old.unlink(missing_ok=True)
        ytdlp([
            "-f",
            "bestvideo[height<=720][ext=mp4][protocol=https]/"
            "best[height<=720][ext=mp4][protocol=https]/best[height<=720]/"
            "bestvideo[height<=1080]/best",
            "--no-part", "-o", folder / f"{source.key}.media.%(ext)s", source.value,
        ], timeout=3 * 3600)
        files = [
            p for p in folder.glob(pattern)
            if p.is_file() and p.suffix not in {".part", ".ytdl"} and p.stat().st_size > 0
        ]
        if len(files) != 1:
            raise RuntimeError("yt-dlp did not produce exactly one video file")
        return files[0]

    print("  downloading (video only, <=720p, temporary) ...", flush=True)
    return retry(attempt, "download")


def load_scan(target):
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("track") or not isinstance(data.get("names"), list):
        return None
    return data


def ensure_scan(source, work, refresh, keep_media, duration):
    """Return (scan_data, duration). Cached scans need no download at all.

    A downloaded video lives in its own temporary folder, which is deleted
    as soon as the scan finishes or fails, unless --keep-media is given.
    Local input files are never deleted.
    """
    folder = work / "scans"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{source.key}.scan.json"
    if not refresh and target.is_file():
        data = load_scan(target)
        if data is not None:
            if duration is None:
                duration = data["track"][-1][0]
            return data, duration
        print("  cached scan is unreadable; scanning again", flush=True)
        target.unlink(missing_ok=True)

    temporary = source.local_path is None
    media_folder = None
    try:
        if temporary:
            (work / "tmp").mkdir(parents=True, exist_ok=True)
            media_folder = Path(tempfile.mkdtemp(prefix=f"{source.key}-", dir=work / "tmp"))
            media = download_media(source, media_folder)
        else:
            media = source.local_path
        if duration is None:
            duration = media_duration(media)
        else:
            # Trust the file over the website when they disagree (e.g. a trimmed upload).
            try:
                duration = min(duration, media_duration(media))
            except RuntimeError:
                pass
        for old in folder.glob(f"{source.key}.overview-*.jpg"):
            old.unlink(missing_ok=True)
        summary = scan_one(source.key, {"path": str(media), "duration_seconds": duration}, folder)
        print(f"  scanned: {summary}", flush=True)
    finally:
        if media_folder is not None:
            if keep_media:
                print(f"  kept video: {media_folder}", flush=True)
            else:
                delete_media_folder(media_folder)
    data = load_scan(target)
    if data is None:
        raise RuntimeError("the scan finished but its result could not be read")
    return data, duration


def build_record(source, scan, title, duration, excludes, upload_date=""):
    excluded = {name_key(name) for name in excludes}
    names = [
        item for item in scan.get("names") or ()
        if item.get("name") and not is_judge(item["name"]) and name_key(item["name"]) not in excluded
    ]
    rolls = []
    for candidate in scan.get("roll_candidates") or ():
        name, roll = candidate.get("name") or "", candidate.get("roll") or ""
        if (
            not name or is_judge(name) or name_key(name) in excluded
            or visible_roll(roll) != roll
        ):
            continue
        sample = (candidate.get("examples") or [0])[0]
        rolls.append((name, roll, sample, "main tile"))
    gap = scan.get("max_gap") or 0
    return {
        "video_url": source.value,
        "video_title": clean_title(title),
        "upload_date": upload_date,
        "duration_seconds": round(duration or 0),
        "method": f"automatic main-tile scan (keyframes, up to {ceil(gap)} seconds apart)",
        "main_tile_observations": names,
        "sightings": [],
        "roll_checks": rolls,
    }


def load_records(work, seed, use_seed):
    records = {}
    if use_seed and seed.is_file():
        try:
            seeded = json.loads(seed.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"warning: skipping unreadable seed file {seed}: {exc}", file=sys.stderr)
            seeded = []
        for record in seeded if isinstance(seeded, list) else ():
            try:
                records[parse_source(record["video_url"], Path.cwd()).key] = record
            except (ValueError, KeyError, TypeError):
                continue
    folder = work / "records"
    folder.mkdir(parents=True, exist_ok=True)
    for path in sorted(folder.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            key = parse_source(record["video_url"], Path.cwd()).key
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"warning: skipping unreadable record {path.name}: {exc}", file=sys.stderr)
            continue
        records[key] = record
    return records


def save_record(folder, source, record):
    folder.mkdir(parents=True, exist_ok=True)
    pending = folder / f".{source.key}.json.tmp"
    pending.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(folder / f"{source.key}.json")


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
        if row["evidence_status"] == MAIN_STATUS:
            over += 1
        print(
            f"  {(row['participant_name'] or '(roll only)')[:34]:34.34} "
            f"{row['roll_number_shown_in_this_video']:13} {minutes:>6}  "
            f"{row.get('first_seen', ''):8}  {row.get('last_seen', ''):8}"
        )
    return over


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("links", nargs="*", help="YouTube video, playlist or channel link(s), or local video file(s)")
    parser.add_argument("--list", type=Path, help="file with links/paths (one per line, or separated by spaces)")
    parser.add_argument("--since", help="channel/playlist: only sessions on or after this date (YYYY-MM-DD)")
    parser.add_argument("--match", default="", help="channel/playlist: only titles containing this text")
    parser.add_argument("--dry-run", action="store_true", help="list the videos that would be scanned, then stop")
    parser.add_argument("--local", action="append", default=[], help="local video file (repeatable)")
    parser.add_argument("--work", type=Path, default=WORK_DEFAULT, help="media/scan cache directory")
    parser.add_argument("--details", type=Path, default=DETAILS_DEFAULT)
    parser.add_argument("--summary", type=Path, default=SUMMARY_DEFAULT)
    parser.add_argument("--per-video", type=Path, default=PER_VIDEO_DEFAULT, help="folder for one CSV per video")
    parser.add_argument("--seed", type=Path, default=SEED_DEFAULT, help="earlier reviewed recordings JSON")
    parser.add_argument("--no-seed", action="store_true", help="report only recordings scanned by this tool")
    parser.add_argument("--refresh", action="store_true", help="rescan even if a cached scan exists")
    parser.add_argument("--keep-media", action="store_true", help="keep the downloaded video after scanning")
    parser.add_argument("--exclude", action="append", default=[], help="extra display name to ignore (repeatable)")
    parser.add_argument("--report-only", action="store_true",
                        help="rebuild the CSVs from saved records; no download or YouTube access")
    args = parser.parse_args()

    values = [*args.links, *args.local]
    if not values and not args.list and not args.report_only:
        parser.error("give a link, --local FILE, or --list FILE (or --report-only)")
    entries = [(value, Path.cwd(), "argument") for value in values]
    since = ""
    try:
        if args.since:
            since = parse_day(args.since)
        if args.list:
            for number, line in enumerate(args.list.read_text(encoding="utf-8-sig").splitlines(), 1):
                if not line.lstrip().startswith("#"):
                    entries += [(link, args.list.resolve().parent, f"{args.list}:{number}") for link in split_links(line)]
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    sources, bad, _ = expand_links(entries, since, args.match)
    for entry in bad:
        print(f"skip: {entry}")
    if args.dry_run:
        for source in sources:
            print(f"  {source.value}")
        print(f"{len(sources)} video(s) would be scanned")
        return int(bool(bad))
    if not sources and not args.report_only:
        parser.error("no usable links or files")

    args.work.mkdir(parents=True, exist_ok=True)
    records_folder = args.work / "records"
    records_folder.mkdir(parents=True, exist_ok=True)
    if sweep_stale_media(args.work):
        print("removed temporary videos left by an earlier interrupted run")

    failed = bool(bad)
    for index, source in enumerate(sources, 1):
        print(f"[{index}/{len(sources)}] {source.key}  {source.value}", flush=True)
        try:
            title, duration, upload_date = metadata(source)
            scan, duration = ensure_scan(
                source, args.work, args.refresh, args.keep_media, duration,
            )
            record = build_record(source, scan, title, duration, args.exclude, upload_date)
            save_record(records_folder, source, record)
            print(f"  title: {title}  ({timestamp(round(duration or 0))})")
            single_details, _ = build_report([record])
            over = show_one(single_details, source)
            print(f"  => {over} person(s) at/over {THRESHOLD_MINUTES} minutes in this recording")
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
    _, details, summary = write_reports(
        list(records.values()), args.details, args.summary, per_video_dir=args.per_video,
    )

    print(
        f"\nCumulative: {len(records)} recordings; {len(summary)} people at or over "
        f"{THRESHOLD_MINUTES} minutes in a recording ({len(details)} detail rows)"
    )
    print(f"  details: {args.details}")
    print(f"  summary: {args.summary}")
    print(f"  per video: {args.per_video}/")
    print("\nTop 5 by total visible main-tile time:")
    for row in summary[:5]:
        print(
            f"  {(row['participant_name'] or row['roll_number_as_shown'])[:36]:36.36} "
            f"{row['total_estimated_main_tile_minutes_across_recordings']:>6} min  "
            f"present in {row[QUALIFIED_COUNT]} video(s)"
        )
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
