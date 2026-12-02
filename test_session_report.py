import unittest

from keyframes import visible_roll
from session_report import MAIN_15, SPAN_15, build_report


def record(vid, names=(), sightings=(), rolls=()):
    return {
        "video_url": f"https://www.youtube.com/watch?v={vid}", "title": vid, "method": "sampled main tile",
        "main_tile_observations": [
            {"name": name, "visible_seconds": seconds, "first": 10, "last": 1200, "samples": 4}
            for name, seconds in names
        ],
        "sightings": sightings, "roll_checks": rolls,
    }


class SessionReportTests(unittest.TestCase):
    def test_15_minutes_is_inclusive_but_gallery_span_is_not_duration(self):
        a = record("ZZ000000000", [("Alex", 900)], [("Robin", 5, "gallery"), ("Robin", 905, "gallery")])
        rows, summary = build_report([a])
        alex, robin = rows
        self.assertEqual(alex["evidence_status"], MAIN_15)
        self.assertEqual(robin["evidence_status"], SPAN_15)
        self.assertEqual(robin["estimated_main_tile_minutes"], "")
        self.assertEqual(summary[0]["fifteen_minute_result"], "yes_15m_in_one_recording")
        self.assertEqual(summary[0]["total_estimated_main_tile_minutes_across_recordings"], "15.00")
        self.assertEqual(summary[0]["recordings_with_at_least_15m_estimated_main_tile"], 1)
        self.assertEqual(summary[1]["other_recordings_with_sightings_at_least_15m_apart"], 1)

    def test_cumulative_minutes_are_labelled_separately(self):
        rows = [record(f"AA00000000{i}", [("Alex", 400)]) for i in range(3)]
        details, summary = build_report(rows)
        self.assertEqual(summary[0]["fifteen_minute_result"], "yes_15m_cumulative_across_recordings_only")
        self.assertEqual(summary[0]["recordings_with_at_least_15m_estimated_main_tile"], 0)
        self.assertEqual(summary[0]["total_estimated_main_tile_minutes_across_recordings"], "20.01")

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
        a = record("AA000000000", "", [("Alex", 59, "main tile")])
        b = {**a, "video_url": "https://youtu.be/AA000000000?t=42"}
        with self.assertRaisesRegex(ValueError, "Duplicate recording"):
            build_report([a, b])


if __name__ == "__main__":
    unittest.main()
