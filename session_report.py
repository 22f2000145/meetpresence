"""Export per-recording and cross-recording evidence, not an attendance register.

The exported CSVs list only participants whose estimated visible main-tile
time reached THRESHOLD_MINUTES (5) in at least one recording.
"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sys

from batch_csv import FIELDS, video_rows
from keyframes import visible_roll
from review import THRESHOLD_MINUTES, THRESHOLD_SECONDS, is_judge, name_key, parse_source, write_csv


MAIN_STATUS = f"estimated_main_tile_at_least_{THRESHOLD_MINUTES}m"
SPAN_STATUS = f"sightings_at_least_{THRESHOLD_MINUTES}m_apart_only"
RESULT_FIELD = f"result_{THRESHOLD_MINUTES}m"
RESULT_ONE = f"yes_{THRESHOLD_MINUTES}m_in_one_recording"
RESULT_CUMULATIVE = f"yes_{THRESHOLD_MINUTES}m_cumulative_across_recordings_only"
RESULT_SPAN = f"not_proven_only_sightings_{THRESHOLD_MINUTES}m_apart"
QUALIFIED_COUNT = f"recordings_with_at_least_{THRESHOLD_MINUTES}m_estimated_main_tile"
QUALIFIED_SESSIONS = f"session_numbers_with_at_least_{THRESHOLD_MINUTES}m_estimated_main_tile"
SPAN_COUNT = f"other_recordings_with_sightings_at_least_{THRESHOLD_MINUTES}m_apart"
SPAN_SESSIONS = f"other_session_numbers_with_sightings_at_least_{THRESHOLD_MINUTES}m_apart"

TIMES_SEEN = "videos_seen_any_duration"
TIMES_PRESENT = f"videos_present_{THRESHOLD_MINUTES}min_plus"
VIDEOS_PRESENT = f"videos_present_{THRESHOLD_MINUTES}min_plus_list"
DETAIL_FIELDS = (
    "session_number", "video_date", *FIELDS[:3], "roll_number_shown_in_this_video", "roll_number_timestamp_url",
    "email", "estimated_main_tile_minutes", "evidence_status", "first_to_last_sighting_gap_minutes",
    *FIELDS[6:],
)
PER_VIDEO_FIELDS = (
    "participant_name", "roll_number_shown_in_this_video", "estimated_main_tile_minutes",
    "first_seen", "last_seen", "first_seen_url", "last_seen_url",
    TIMES_SEEN, TIMES_PRESENT, "email",
)
SUMMARY_FIELDS = (
    "participant_name", "roll_number_as_shown", TIMES_SEEN, TIMES_PRESENT, VIDEOS_PRESENT,
    "roll_number_timestamp_url", "email",
    RESULT_FIELD, "total_estimated_main_tile_minutes_across_recordings",
    "strongest_evidence_session_number", "strongest_evidence_url",
    "recordings_seen", "recordings_reviewed", "recordings_requested", QUALIFIED_COUNT,
    SPAN_COUNT, "longest_estimated_main_tile_minutes",
    "session_numbers_seen", QUALIFIED_SESSIONS, SPAN_SESSIONS, "identity_match_basis",
)


def warn(message):
    print(f"warning: {message}", file=sys.stderr, flush=True)


def clock_seconds(clock):
    try:
        h, m, s = map(int, str(clock).split(":"))
    except ValueError:
        return 0
    return h * 3600 + m * 60 + s


def session_rows(number, source, record):
    roll_checks = defaultdict(list)
    sightings = [
        (name, second, str(where).removesuffix(" (visual check)"))
        for name, second, where in record.get("sightings") or ()
    ]
    for check in record.get("roll_checks") or ():
        try:
            name, roll, second, where = check
        except (TypeError, ValueError):
            warn(f"{source.key}: ignoring malformed roll check {check!r}")
            continue
        name = name or ""
        if not roll or visible_roll(roll) != roll or (name and is_judge(name)):
            warn(f"{source.key}: ignoring invalid or excluded roll {roll!r}")
            continue
        label = name or roll
        roll_checks[name_key(label)].append((second, roll))
        sightings.append((label, second, where))

    auto = [item for item in record.get("main_tile_observations") or () if item.get("name")]
    exact_times = {name_key(item["name"]): float(item.get("visible_seconds") or 0) for item in auto}
    title = record.get("title") or record.get("video_title") or source.key
    method = record.get("method") or "automatic main-tile scan"
    for row in video_rows(source, title, auto, method, sightings):
        name = row["participant_name"]
        key = name_key(name)
        checks = sorted(roll_checks.get(key, ()))
        if len({roll for _, roll in checks}) > 1:
            # Two different rolls under one label cannot be trusted: publish neither.
            warn(f"{source.key}: different rolls for {name!r}; roll left blank")
            checks = []
        second, roll = checks[0] if checks else (None, "")
        result = {
            **row, "session_number": number, "video_date": session_date(record),
            "roll_number_shown_in_this_video": roll,
            "roll_number_timestamp_url": source.link(second) if checks else "",
        }
        if name:
            # An unidentified roll-only tile needs a visually checked roll before publication.
            if visible_roll(name) == name:
                if not roll:
                    continue
                result["participant_name"] = ""
            gap = clock_seconds(row["last_seen"]) - clock_seconds(row["first_seen"])
            result["first_to_last_sighting_gap_minutes"] = f"{gap / 60:.2f}"
            if exact_times.get(key, 0) >= THRESHOLD_SECONDS:
                result["evidence_status"] = MAIN_STATUS
            elif gap >= THRESHOLD_SECONDS:
                result["evidence_status"] = SPAN_STATUS
        yield result


def minutes_of(row):
    try:
        return float(row.get("estimated_main_tile_minutes") or 0)
    except ValueError:
        return 0.0


def participant_summary(details, reviewed, target):
    by_name = defaultdict(set)
    for row in details:
        if row["participant_name"] and row["roll_number_shown_in_this_video"]:
            by_name[name_key(row["participant_name"])].add(row["roll_number_shown_in_this_video"])

    groups = defaultdict(list)
    for row in details:
        key = name_key(row["participant_name"])
        roll = row["roll_number_shown_in_this_video"]
        if not roll and len(by_name[key]) == 1:
            roll = next(iter(by_name[key]))
        if roll or key:
            groups[("roll", roll) if roll else ("name", key)].append(row)

    results = []
    for (kind, identity), rows in groups.items():
        labels = list(dict.fromkeys(row["participant_name"] for row in rows if row["participant_name"]))
        checked = [row for row in rows if row["roll_number_shown_in_this_video"]]
        seen = {row["session_number"] for row in rows}
        main = {row["session_number"] for row in rows if row["evidence_status"] == MAIN_STATUS}
        gaps = {row["session_number"] for row in rows if row["evidence_status"] == SPAN_STATUS} - main
        measured = [minutes_of(row) for row in rows if row.get("estimated_main_tile_minutes")]
        total = sum(measured)
        best = max(rows, key=minutes_of)
        if main:
            outcome = RESULT_ONE
        elif total >= THRESHOLD_MINUTES:
            outcome = RESULT_CUMULATIVE
        elif gaps:
            outcome = RESULT_SPAN
        else:
            outcome = "no"

        def listing(numbers):
            return "; ".join(map(str, sorted(numbers)))

        present_rows = sorted(
            (row for row in rows if row["evidence_status"] == MAIN_STATUS), key=lambda row: row["session_number"],
        )
        if checked:
            basis = "visible roll" if len(checked) == len(rows) else "visible roll where shown; otherwise display-name match only"
        else:
            basis = "display-name match only"
        results.append({
            "participant_name": " / ".join(labels),
            "roll_number_as_shown": identity if kind == "roll" else "",
            TIMES_SEEN: len(seen),
            TIMES_PRESENT: len(main),
            VIDEOS_PRESENT: "; ".join(
                f"{row['session_number']}. {row['video_title']} ({row['estimated_main_tile_minutes']} min)"
                for row in present_rows
            ),
            "roll_number_timestamp_url": checked[0]["roll_number_timestamp_url"] if checked else "",
            "email": "", RESULT_FIELD: outcome,
            "total_estimated_main_tile_minutes_across_recordings": f"{total:.2f}",
            "strongest_evidence_session_number": best["session_number"],
            "strongest_evidence_url": best.get("first_seen_url", ""),
            "recordings_seen": len(seen), "recordings_reviewed": reviewed, "recordings_requested": target,
            QUALIFIED_COUNT: len(main),
            SPAN_COUNT: len(gaps),
            "longest_estimated_main_tile_minutes": f"{max(measured):.2f}" if measured else "",
            "session_numbers_seen": listing(seen), QUALIFIED_SESSIONS: listing(main),
            SPAN_SESSIONS: listing(gaps), "identity_match_basis": basis,
        })
    return sorted(results, key=lambda row: (
        -row[TIMES_PRESENT],
        -float(row["total_estimated_main_tile_minutes_across_recordings"]),
        -row["recordings_seen"], -row[QUALIFIED_COUNT],
        -row[SPAN_COUNT],
        -float(row["longest_estimated_main_tile_minutes"] or 0),
        row["participant_name"].casefold(), row["roll_number_as_shown"],
    ))


MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
DAY = r"(\d{1,2})(?:st|nd|rd|th)?"


def session_date(record):
    """YYYYMMDD of the session: the date in the title, else the upload date.

    Re-uploaded recordings share an upload date, so the title is preferred.
    Understands "2026 02 05", "8th October 2026", "November 21st 2026", "7 Nov", "26-10-05".
    """
    title = str(record.get("title") or record.get("video_title") or "").lower()
    upload = str(record.get("upload_date") or "")
    default_year = int(upload[:4]) if upload[:4].isdigit() else None
    found = None
    if match := re.search(r"\b(20\d{2})[ ._-](\d{2})[ ._-](\d{2})(?!\d)", title):
        found = (match[1], int(match[2]), int(match[3]))
    elif match := re.search(rf"\b{DAY}\s+{MONTH}(?:,?\s+(\d{{4}}))?", title):
        found = (match[3], MONTHS[match[2]], int(match[1]))
    elif match := re.search(rf"\b{MONTH}\s+{DAY}(?:,?\s+(\d{{4}}))?\b", title):
        found = (match[3], MONTHS[match[1]], int(match[2]))
    elif match := re.search(r"\b(\d{2})-(\d{2})-(\d{2})\b", title):
        found = ("20" + match[1], int(match[2]), int(match[3]))
    if found:
        year = int(found[0]) if found[0] else default_year
        if year and 1 <= found[1] <= 12 and 1 <= found[2] <= 31:
            return f"{year:04d}{found[1]:02d}{found[2]:02d}"
    return upload if re.fullmatch(r"\d{8}", upload) else ""


def date_order(records):
    """Oldest session first; records without any date keep their order, last."""
    def key(item):
        index, record = item
        date = session_date(record) if isinstance(record, dict) else ""
        return (0, date, index) if date else (1, "", index)
    return [record for _, record in sorted(enumerate(records), key=key)]


def build_report(records, target=15):
    """Return (all detail rows, all summary rows). One bad record never sinks the rest."""
    details, summary, _ = build_sessions(records, target)
    return details, summary


def build_sessions(records, target=15):
    """Like build_report, plus [(session_number, source, record)] in report order."""
    seen = set()
    details = []
    sessions = []
    number = 0
    for record in date_order(records):
        try:
            source = parse_source(record["video_url"], Path.cwd())
        except (KeyError, TypeError, ValueError) as exc:
            warn(f"skipping a record without a valid video link: {exc}")
            continue
        if source.key in seen:
            warn(f"skipping duplicate recording {source.value}")
            continue
        try:
            rows = list(session_rows(number + 1, source, record))
        except Exception as exc:  # malformed record: report the rest
            warn(f"skipping unreadable record {source.value}: {exc}")
            continue
        number += 1
        details.extend(rows)
        seen.add(source.key)
        sessions.append((number, source, record))
    return details, participant_summary(details, len(seen), target), sessions


def qualifying(details, summary):
    """Keep only people at or over the threshold in at least one recording.

    Detail rows: one per person per recording where that recording reached the
    threshold. Summary rows: people with at least one such recording.
    """
    return (
        [row for row in details if row.get("evidence_status") == MAIN_STATUS],
        [row for row in summary if row[QUALIFIED_COUNT] > 0],
    )


def safe_filename(text, limit=80):
    text = re.sub(r"[^A-Za-z0-9 ._()&,-]+", " ", text or "")
    return re.sub(r"\s+", " ", text).strip(" .")[:limit].strip(" .") or "recording"


def per_video_name(number, source, record):
    date = session_date(record)
    if re.fullmatch(r"\d{8}", date):
        date = f"{date[:4]}-{date[4:6]}-{date[6:]} "
    else:
        date = ""
    title = record.get("title") or record.get("video_title") or ""
    return f"{number:02d} {date}{safe_filename(title)} [{source.key}].csv"


def write_per_video(folder, sessions, details, summary):
    """One CSV per recording with only the people at or over the threshold.

    A recording with nobody qualifying still gets a header-only file. Old
    per-video files in this folder that no longer match a recording are removed.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    times = {}
    for row in summary:
        counts = {TIMES_SEEN: row[TIMES_SEEN], TIMES_PRESENT: row[TIMES_PRESENT]}
        for name in row["participant_name"].split(" / "):
            times[("name", name_key(name))] = counts
        if row["roll_number_as_shown"]:
            times[("roll", row["roll_number_as_shown"])] = counts
    written = set()
    for number, source, record in sessions:
        rows = []
        for row in details:
            if row["session_number"] != number:
                continue
            roll = row["roll_number_shown_in_this_video"]
            count = times.get(("roll", roll)) if roll else None
            if count is None:
                count = times.get(("name", name_key(row["participant_name"])), {TIMES_SEEN: 1, TIMES_PRESENT: 1})
            rows.append({**row, **count})
        rows.sort(key=lambda row: -minutes_of(row))
        name = per_video_name(number, source, record)
        write_csv(folder / name, PER_VIDEO_FIELDS, rows)
        written.add(name)
    for old in folder.glob("*.csv"):
        if old.name not in written and re.search(r" \[[A-Za-z0-9_-]+\]\.csv$", old.name):
            old.unlink(missing_ok=True)
    return len(written)


def write_reports(records, details_path, summary_path, target=15, per_video_dir=None):
    """Build the full report, write the filtered CSVs, return (all_details, details, summary)."""
    all_details, all_summary, sessions = build_sessions(records, target)
    details, summary = qualifying(all_details, all_summary)
    write_csv(details_path, DETAIL_FIELDS, details)
    write_csv(summary_path, SUMMARY_FIELDS, summary)
    if per_video_dir is not None:
        write_per_video(per_video_dir, sessions, details, summary)
    return all_details, details, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="JSON list of reviewed recordings")
    parser.add_argument("--details", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--target", type=int, default=15, help="recordings requested")
    args = parser.parse_args()
    records = json.loads(args.snapshot.read_text(encoding="utf-8"))
    _, details, summary = write_reports(records, args.details, args.summary, args.target)
    print(
        f"{len(records)} recordings: {len(details)} detail rows, "
        f"{len(summary)} people at or over {THRESHOLD_MINUTES} minutes"
    )


if __name__ == "__main__":
    main()
