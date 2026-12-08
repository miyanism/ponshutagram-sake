# -*- coding: utf-8 -*-
import unittest

import sake_reel_story as s


def reel(i, ts, product="REELS"):
    return {"id": i, "media_type": "VIDEO", "media_product_type": product,
            "media_url": f"https://cdn/{i}.mp4", "timestamp": ts}


class OrderTest(unittest.TestCase):
    def test_jst_date(self):
        # UTC 12/6 16:00 = JST 12/7 01:00
        self.assertEqual(s._jst_date("2026-12-06T16:00:00+0000"), "2026-12-07")
        self.assertEqual(s._jst_date("2026-12-06T14:00:00+0000"), "2026-12-06")

    def test_yesterday_new_reel_first(self):
        media = [reel("old", "2026-12-01T10:00:00+0000"), reel("y", "2026-12-07T03:00:00+0000")]
        out = s.order_candidates(media, {"old": "2026-12-05"}, "2026-12-08")
        self.assertEqual(out[0]["id"], "y")

    def test_never_posted_before_posted(self):
        media = [reel("a", "2026-11-01T10:00:00+0000"), reel("b", "2026-11-05T10:00:00+0000"),
                 reel("c", "2026-11-03T10:00:00+0000")]
        out = s.order_candidates(media, {"b": "2026-12-01"}, "2026-12-08")
        self.assertEqual([m["id"] for m in out], ["c", "a", "b"])

    def test_all_posted_oldest_story_date_first(self):
        media = [reel("a", "2026-11-01T10:00:00+0000"), reel("b", "2026-11-05T10:00:00+0000")]
        out = s.order_candidates(media, {"a": "2026-12-07", "b": "2026-12-03"}, "2026-12-08")
        self.assertEqual([m["id"] for m in out], ["b", "a"])

    def test_non_reels_excluded(self):
        media = [reel("feed", "2026-12-07T03:00:00+0000", product="FEED"),
                 {"id": "img", "media_type": "IMAGE", "media_product_type": "FEED", "timestamp": "2026-12-07T03:00:00+0000"},
                 reel("r", "2026-11-01T10:00:00+0000")]
        self.assertEqual([m["id"] for m in s.order_candidates(media, {}, "2026-12-08")], ["r"])

    def test_yesterday_already_posted_not_first(self):
        media = [reel("y", "2026-12-07T03:00:00+0000"), reel("n", "2026-11-01T10:00:00+0000")]
        out = s.order_candidates(media, {"y": "2026-12-07"}, "2026-12-08")
        self.assertEqual(out[0]["id"], "n")


if __name__ == "__main__":
    unittest.main()
