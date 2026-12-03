import unittest
from unittest import mock

import scan_link
from scan_link import collection_urls, expand_links, keep_video, parse_day, split_links


CHANNEL = "https://www.youtube.com/channel/UCaB4vofvbqm_luvtkBw-emw"


class LinkTests(unittest.TestCase):
    def test_links_can_be_pasted_any_way(self):
        text = "https://youtu.be/AAAAAAAAAAA?si=x, https://youtu.be/BBBBBBBBBBB\n\n  https://youtu.be/CCCCCCCCCCC\t"
        self.assertEqual(len(split_links(text)), 3)
        self.assertEqual(split_links(""), [])

    def test_channel_and_playlist_links_are_recognised(self):
        self.assertEqual(collection_urls(CHANNEL), [CHANNEL + "/videos", CHANNEL + "/streams"])
        self.assertEqual(collection_urls("https://www.youtube.com/@tds/streams"), ["https://www.youtube.com/@tds/streams"])
        self.assertEqual(collection_urls("https://youtube.com/@tds/live"), ["https://www.youtube.com/@tds/streams"])
        playlist = "https://www.youtube.com/playlist?list=PL123"
        self.assertEqual(collection_urls(playlist), [playlist])
        for single in ("https://youtu.be/AAAAAAAAAAA", "https://www.youtube.com/live/AAAAAAAAAAA",
                       "https://www.youtube.com/watch?v=AAAAAAAAAAA&list=PL1", "https://example.com/@x", "notes.txt"):
            with self.subTest(single=single):
                self.assertIsNone(collection_urls(single))
        with self.assertRaises(ValueError):
            collection_urls("https://www.youtube.com/@tds/shorts")

    def test_filters(self):
        item = {"title": "TDS Workshop | 8th October 2026", "date": "20261008"}
        self.assertTrue(keep_video(item, "20261001", "workshop"))
        self.assertFalse(keep_video(item, "20261009"))
        self.assertFalse(keep_video(item, match="Ideation"))
        self.assertTrue(keep_video({"title": "Undated", "date": ""}, "20261001"))
        self.assertEqual(parse_day("2026-10-01"), "20261001")
        with self.assertRaises(ValueError):
            parse_day("1 Oct")

    def test_expand_mixes_channels_and_links_without_duplicates(self):
        listed = [
            {"id": "AAAAAAAAAAA", "url": "https://www.youtube.com/watch?v=AAAAAAAAAAA", "title": "New", "date": "20261102"},
            {"id": "BBBBBBBBBBB", "url": "https://www.youtube.com/watch?v=BBBBBBBBBBB", "title": "Old", "date": "20250101"},
        ]
        entries = [(v, None, "arg") for v in (CHANNEL, "https://youtu.be/AAAAAAAAAAA?si=1", "https://youtu.be/CCCCCCCCCCC", "junk")]
        with mock.patch.object(scan_link, "list_collection", return_value=listed), mock.patch("builtins.print"):
            sources, bad, listed_count = expand_links(entries, since="20261001", youtube_only=True)
        self.assertEqual([s.key for s in sources], ["AAAAAAAAAAA", "CCCCCCCCCCC"])
        self.assertEqual(listed_count, 2)
        self.assertEqual(len(bad), 1)

    def test_a_failing_channel_does_not_stop_the_other_links(self):
        def boom(value):
            raise RuntimeError("channel not found")
        entries = [(CHANNEL, None, "arg"), ("https://youtu.be/CCCCCCCCCCC", None, "arg")]
        with mock.patch.object(scan_link, "list_collection", boom), mock.patch("builtins.print"):
            sources, bad, _ = expand_links(entries)
        self.assertEqual([s.key for s in sources], ["CCCCCCCCCCC"])
        self.assertIn("channel not found", bad[0])


if __name__ == "__main__":
    unittest.main()
