"""Export per-recording and cross-recording evidence, not an attendance register."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from batch_csv import FIELDS, video_rows
from keyframes import visible_roll
from review import THRESHOLD_SECONDS, is_judge, name_key, parse_source, write_csv


MAIN_15 = "estimated_main_tile_at_least_15m"
SPAN_15 = "sightings_at_least_15m_apart_only"
DETAIL_FIELDS = (
    "session_number", *FIELDS[:3], "roll_number_shown_in_this_video", "roll_number_timestamp_url",
    "email", "estimated_main_tile_minutes", "evidence_status", "first_to_last_sighting_gap_minutes",
    *FIELDS[6:],
)
SUMMARY_FIELDS = (
    "participant_name", "roll_number_as_shown", "roll_number_timestamp_url", "email",
    "fifteen_minute_result", "total_estimated_main_tile_minutes_across_recordings",
    "strongest_evidence_session_number", "strongest_evidence_url",
    "recordings_seen", "recordings_reviewed", "recordings_requested", "recordings_with_at_least_15m_estimated_main_tile",
    "other_recordings_with_sightings_at_least_15m_apart", "longest_estimated_main_tile_minutes",
    "session_numbers_seen", "session_numbers_with_at_least_15m_estimated_main_tile",
    "other_session_numbers_with_sightings_at_least_15m_apart", "identity_match_basis",
)


def clock_seconds(clock):
    h, m, s = map(int, clock.split(":"))
    return h * 3600 + m * 60 + s


def session_rows(number, source, record):
    roll_checks = defaultdict(list)
    sightings = [(name, second, where.removesuffix(" (visual check)")) for name, second, where in record["sightings"]]
    for name, roll, second, where in record.get("roll_checks", ()):
        if not roll or visible_roll(roll) != roll or is_judge(name):
            raise ValueError(f"Invalid or excluded roll observation in {source.key}: {roll}")
        label = name or roll
        roll_checks[name_key(label)].append((second, roll))
        sightings.append((label, second, where))

    auto = record["main_tile_observations"]
    exact_times = {name_key(item["name"]): item["visible_seconds"] for item in auto}
    title = record.get("title") or record["video_title"]
    for row in video_rows(source, title, auto, record["method"], sightings):
        name = row["participant_name"]
        key = name_key(name)
        checks = sorted(roll_checks.get(key, ()))
        if len({roll for _, roll in checks}) > 1:
            raise ValueError(f"Different rolls for the same label in {source.key}: {name}")
        second, roll = checks[0] if checks else (None, "")
        result = {
            **row, "session_number": number, "roll_number_shown_in_this_video": roll,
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
                result["evidence_status"] = MAIN_15
            elif gap >= THRESHOLD_SECONDS:
                result["evidence_status"] = SPAN_15
        yield result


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
        main = {row["session_number"] for row in rows if row["evidence_status"] == MAIN_15}
        gaps = {row["session_number"] for row in rows if row["evidence_status"] == SPAN_15} - main
        measured = [float(row["estimated_main_tile_minutes"]) for row in rows if row["estimated_main_tile_minutes"]]
        total = sum(measured)
        best = max(rows, key=lambda row: float(row["estimated_main_tile_minutes"] or 0))
        if main:
            outcome = "yes_15m_in_one_recording"
        elif total >= 15:
            outcome = "yes_15m_cumulative_across_recordings_only"
        elif gaps:
            outcome = "not_proven_only_sightings_15m_apart"
        else:
            outcome = "no"

        def listing(numbers):
            return "; ".join(map(str, sorted(numbers)))

        if checked:
            basis = "visible roll" if len(checked) == len(rows) else "visible roll where shown; otherwise display-name match only"
        else:
            basis = "display-name match only"
        results.append({
            "participant_name": " / ".join(labels),
            "roll_number_as_shown": identity if kind == "roll" else "",
            "roll_number_timestamp_url": checked[0]["roll_number_timestamp_url"] if checked else "",
            "email": "", "fifteen_minute_result": outcome,
            "total_estimated_main_tile_minutes_across_recordings": f"{total:.2f}",
            "strongest_evidence_session_number": best["session_number"],
            "strongest_evidence_url": best["first_seen_url"],
            "recordings_seen": len(seen), "recordings_reviewed": reviewed, "recordings_requested": target,
            "recordings_with_at_least_15m_estimated_main_tile": len(main),
            "other_recordings_with_sightings_at_least_15m_apart": len(gaps),
            "longest_estimated_main_tile_minutes": f"{max(measured):.2f}" if measured else "",
            "session_numbers_seen": listing(seen), "session_numbers_with_at_least_15m_estimated_main_tile": listing(main),
            "other_session_numbers_with_sightings_at_least_15m_apart": listing(gaps), "identity_match_basis": basis,
        })
    return sorted(results, key=lambda row: (
        -float(row["total_estimated_main_tile_minutes_across_recordings"]),
        -row["recordings_seen"], -row["recordings_with_at_least_15m_estimated_main_tile"],
        -row["other_recordings_with_sightings_at_least_15m_apart"],
        -float(row["longest_estimated_main_tile_minutes"] or 0),
        row["participant_name"].casefold(), row["roll_number_as_shown"],
    ))


def build_report(records, target=15):
    seen = set()
    details = []
    for i, record in enumerate(records, 1):
        source = parse_source(record["video_url"], Path.cwd())
        if source.key in seen:
            raise ValueError(f"Duplicate recording: {source.value}")
        details.extend(session_rows(i, source, record))
        seen.add(source.key)
    return details, participant_summary(details, len(seen), target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="JSON list of reviewed recordings")
    parser.add_argument("--details", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--target", type=int, default=15)
    args = parser.parse_args()
    records = json.loads(args.snapshot.read_text(encoding="utf-8"))
    details, summary = build_report(records, args.target)
    write_csv(args.details, DETAIL_FIELDS, details)
    write_csv(args.summary, SUMMARY_FIELDS, summary)
    print(f"{len(records)} recordings: {len(details)} detail rows, {len(summary)} participant/roll groups")


if __name__ == "__main__":
    main()
