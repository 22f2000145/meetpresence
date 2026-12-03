#!/usr/bin/env python3
"""Review visible participant names in Google Meet recordings, not attendance."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parent
# The project statement asks for participants present for at least 5 minutes.
# Change only this number to change the threshold everywhere.
THRESHOLD_MINUTES = 5
THRESHOLD_SECONDS = THRESHOLD_MINUTES * 60
CACHE_VERSION = 1
# Display names and aliases are excluded from every report. Judge roll prefixes
# are excluded when they appear on a tile or in a roster; staff email addresses
# are intentionally not hard-coded here.
JUDGES = {
    "judge-1": ("Anand S", "S Anand", "Anand"),
    "judge-2": ("Carlton D’Silva", "Carlton"),
    "judge-3": ("Prasanna S", "S Prasanna", "Prasanna"),
    "judge-4": (
        "Hritik Roshan Maurya", "Hritik Roshan", "Hritik", "Hrithik Roshan Maurya",
    ),
    "judge-5": ("Mayank Poddar", "Mayank"),
    "judge-6": ("Jaideep Medavarapu", "Jaideep"),
    "judge-7": ("Agrim Srivastava", "Agrim"),
}


def name_key(name):
    return "".join(ch for ch in unicodedata.normalize("NFKD", name).casefold() if ch.isalnum())


JUDGE_NAMES = frozenset(name_key(name) for aliases in JUDGES.values() for name in aliases)
JUDGE_IDS = frozenset({"22f3002460", "23f3004197", "23f2001992", "23f3002782"})
JUDGE_EMAILS = frozenset()  # add locally if you need to block extra staff addresses


@lru_cache(maxsize=4096)
def is_judge(name):
    key = name_key(name)
    if key in JUDGE_NAMES:
        return True
    # Be conservative about possible OCR typos in judge names. Never use this
    # similarity check to assign an email or combine two participants.
    if len(key) >= 10 and any(
        len(judge) >= 10 and SequenceMatcher(None, key, judge, autojunk=False).ratio() >= 0.90
        for judge in JUDGE_NAMES
    ):
        return True
    # Short OCR variants such as "Anand Se" for "Anand S": at most two extra or
    # changed characters. "Anand Sharma" is a different person and stays.
    return len(key) >= 5 and any(
        len(judge) >= 5 and abs(len(key) - len(judge)) <= 2
        and SequenceMatcher(None, key, judge, autojunk=False).ratio() >= 0.88
        for judge in JUDGE_NAMES
    )


def clean_display_name(text):
    text = " ".join(text.split()).strip(" .|:;_-–—")
    # The visible enrollment number is not an email address. Do not export it.
    head, _, rest = text.partition(" ")
    if len(head) >= 7 and head[0].isdigit() and sum(ch.isdigit() for ch in head) >= 5:
        if head.casefold() in JUDGE_IDS:
            return ""
        text = rest.strip(" .|:;_-–—")
    if (
        not (2 <= len(text) <= 85)
        or len(text.split()) > 9
        or sum(ch.isalpha() for ch in text) < 2
        or any(not ch.isalpha() and ch not in " .'-’–" for ch in text)
    ):
        return ""
    if name_key(text) in {"you", "people", "participant", "presenting", "unknown", "guest"}:
        return ""
    return text.title() if text.isupper() else text


@dataclass(frozen=True)
class Source:
    key: str
    value: str
    local_path: Path | None = None

    def link(self, second):
        return f"{self.value}&t={max(0, int(round(float(second or 0))))}s" if self.local_path is None else ""


def parse_source(value, base):
    url = urlparse(value)
    if url.scheme in {"http", "https"}:
        host = url.hostname
        if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if url.path.rstrip("/") == "/watch":
                video_id = parse_qs(url.query).get("v", [""])[0]
            else:
                match = re.fullmatch(r"/(?:embed|live|shorts)/([^/]+)/?", url.path)
                video_id = match[1] if match else ""
        elif host in {"youtu.be", "www.youtu.be"}:
            video_id = url.path.strip("/")
        else:
            raise ValueError("only YouTube links and local video files are supported")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", video_id):
            raise ValueError("not a YouTube video link (a playlist alone is not a video)")
        return Source(video_id, f"https://www.youtube.com/watch?v={video_id}")
    path = (base / Path(value).expanduser()).resolve()
    if not path.is_file():
        raise ValueError(f"local video file not found: {path}")
    key = hashlib.sha256(str(path).encode()).hexdigest()[:16]
    return Source(f"local-{key}", str(path), path)


def read_sources(values, list_path):
    entries = [(value, Path.cwd(), "argument") for value in values]
    if list_path:
        entries.extend(
            (line.strip(), list_path.resolve().parent, f"{list_path}:{n}")
            for n, line in enumerate(list_path.read_text(encoding="utf-8-sig").splitlines(), 1)
            if line.strip() and not line.lstrip().startswith("#")
        )
    sources, bad_entries = {}, []
    for value, base, where in entries:
        try:
            source = parse_source(value, base)
            sources[source.key] = source
        except ValueError as exc:
            bad_entries.append(f"{where}: {exc}")
    return list(sources.values()), bad_entries


def load_roster(path):
    """Only exact, unambiguous names/aliases get a supplied email."""
    if path is None:
        return {}, set()
    aliases, blocked = defaultdict(set), set()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = {header.strip().casefold(): header for header in reader.fieldnames or ()}
        if not {"name", "email"} <= headers.keys():
            raise ValueError("roster needs name,email columns (optionally aliases separated by |)")
        for line, row in enumerate(reader, 2):
            name = (row[headers["name"]] or "").strip()
            email = (row[headers["email"]] or "").strip()
            extra = (row.get(headers.get("aliases")) or "").split("|")
            if not name and not email:
                continue
            if not name or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                raise ValueError(f"{path}:{line}: a valid name and email are required")
            keys = {name_key(label) for label in [name, *extra]} - {""}
            local = email.partition("@")[0].casefold()
            if local in JUDGE_IDS or email.casefold() in JUDGE_EMAILS or is_judge(name):
                blocked.update(keys)
                continue
            for key in keys:
                aliases[key].add((name, email))
    return {key: next(iter(matches)) for key, matches in aliases.items() if len(matches) == 1}, blocked


def sample_names(labels, step):
    """Summarize names at regular times; never credit the gap between sightings."""
    observations = defaultdict(list)
    spellings = defaultdict(Counter)
    for index, label in enumerate(labels):
        if label:
            key = name_key(label)
            observations[key].append(index)
            spellings[key][label] += 1
    result = []
    for key, points in observations.items():
        # A sample represents half of the interval on either side, within
        # the observed video bounds. There is no credit for a blank sample.
        seconds = sum(((i > 0) + (i < len(labels) - 1)) * step / 2 for i in points)
        result.append({
            "name": spellings[key].most_common(1)[0][0],
            "first": points[0] * step,
            "last": points[-1] * step,
            "visible_seconds": seconds,
            "samples": len(points),
        })
    return result


def evidence(row):
    if row["visible_seconds"] >= THRESHOLD_SECONDS:
        return f"estimated_on_screen_at_least_{THRESHOLD_MINUTES}m"
    if row["last"] - row["first"] >= THRESHOLD_SECONDS:
        return f"sightings_at_least_{THRESHOLD_MINUTES}m_apart_only"
    return "seen_but_threshold_not_shown"


def evidence_rank(row):
    return (
        -int(row["visible_seconds"] >= THRESHOLD_SECONDS),
        -int(row["last"] - row["first"] >= THRESHOLD_SECONDS),
        -row["visible_seconds"],
        -(row["last"] - row["first"]),
        name_key(row["name"]),
    )


def prepare_rows(observations, roster, blocked, min_samples=2):
    rows = []
    for obs in observations:
        key = name_key(obs["name"])
        if key in blocked or is_judge(obs["name"]) or obs["samples"] < min_samples:
            continue
        full_name, email = roster.get(key, (obs["name"], ""))
        rows.append({**obs, "name": full_name, "email": email, "display_name": obs["name"]})
    return sorted(rows, key=evidence_rank)


def shortlist(rows, limit):
    chosen, used = [], set()
    for row in rows:
        if evidence(row) == "seen_but_threshold_not_shown":
            continue
        key = row["email"].casefold() or name_key(row["name"])
        if key not in used:
            chosen.append(row)
            used.add(key)
        if len(chosen) == limit:
            break
    return chosen


def batch_shortlist(entries, limit):
    prepared = [{**row, "source": source} for source, row in entries]
    return shortlist(sorted(prepared, key=evidence_rank), limit)


# Horizontal/vertical coordinates for the two main Meet label positions in
# this recording series, after normalizing a frame to 1280x720. The third
# rectangle detects the header only, not names in the People sidebar.
DEFAULT_NAMES = ((14, 678, 672, 34), (966, 423, 312, 34))
PEOPLE_HEADER = (751, 171, 106, 27)


def parse_area(value):
    try:
        x, y, w, h = (int(part) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("area format: x,y,width,height") from exc
    if min(x, y) < 0 or w < 8 or h < 8 or x + w > 1280 or y + h > 720:
        raise argparse.ArgumentTypeError("area must fit within 1280x720 with width and height >= 8")
    return x, y, w, h


class LabelReader:
    def __init__(self, engine, confidence):
        from PIL import Image, ImageOps

        self.image = Image
        self.image_ops = ImageOps
        self.engine = engine
        self.confidence = confidence
        self.cache = {}
        self.bright = [0] * 116 + [255] * (256 - 116)
        self.inverted = [255] * 32 + list(range(223, -1, -1))

    def read(self, image):
        mask = image.point(self.bright)
        bounds = mask.getbbox()
        if not bounds or mask.histogram()[255] > image.width * image.height * 0.22:
            return ""
        left, top, right, bottom = bounds
        if right - left < 6 or bottom - top < 6:
            return ""
        mask = mask.crop(bounds)
        digest = hashlib.blake2b(mask.tobytes(), digest_size=16).digest()
        key = (mask.size, digest)
        if key not in self.cache:
            original = image.crop(bounds).point(self.inverted)
            enlarged = original.resize((original.width * 3, original.height * 3), self.image.Resampling.BICUBIC)
            self.engine.SetImage(self.image_ops.expand(enlarged, border=12, fill=255))
            raw = self.engine.GetUTF8Text().strip()
            score = self.engine.MeanTextConf()
            self.cache[key] = raw if score >= self.confidence else ""
        return self.cache[key]


def ffmpeg_path():
    if path := shutil.which("ffmpeg"):
        return path
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def frame_filters(areas, step):
    width = max(a[2] for a in areas)
    height = max(a[3] for a in areas)
    tags = list(range(len(areas)))
    inputs = "".join(f"[a{i}]" for i in tags)
    output = "".join(f"[b{i}]" for i in tags)
    graph = [f"[0:v]fps=1/{step}:start_time=0,scale=1280:720:flags=bilinear,format=gray,split={len(areas)}{inputs}"]
    graph.extend(
        f"[a{i}]crop={w}:{h}:{x}:{y},pad={width}:{height}:0:0:black[b{i}]"
        for i, (x, y, w, h) in enumerate(areas)
    )
    graph.append(f"{output}vstack=inputs={len(areas)}[labels]")
    return ";".join(graph), width, height


def scan_video(path, step, name_areas, reader):
    areas = (*name_areas, PEOPLE_HEADER)
    graph, width, height = frame_filters(areas, step)
    nbytes = width * height * len(areas)
    command = [
        ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "4",
        "-i", str(path), "-filter_complex_threads", "1", "-filter_complex", graph,
        "-map", "[labels]", "-c:v", "rawvideo", "-pix_fmt", "gray", "-threads", "1",
        "-f", "rawvideo", "pipe:1",
    ]
    labels, panels = [], []
    with tempfile.TemporaryFile() as error_log, subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=error_log,
    ) as process:
        try:
            while packet := process.stdout.read(nbytes):
                if len(packet) != nbytes:
                    raise RuntimeError("ffmpeg returned a partial frame")
                atlas = reader.image.frombytes("L", (width, height * len(areas)), packet)
                reads = [
                    reader.read(atlas.crop((0, i * height, w, i * height + h)))
                    for i, (_, _, w, h) in enumerate(areas)
                ]
                if name_key(reads[-1]) == "people":
                    panels.append(len(labels) * step)
                names = {name_key(label): label for raw in reads[:-1] if (label := clean_display_name(raw))}
                # Competing labels can mean a different layout; don't assign
                # the whole interval to either one without stronger evidence.
                labels.append(next(iter(names.values())) if len(names) == 1 else "")
        finally:
            process.stdout.close()
        if process.wait():
            error_log.seek(0)
            raise RuntimeError("ffmpeg: " + error_log.read(2048).decode(errors="replace").strip())
    if not labels:
        raise RuntimeError("no video frames could be sampled")
    return sample_names(labels, step), merge_panel_points(panels, step), len(labels)


def merge_panel_points(points, step):
    runs = []
    for time in points:
        if runs and time - runs[-1][1] <= 2 * step:
            runs[-1][1] = time
        else:
            runs.append([time, time])
    return runs


def yt_dlp(*args):
    command = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-progress",
               "--socket-timeout", "20", "--retries", "2"]
    if shutil.which("node"):
        command.extend(["--js-runtimes", "node"])
    result = subprocess.run([*command, *map(str, args)], capture_output=True, text=True)
    if result.returncode:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "yt-dlp failed")


def download_subtitles(source, directory):
    if source.local_path is not None:
        return "local_video"
    directory.mkdir(parents=True, exist_ok=True)

    def have_track():
        return any(path.stat().st_size for path in directory.glob(f"{source.key}.*.vtt"))

    if not have_track():
        yt_dlp("--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", "en",
               "--sub-format", "vtt", "-o", directory / f"{source.key}.%(ext)s", source.value)
    return "saved" if have_track() else "no_english_track_found"


def inspect_source(source, args, reader, areas):
    signature = {"version": CACHE_VERSION, "source": source.value, "step": args.step,
                 "confidence": args.confidence, "areas": [list(a) for a in areas]}
    if source.local_path:
        stat = source.local_path.stat()
        signature["local_file"] = [stat.st_size, stat.st_mtime_ns]
    cache = args.output / "cache" / f"{source.key}.json"
    if not args.refresh:
        try:
            saved = json.loads(cache.read_text())
            if saved["signature"] == signature and isinstance(saved["names"], list) and isinstance(saved["panels"], list):
                return saved, "cached"
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if source.local_path:
        names, panels, frames = scan_video(source.local_path, args.step, areas, reader)
    else:
        with tempfile.TemporaryDirectory(prefix="meetpresence-") as tmp:
            yt_dlp("-f", "bestvideo[height<=720][ext=mp4][protocol=https]/"
                   "best[height<=720][ext=mp4][protocol=https]/best[height<=720]",
                   "-o", Path(tmp) / "video.%(ext)s", source.value)
            files = list(Path(tmp).glob("video.*"))
            if len(files) != 1:
                raise RuntimeError("yt-dlp did not produce one video file")
            names, panels, frames = scan_video(files[0], args.step, areas, reader)
    payload = {"signature": signature, "names": names, "panels": panels, "frames": frames}
    cache.parent.mkdir(parents=True, exist_ok=True)
    pending = cache.with_suffix(".tmp")
    pending.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(cache)
    return payload, "scanned"


def timestamp(seconds):
    seconds = max(0, int(round(float(seconds or 0))))
    return f"{seconds // 3600:02}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


def csv_row(source, row):
    return {
        "video": source.value, "name": row["name"], "email": row["email"],
        "display_name": row["display_name"],
        "estimated_on_screen_minutes": f"{row['visible_seconds'] / 60:.2f}",
        "first_seen": timestamp(row["first"]), "last_seen": timestamp(row["last"]),
        "first_seen_link": source.link(row["first"]), "last_seen_link": source.link(row["last"]),
        "samples": row["samples"], "evidence": evidence(row),
    }


def csv_cell(value):
    # OCR, roster text, and file paths are external input. Do not emit formulas.
    if isinstance(value, str) and value.lstrip()[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return value


def write_csv(path, fields, rows):
    """Write atomically: readers never see a half-written CSV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", newline="", encoding="utf-8-sig", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False,
    )
    try:
        with handle:
            writer = csv.DictWriter(handle, fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: csv_cell(value) for key, value in row.items()})
        os.replace(handle.name, path)
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise


