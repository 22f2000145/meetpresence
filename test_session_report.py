import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import time
import unittest
from unittest import mock

import scan_link
from keyframes import visible_roll
from review import THRESHOLD_SECONDS, parse_source
from session_report import (
    MAIN_STATUS, QUALIFIED_COUNT, RESULT_FIELD, SPAN_COUNT, SPAN_STATUS, build_report, write_reports,
)


def record(vid, names=(), sightings=(), rolls=()):
    return {
        "video_url": f"https://www.youtube.com/watch?v={vid}", "title": vid, "method": "sampled main tile",
        "main_tile_observations": [
            {"name": name, "visible_seconds": seconds, "first": 10, "last": 1200, "samples": 4}
            for name, seconds in names
        ],
        "sightings": sightings, "roll_checks": rolls,
    }


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class SessionReportTests(unittest.TestCase):
    def test_threshold_is_five_minutes(self):
        self.assertEqual(THRESHOLD_SECONDS, 300)
        self.assertEqual(MAIN_STATUS, "estimated_main_tile_at_least_5m")
        self.assertEqual(RESULT_FIELD, "result_5m")

    def test_5_minutes_is_inclusive_but_gallery_span_is_not_duration(self):
        a = record("ZZ000000000", [("Alex", 300)], [("Robin", 5, "gallery"), ("Robin", 305, "gallery")])
        rows, summary = build_report([a])
        alex, robin = rows
        self.assertEqual(alex["evidence_status"], MAIN_STATUS)
        self.assertEqual(robin["evidence_status"], SPAN_STATUS)
        self.assertEqual(robin["estimated_main_tile_minutes"], "")
        self.assertEqual(summary[0][RESULT_FIELD], "yes_5m_in_one_recording")
        self.assertEqual(summary[0]["total_estimated_main_tile_minutes_across_recordings"], "5.00")
        self.assertEqual(summary[0][QUALIFIED_COUNT], 1)
        self.assertEqual(summary[1][SPAN_COUNT], 1)

    def test_just_under_5_minutes_does_not_qualify(self):
        rows, summary = build_report([record("ZZ000000000", [("Alex", 299)])])
        self.assertNotEqual(rows[0]["evidence_status"], MAIN_STATUS)
        self.assertEqual(summary[0][QUALIFIED_COUNT], 0)

    def test_cumulative_minutes_are_labelled_separately(self):
        rows = [record(f"AA00000000{i}", [("Alex", 120)]) for i in range(3)]
        details, summary = build_report(rows)
        self.assertEqual(summary[0][RESULT_FIELD], "yes_5m_cumulative_across_recordings_only")
        self.assertEqual(summary[0][QUALIFIED_COUNT], 0)
        self.assertEqual(summary[0]["total_estimated_main_tile_minutes_across_recordings"], "6.00")

    def test_csvs_contain_only_students_at_or_over_5_minutes(self):
        records = [
            record("AA000000000", [("Alex", 400), ("Bailey", 120), ("Casey", 300)]),
            record("BB000000000", [("Alex", 60), ("Bailey", 200), ("Drew", 299.9)]),
        ]
        with TemporaryDirectory() as tmp:
            d, s = Path(tmp) / "d.csv", Path(tmp) / "s.csv"
            write_reports(records, d, s)
            details, summary = read(d), read(s)
        self.assertEqual(
            sorted((row["participant_name"], row["session_number"]) for row in details),
            [("Alex", "1"), ("Casey", "1")],
        )
        self.assertTrue(all(row["evidence_status"] == MAIN_STATUS for row in details))
        self.assertTrue(all(float(row["estimated_main_tile_minutes"]) >= 5 for row in details))
        self.assertEqual(sorted(row["participant_name"] for row in summary), ["Alex", "Casey"])
        alex = next(row for row in summary if row["participant_name"] == "Alex")
        self.assertEqual(alex["recordings_seen"], "2")
        self.assertEqual(alex["total_estimated_main_tile_minutes_across_recordings"], "7.67")

    def test_times_present_and_one_csv_per_video(self):
        records = [
            {**record("BB000000000", [("Alex", 400), ("Bailey", 120)]), "upload_date": "20261102"},
            {**record("AA000000000", [("Alex", 310), ("Casey", 300)]), "upload_date": "20261020"},
            {**record("CC000000000", [("Bailey", 30)]), "upload_date": "20261110"},
        ]
        with TemporaryDirectory() as tmp:
            d, s, per = Path(tmp) / "d.csv", Path(tmp) / "s.csv", Path(tmp) / "per"
            per.mkdir()
            (per / "99 old [ZZ000000000].csv").write_text("stale")
            (per / "my notes.csv").write_text("keep")
            write_reports(records, d, s, per_video_dir=per)
            summary = read(s)
            files = sorted(p.name for p in per.iterdir())
            first = read(per / files[0])
            third = read(per / files[2])
        alex = next(row for row in summary if row["participant_name"] == "Alex")
        self.assertEqual(alex["videos_present_5min_plus"], "2")
        self.assertEqual(alex["videos_seen_any_duration"], "2")
        bailey = [row for row in summary if row["participant_name"] == "Bailey"]
        self.assertEqual(bailey, [])  # seen twice, never 5+ minutes
        self.assertEqual(alex["videos_present_5min_plus_list"], "1. AA000000000 (5.17 min); 2. BB000000000 (6.67 min)")
        self.assertEqual(summary[0]["participant_name"], "Alex")
        self.assertEqual(files, [
            "01 2026-10-20 AA000000000 [AA000000000].csv", "02 2026-11-02 BB000000000 [BB000000000].csv",
            "03 2026-11-10 CC000000000 [CC000000000].csv", "my notes.csv",
        ])
        self.assertEqual(
            [(r["participant_name"], r["videos_seen_any_duration"], r["videos_present_5min_plus"]) for r in first],
            [("Alex", "2", "2"), ("Casey", "1", "1")],
        )
        self.assertEqual(third, [])

    def test_seen_count_differs_from_5_minute_count(self):
        records = [record("AA000000000", [("Alex", 400)]), record("BB000000000", [("Alex", 60)]),
                   record("CC000000000", [("Alex", 30)])]
        with TemporaryDirectory() as tmp:
            write_reports(records, Path(tmp) / "d.csv", Path(tmp) / "s.csv")
            alex, = read(Path(tmp) / "s.csv")
        self.assertEqual((alex["videos_seen_any_duration"], alex["videos_present_5min_plus"]), ("3", "1"))

    def test_session_date_prefers_the_title(self):
        from session_report import session_date
        cases = {
            "TDS Bootcamp Session 1 | 8th October 2026": "20261008",
            "TDS - Workshop | November 21st 2026": "20261121",
            "TDS - Workshop - 7 Nov": "20261107",
            "TDS Course Ideation 30 Nov 2026 | ROE Discussion": "20261130",
            "26-10-05 TDS Course Ideation": "20261005",
            "Workshop | WebMCP | 24th October": "20261024",
            "No date here": "20261202",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(session_date({"title": title, "upload_date": "20261202"}), expected)

    def test_empty_input_still_writes_csv_headers(self):
        with TemporaryDirectory() as tmp:
            d, s = Path(tmp) / "d.csv", Path(tmp) / "s.csv"
            write_reports([], d, s)
            self.assertIn("participant_name", d.read_text(encoding="utf-8-sig"))
            self.assertIn("participant_name", s.read_text(encoding="utf-8-sig"))

    def test_roll_only_sighting_joins_named_roll_not_guessed_in_detail(self):
        a = record("AA000000000", rolls=[("Alex", "24DS3000001", 10, "main tile")])
        b = record("BB000000000", rolls=[("", "24DS3000001", 42, "gallery")])
        c = record("CC000000000", sightings=[("Alex", 59, "main tile")])
        rows, summary = build_report([a, b, c])
        self.assertEqual(rows[1]["participant_name"], "")
        self.assertEqual(rows[1]["roll_number_shown_in_this_video"], "24DS3000001")
        self.assertFalse(rows[2]["roll_number_shown_in_this_video"])
        self.assertEqual(summary[0]["session_numbers_seen"], "1; 2; 3")
        self.assertIn("display-name match only", summary[0]["identity_match_basis"])

    def test_visible_rolls_cannot_be_inferred_from_other_text(self):
        self.assertEqual(visible_roll("25f2007813 Name"), "25F2007813")
        for label in ("24f3000 Name", "25f2007813@example.org", "Name 25f2007813", "22f3002460 Judge"):
            with self.subTest(label=label):
                self.assertEqual(visible_roll(label), "")

    def test_recording_cannot_be_double_counted(self):
        a = record("AA000000000", [("Alex", 400)])
        b = {**a, "video_url": "https://youtu.be/AA000000000?t=42"}
        rows, summary = build_report([a, b])
        self.assertEqual(len(rows), 1)
        self.assertEqual(summary[0]["recordings_seen"], 1)

    def test_bad_records_are_skipped_not_fatal(self):
        good = record("AA000000000", [("Alex", 400)])
        conflicting = record(
            "BB000000000", [("Sam", 400)],
            rolls=[("Sam", "24DS3000001", 5, "main tile"), ("Sam", "24DS3000002", 9, "main tile")],
        )
        bad_roll = record("CC000000000", [("Kim", 400)], rolls=[("Kim", "not-a-roll", 5, "main tile")])
        broken = [
            {"video_url": "not a link"}, {"no_url": True}, None,
            {"video_url": "https://youtu.be/DD000000000", "main_tile_observations": [{"bad": 1}]},
            {"video_url": "https://youtu.be/EE000000000", "main_tile_observations": "oops"},
        ]
        with mock.patch("session_report.warn"):
            rows, summary = build_report([good, *broken, conflicting, bad_roll])
        names = {row["participant_name"] for row in rows}
        self.assertTrue({"Alex", "Sam", "Kim"} <= names)
        sam = next(row for row in rows if row["participant_name"] == "Sam")
        self.assertEqual(sam["roll_number_shown_in_this_video"], "")


class MediaCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.source = parse_source("https://youtu.be/AA000000000", Path.cwd())

    def tearDown(self):
        self.tmp.cleanup()

    def fake_download(self, source, folder):
        media = folder / f"{source.key}.media.mp4"
        media.write_bytes(b"video")
        (folder / "leftover.part").write_bytes(b"x")
        self.downloaded = media
        return media

    def fake_scan(self, vid, entry, output):
        self.assertTrue(Path(entry["path"]).is_file())
        (output / f"{vid}.scan.json").write_text('{"track": [[0, "Alex"]], "names": []}')
        return "ok"

    def leftover_media(self):
        return [p for p in (self.work / "tmp").rglob("*") if p.is_file()]

    def test_video_is_deleted_after_a_successful_scan(self):
        with mock.patch.object(scan_link, "download_media", self.fake_download), \
             mock.patch.object(scan_link, "scan_one", self.fake_scan), \
             mock.patch.object(scan_link, "media_duration", return_value=60.0), \
             mock.patch("builtins.print"):
            data, _ = scan_link.ensure_scan(self.source, self.work, False, False, 60.0)
        self.assertEqual(data["track"], [[0, "Alex"]])
        self.assertFalse(self.downloaded.exists())
        self.assertEqual(self.leftover_media(), [])
        self.assertEqual(list((self.work / "tmp").iterdir()), [])

    def test_video_is_deleted_when_the_scan_fails(self):
        def boom(*args):
            raise RuntimeError("ocr exploded")
        with mock.patch.object(scan_link, "download_media", self.fake_download), \
             mock.patch.object(scan_link, "scan_one", boom), \
             mock.patch.object(scan_link, "media_duration", return_value=60.0), \
             mock.patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "ocr exploded"):
                scan_link.ensure_scan(self.source, self.work, False, False, 60.0)
        self.assertEqual(self.leftover_media(), [])

    def test_video_is_deleted_when_the_download_fails(self):
        def failing_download(source, folder):
            (folder / f"{source.key}.media.mp4").write_bytes(b"half")
            raise RuntimeError("network down")
        with mock.patch.object(scan_link, "download_media", failing_download), mock.patch("builtins.print"):
            with self.assertRaisesRegex(RuntimeError, "network down"):
                scan_link.ensure_scan(self.source, self.work, False, False, 60.0)
        self.assertEqual(self.leftover_media(), [])

    def test_corrupt_cached_scan_is_rescanned(self):
        scans = self.work / "scans"
        scans.mkdir()
        (scans / f"{self.source.key}.scan.json").write_text("{not json")
        with mock.patch.object(scan_link, "download_media", self.fake_download), \
             mock.patch.object(scan_link, "scan_one", self.fake_scan), \
             mock.patch.object(scan_link, "media_duration", return_value=60.0), \
             mock.patch("builtins.print"):
            data, _ = scan_link.ensure_scan(self.source, self.work, False, False, 60.0)
        self.assertEqual(data["track"], [[0, "Alex"]])
        self.assertEqual(self.leftover_media(), [])

    def test_stale_downloads_from_a_crash_are_swept(self):
        stale = self.work / "tmp" / "AA000000000-old"
        stale.mkdir(parents=True)
        (stale / "AA000000000.media.mp4").write_bytes(b"video")
        fresh = self.work / "tmp" / "BB000000000-new"
        fresh.mkdir()
        old = time.time() - 7 * 3600
        os.utime(stale, (old, old))
        self.assertEqual(scan_link.sweep_stale_media(self.work), 1)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(scan_link.sweep_stale_media(self.work, older_than=0), 1)
        self.assertFalse(fresh.exists())

    def test_unreadable_record_files_are_skipped(self):
        folder = self.work / "records"
        folder.mkdir()
        (folder / "bad.json").write_text("{oops")
        (folder / "good.json").write_text('{"video_url": "https://youtu.be/AA000000000"}')
        with mock.patch("builtins.print"):
            records = scan_link.load_records(self.work, self.work / "missing.json", True)
        self.assertEqual(list(records), ["AA000000000"])


if __name__ == "__main__":
    unittest.main()
