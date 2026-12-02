"""Quick first pass over actual I-frame timestamps, for deciding what to review."""

from collections import Counter, defaultdict
import re
import subprocess
import tempfile

from review import (
    DEFAULT_NAMES, JUDGE_IDS, PEOPLE_HEADER, clean_display_name, ffmpeg_path,
    frame_filters, is_judge, name_key,
)


TIMES = re.compile(rb"\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:\s*([-+0-9.eE]+)")
ROLL_PATTERN = re.compile(r"[0-9]{2}[A-Za-z]{1,2}[0-9]{7}")


def visible_roll(raw):
    """Read an exact roll number from a participant label, not from an email."""
    parts = raw.split()
    if parts and ROLL_PATTERN.fullmatch(parts[0]) and parts[0].casefold() not in JUDGE_IDS:
        return parts[0].upper()
    return ""


def roll_candidates(labels, rolls, timestamps):
    times = defaultdict(list)
    for label, roll, t in zip(labels, rolls, timestamps):
        if label and roll and not is_judge(label):
            times[label, roll].append(t)
    return [{
        "name": name, "roll": roll, "samples": len(points),
        "examples": sorted({points[0], points[len(points) // 2], points[-1]}),
    } for (name, roll), points in sorted(times.items(), key=lambda item: -len(item[1]))]


def summarize(labels, timestamps, max_gap=12):
    if len(labels) != len(timestamps):
        raise ValueError("labels and keyframe timestamps do not align")
    buckets = defaultdict(list)
    spellings = defaultdict(Counter)
    size = len(labels)
    for i, label in enumerate(labels):
        if not label:
            continue
        key = name_key(label)
        start = (timestamps[i] - timestamps[i - 1]) if i else 0
        end = (timestamps[i + 1] - timestamps[i]) if i + 1 < size else 0
        # Don't assign unobserved time across large gaps in either direction.
        weight = sum(gap / 2 for gap in (start, end) if 0 < gap <= max_gap)
        buckets[key].append((timestamps[i], weight))
        spellings[key][label] += 1
    return [
        {
            "name": spellings[key].most_common(1)[0][0],
            "first": round(points[0][0]),
            "last": round(points[-1][0]),
            "visible_seconds": sum(weight for _, weight in points),
            "samples": len(points),
        }
        for key, points in buckets.items()
    ]


def scan_keyframes(path, reader, name_areas=DEFAULT_NAMES, *, overview_dir=None):
    areas = (*name_areas, PEOPLE_HEADER)
    graph, width, height = frame_filters(areas, 1)
    graph = graph.replace("fps=1/1:start_time=0,", "showinfo@labelpts=checksum=0,", 1)
    if overview_dir is not None:
        overview_dir.mkdir(parents=True, exist_ok=False)
        graph = graph.replace("[0:v]", "[0:v]split=2[labelin][widein];[labelin]", 1)
        graph += (
            ";[widein]select='isnan(prev_selected_t)+gte(t-prev_selected_t,40)',"
            "showinfo@widepts=checksum=0,scale=192:108:flags=fast_bilinear[wide]"
        )
    count = width * height * len(areas)
    cmd = [
        ffmpeg_path(), "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
        "-threads", "2", "-skip_frame", "nokey", "-i", str(path),
        "-filter_complex_threads", "1", "-filter_complex", graph, "-map", "[labels]",
        "-fps_mode", "passthrough", "-c:v", "rawvideo", "-pix_fmt", "gray",
        "-threads", "1", "-f", "rawvideo", "pipe:1",
    ]
    if overview_dir is not None:
        cmd += ["-map", "[wide]", "-fps_mode", "passthrough", "-c:v", "mjpeg", "-q:v", "5",
                "-threads", "1", str(overview_dir / "%05d.jpg")]
    labels, rolls, panel_indices = [], [], []
    with tempfile.TemporaryFile() as logs, subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=logs) as process:
        try:
            while packet := process.stdout.read(count):
                if len(packet) != count:
                    raise RuntimeError("ffmpeg returned a partial keyframe")
                atlas = reader.image.frombytes("L", (width, height * len(areas)), packet)
                reads = [
                    reader.read(atlas.crop((0, i * height, w, i * height + h)))
                    for i, (_, _, w, h) in enumerate(areas)
                ]
                if name_key(reads[-1]) == "people":
                    panel_indices.append(len(labels))
                candidates = []
                for raw in reads[:-1]:
                    roll = visible_roll(raw)
                    label = clean_display_name(raw) or (roll if raw.strip().upper() == roll else "")
                    if label:
                        candidates.append((label, roll))
                names = {name_key(label): label for label, _ in candidates}
                accepted = next(iter(names.values())) if len(names) == 1 else ""
                distinct_rolls = {roll for _, roll in candidates if roll}
                labels.append(accepted)
                rolls.append(next(iter(distinct_rolls)) if accepted and len(distinct_rolls) == 1 else "")
        finally:
            process.stdout.close()
        code = process.wait()
        logs.seek(0)
        data = logs.read()
        if code:
            raise RuntimeError(data[-1500:].decode(errors="replace"))
    def pts(prefix):
        return [float(value) for line in data.splitlines() if line.startswith(prefix)
                for value in TIMES.findall(line)]

    timestamps = pts(b"[showinfo@labelpts @")
    if not timestamps or len(labels) != len(timestamps) or any(a >= b for a, b in zip(timestamps, timestamps[1:])):
        raise RuntimeError("keyframe timestamps are missing, unordered or don't match the frames")
    return {
        "names": summarize(labels, timestamps),
        "track": list(zip(timestamps, labels)),
        "panels": [round(timestamps[i]) for i in panel_indices],
        "max_gap": max((b - a for a, b in zip(timestamps, timestamps[1:])), default=0),
        "roll_candidates": roll_candidates(labels, rolls, timestamps),
        "overview_times": pts(b"[showinfo@widepts @") if overview_dir is not None else [],
    }
