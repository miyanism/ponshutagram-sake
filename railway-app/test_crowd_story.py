# -*- coding: utf-8 -*-
"""crowd_story.decide / stage_file のテスト（ネットワークに触らない）。 python -m unittest test_crowd_story"""
import datetime
import unittest

import crowd_story as cs

UTC = datetime.timezone.utc


def jst(y, mo, d, h, mi):
    return datetime.datetime(y, mo, d, h, mi, tzinfo=cs.JST).astimezone(UTC)


def status(groups, checked_min_ago=5, now=None, night=0, err_min_ago=None, closed=False):
    now = now or jst(2026, 12, 5, 19, 5)
    t = (now - datetime.timedelta(minutes=checked_min_ago)).isoformat()
    s = {"currentGroups": groups,
         "lastCheck": {"time": t, "closed": closed, "nightTables": night},
         "lastCheckError": None}
    if err_min_ago is not None:
        s["lastCheckError"] = {"time": (now - datetime.timedelta(minutes=err_min_ago)).isoformat(),
                               "error": "boom"}
    return s


class StageTest(unittest.TestCase):
    def test_stages(self):
        want = {0: "crowd_0.jpg", 1: "crowd_1.jpg", 2: "crowd_2.jpg", 3: "crowd_3.jpg",
                4: "crowd_4.jpg", 5: "crowd_5.jpg", 6: "crowd_5.jpg", 7: "crowd_7.jpg", 9: "crowd_7.jpg"}
        for g, f in want.items():
            self.assertEqual(cs.stage_file(g, 0), f, g)

    def test_fully_booked_tonight_is_crowded_not_full(self):
        self.assertEqual(cs.stage_file(2, 7), "crowd_7.jpg")


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.now = jst(2026, 12, 5, 19, 5)  # 土曜 19:05

    def test_post(self):
        self.assertEqual(cs.decide(status(3, now=self.now), self.now), ("post", "crowd_3.jpg"))

    def test_closed_day_silent(self):
        self.assertEqual(cs.decide(status(-1, now=self.now), self.now)[0], "skip")

    def test_stale_alerts(self):
        self.assertEqual(cs.decide(status(3, checked_min_ago=40, now=self.now), self.now)[0], "alert")
        self.assertEqual(cs.decide(status(3, checked_min_ago=39, now=self.now), self.now)[0], "post")

    def test_old_error_ignored_new_error_alerts(self):
        self.assertEqual(cs.decide(status(3, err_min_ago=120, now=self.now), self.now)[0], "post")
        self.assertEqual(cs.decide(status(3, checked_min_ago=20, err_min_ago=5, now=self.now),
                                   self.now)[0], "alert")

    def test_missing_lastcheck_alerts(self):
        s = status(3, now=self.now)
        s["lastCheck"] = {"time": None}
        self.assertEqual(cs.decide(s, self.now)[0], "alert")

    def test_tuesday_23_skip(self):
        tue23 = jst(2026, 12, 8, 23, 5)  # 火曜
        self.assertEqual(cs.decide(status(2, now=tue23), tue23)[0], "skip")
        wed23 = jst(2026, 12, 9, 23, 5)
        self.assertEqual(cs.decide(status(2, now=wed23), wed23), ("post", "crowd_2.jpg"))

    def test_outside_hours_skip(self):
        t = jst(2026, 12, 5, 17, 5)
        self.assertEqual(cs.decide(status(2, now=t), t)[0], "skip")


class RefreshTest(unittest.TestCase):
    def test_only_monday_18(self):
        import ig_token_refresh as itr
        calls = []
        orig = (itr.refresh_token, itr.railway_upsert_shared, cs.story_rotate.notify_line, itr.RAILWAY_TOKEN)
        itr.refresh_token = lambda t: calls.append("refresh") or {"access_token": "NEW", "expires_in": 5184000}
        itr.railway_upsert_shared = lambda n, v: calls.append(("upsert", n, v))
        cs.story_rotate.notify_line = lambda m: calls.append("line")
        itr.RAILWAY_TOKEN = "x"
        try:
            cs.SAKE_TOKEN = "OLD"
            cs.maybe_refresh_sake_token(jst(2026, 12, 8, 18, 5))   # 火曜＝何もしない
            self.assertEqual(calls, [])
            cs.maybe_refresh_sake_token(jst(2026, 12, 7, 19, 5))   # 月曜19時＝何もしない
            self.assertEqual(calls, [])
            cs.maybe_refresh_sake_token(jst(2026, 12, 7, 18, 5))   # 月曜18時＝更新
            self.assertIn(("upsert", "IG_SAKE_ACCESS_TOKEN", "NEW"), calls)
            self.assertEqual(cs.SAKE_TOKEN, "NEW")
        finally:
            itr.refresh_token, itr.railway_upsert_shared, cs.story_rotate.notify_line, itr.RAILWAY_TOKEN = orig


if __name__ == "__main__":
    unittest.main()