NAME_FIELDS = ("video", "name", "email", "display_name", "estimated_on_screen_minutes",
               "first_seen", "last_seen", "first_seen_link", "last_seen_link", "samples", "evidence")
PANEL_FIELDS = ("video", "first_seen", "last_seen", "link")
RUN_FIELDS = ("video", "status", "names_found", "at_least_threshold_on_screen", "shortlisted", "subtitles", "note")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("videos", nargs="*", help="YouTube links or local video paths")
    parser.add_argument("--list", type=Path, help="one link or local path per line (default: videos.txt)")
    parser.add_argument("--output", type=Path, default=ROOT / "output")
    parser.add_argument("--roster", type=Path, help="optional supplied name,email,aliases CSV")
    parser.add_argument("--step", type=int, default=3, help="seconds between samples (default: 3)")
    parser.add_argument("--top", type=int, default=3, help="maximum candidates per video (default: 3)")
    parser.add_argument("--confidence", type=int, default=58, help="minimum OCR confidence (default: 58)")
    parser.add_argument("--min-samples", type=int, default=2, help="minimum readings for a name (default: 2)")
    parser.add_argument("--area", action="append", type=parse_area,
                        help="override main name label area(s); repeat x,y,w,h for multiple areas")
    parser.add_argument("--tessdata", type=Path, default=ROOT / "tessdata")
    parser.add_argument("--no-subtitles", action="store_true")
    parser.add_argument("--refresh", action="store_true", help="rescan instead of using cached observations")
    args = parser.parse_args()
    if not 1 <= args.step <= 120 or min(args.top, args.min_samples) < 1 or not 0 <= args.confidence <= 100:
        parser.error("use --step 1–120, --top >=1, --min-samples >=1, and --confidence 0–100")
    try:
        inputs = args.list or (None if args.videos else ROOT / "videos.txt")
        sources, bad_entries = read_sources(args.videos, inputs)
        roster, blocked = load_roster(args.roster)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for error in bad_entries:
        print(f"Skipping {error}", file=sys.stderr)
    if not sources:
        parser.error("supply at least one valid video")
    try:
        from tesserocr import PSM, PyTessBaseAPI

        engine = PyTessBaseAPI(path=str(args.tessdata.resolve()), lang="eng", psm=PSM.SINGLE_LINE)
        reader = LabelReader(engine, args.confidence)
        ffmpeg_path()
    except (ImportError, OSError, RuntimeError) as exc:
        parser.error(f"video tools not ready: {exc}; see README.md setup")
    args.output.mkdir(parents=True, exist_ok=True)
    all_names, all_shortlisted, all_panels, summary = [], [], [], []
    batch_entries = []
    failed = bool(bad_entries)
    with engine:
        for index, source in enumerate(sources, 1):
            print(f"[{index}/{len(sources)}] {source.value}", flush=True)
            note, captions = "", "skipped"
            if not args.no_subtitles:
                try:
                    captions = download_subtitles(source, args.output / "subtitles")
                except (OSError, RuntimeError) as exc:
                    captions, note = "failed", f"Subtitles: {exc}"
            try:
                saved, status = inspect_source(source, args, reader, args.area or DEFAULT_NAMES)
                rows = prepare_rows(saved["names"], roster, blocked, args.min_samples)
                chosen = shortlist(rows, args.top)
                batch_entries.extend((source, row) for row in rows)
                over = sum(row["visible_seconds"] >= THRESHOLD_SECONDS for row in rows)
                all_names.extend(csv_row(source, row) for row in rows)
                all_shortlisted.extend(csv_row(source, row) for row in chosen)
                all_panels.extend(
                    {"video": source.value, "first_seen": timestamp(first), "last_seen": timestamp(last),
                     "link": source.link(first)} for first, last in saved["panels"]
                )
                if not rows:
                    note = (note + " No readable non-judge names; check the layout or try --area.").strip()
                print(f"  {len(rows)} names, {over} estimated at least {THRESHOLD_MINUTES} min on screen, {len(chosen)} shortlisted", flush=True)
            except (OSError, RuntimeError) as exc:
                failed = True
                status, rows, chosen, over = "failed", [], [], 0
                note = f"{note} {exc}".strip()
                print(f"  Skipped video: {exc}", file=sys.stderr)
            summary.append({
                "video": source.value, "status": status, "names_found": len(rows),
                "at_least_threshold_on_screen": over, "shortlisted": len(chosen), "subtitles": captions, "note": note,
            })
            write_csv(args.output / "names.csv", NAME_FIELDS, all_names)
            write_csv(args.output / "shortlist.csv", NAME_FIELDS, all_shortlisted)
            write_csv(args.output / "batch_shortlist.csv", NAME_FIELDS, (
                csv_row(row["source"], row) for row in batch_shortlist(batch_entries, args.top)
            ))
            write_csv(args.output / "people_panels.csv", PANEL_FIELDS, all_panels)
            write_csv(args.output / "run_summary.csv", RUN_FIELDS, summary)
    print(f"Results: {args.output.resolve()}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
