import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import review


def observation(name, visible_seconds, first, last, samples=2):
    return {"name": name, "visible_seconds": visible_seconds, "first": first, "last": last, "samples": samples}


class ReviewTests(unittest.TestCase):
    def test_deduplicate_youtube_links_and_skip_invalid_entry(self):
        sources, errors = review.read_sources([
            "https://youtu.be/5VlLzRRk3H4?si=xyz",
            "https://www.youtube.com/watch?v=5VlLzRRk3H4&t=23s",
            "https://www.youtube.com/playlist?list=PLexample",
        ], None)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].link(23), "https://www.youtube.com/watch?v=5VlLzRRk3H4&t=23s")
        self.assertEqual(len(errors), 1)

    def test_local_file_list_entries_resolve_relative_to_the_list(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "my recording.mp4").touch()
            video_list = root / "videos.txt"
            video_list.write_text("# list\n\nmy recording.mp4\n")
            sources, errors = review.read_sources([], video_list)
            self.assertFalse(errors)
            self.assertEqual(sources[0].local_path, root / "my recording.mp4")
            self.assertEqual(sources[0].link(9), "")

    def test_judges_excluded_and_numbers_not_exported(self):
        for name in ("Anand S", "Carlton D'Silva", "Prasanna S", "HRITIK ROSHAN MAURYA", "Mayank Poddar",
                     "Jaideep Medavarapu", "Jaideep", "Agrim Srivastava", "Hritik Roshan Maury"):
            with self.subTest(name=name):
                self.assertTrue(review.is_judge(name))
        self.assertEqual(review.clean_display_name("25F2007813 ALEX EXAMPLE"), "Alex Example")
        self.assertEqual(review.clean_display_name("23F2001992 JAIDEEP"), "")
        self.assertEqual(review.clean_display_name("24DS3000094"), "")
        self.assertEqual(review.clean_display_name("email@example.com"), "")
        self.assertFalse(review.is_judge("Jaideep Singh"))
        for ocr in ("Anand Se", "Anand Sy", "Carlton D", "Prasanna 5", "Mayank P"):
            self.assertTrue(review.is_judge(ocr), ocr)
        for student in ("Anand Sharma", "Prasanna Kumar", "Mayank Jain", "Anandita", "Biplab Biswas"):
            self.assertFalse(review.is_judge(student), student)

    def test_gaps_are_not_credited_and_threshold_is_five_minutes_inclusive(self):
        self.assertEqual(review.THRESHOLD_SECONDS, 300)
        row, = review.sample_names(["Alex", *([""] * 322), "ALEX"], 3)
        self.assertEqual(row, observation("Alex", 3, 0, 969))
        self.assertEqual(review.evidence(row), "sightings_at_least_5m_apart_only")
        self.assertEqual(review.evidence(observation("Alex", 299.9, 0, 299)), "seen_but_threshold_not_shown")
        self.assertEqual(review.evidence(observation("Alex", 300, 0, 300)), "estimated_on_screen_at_least_5m")
        self.assertEqual(review.evidence(observation("Alex", 900.5, 0, 1200)), "estimated_on_screen_at_least_5m")

    def test_fractional_seconds_format_cleanly(self):
        self.assertEqual(review.timestamp(0.0), "00:00:00")
        self.assertEqual(review.timestamp(3725.6), "01:02:06")
        source = review.parse_source("https://youtu.be/5VlLzRRk3H4", Path.cwd())
        self.assertTrue(source.link(12.7).endswith("&t=13s"))

    def test_csv_write_is_atomic_and_leaves_no_temp_files(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.csv"
            review.write_csv(target, ("a", "b"), [{"a": "=1+1", "b": "x", "extra": "ignored"}])
            self.assertEqual(target.read_bytes().decode("utf-8-sig"), "a,b\r\n'=1+1,x\r\n")
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["out.csv"])

    def test_roster_matches_exact_alias_only_and_excludes_judge_email(self):
        with TemporaryDirectory() as tmp:
            roster = Path(tmp) / "roster.csv"
            roster.write_text("name,email,aliases\nAlex Doe,alex@example.com,Alex D\n"
                              "Jo Smith,jo@example.com,Shared\nJo West,west@example.com,Shared\n"
                              "Moderator,22f3002460@example.com,Host\n", encoding="utf-8")
            index, blocked = review.load_roster(roster)
        rows = review.prepare_rows([observation(name, 960, 0, 1200) for name in
                                    ("Alex D", "Alexander", "Shared", "Host", "Carlton D’Silva")], index, blocked)
        self.assertEqual({r["name"]: r["email"] for r in rows},
                         {"Alex Doe": "alex@example.com", "Alexander": "", "Shared": ""})

    def test_shortlist_prefers_visible_minutes_and_deduplicates_batch(self):
        a = review.parse_source("https://youtu.be/5VlLzRRk3H4", Path.cwd())
        b = review.parse_source("https://youtu.be/Z1234567890", Path.cwd())
        rows = review.prepare_rows([
            observation("Alex", 960, 0, 1000), observation("Bailey", 72, 0, 1000),
            observation("Cameron", 24, 0, 1200), observation("Drew", 300, 0, 330),
        ], {}, set())
        rows_b = review.prepare_rows([observation("Alex", 1008, 0, 1500)], {}, set())
        self.assertEqual([r["name"] for r in review.shortlist(rows, 2)], ["Alex", "Drew"])
        batch = review.batch_shortlist([(a, r) for r in rows] + [(b, r) for r in rows_b], 3)
        self.assertEqual([r["name"] for r in batch], ["Alex", "Drew", "Bailey"])
        self.assertEqual(batch[0]["source"], b)

    def test_csv_values_cannot_be_interpreted_as_formulas(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "output.csv"
            review.write_csv(path, ["name"], [{"name": "=1+2"}])
            with path.open(encoding="utf-8-sig") as handle:
                self.assertEqual(next(csv.DictReader(handle))["name"], "'=1+2")


if __name__ == "__main__":
    unittest.main()
