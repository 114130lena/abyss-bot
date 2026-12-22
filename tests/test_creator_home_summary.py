import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from scripts.creator_home_summary import KST, project, project_schedule, history


class HomeSummaryTests(unittest.TestCase):
    def setUp(self):
        self.now = int(datetime(2026, 12, 22, 10, tzinfo=KST).timestamp())

    def test_projection_is_read_only_and_allowlisted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "notice_schedule_state.json"
            row = {"status": "scheduled", "time": "18:00", "source": "https://cafe.naver.com/f-e/cafes/29424353/articles/123?menuid=431", "content": "private body", "evidence": "private evidence"}
            path.write_text(json.dumps({"hanayo:2026-12-22:chzzk": row,
                                       "hanayo:2026-12-21:chzzk": row,
                                       "sakihane:2026-12-23:chzzk": {**row, "source": "https://evil.example/secret"}}))
            original = path.read_bytes()
            (root / "discord_event_delivery_ledger.json").write_text(json.dumps({
                "youtube:UCHAr9pWGS30akL4MQCQT4uQ:abcdefghijk": {"status": "sent", "at": datetime.fromtimestamp(self.now, KST).isoformat(), "receipt": "secret"},
                "cafe:431:124": {"status":"uncertain", "at": datetime.fromtimestamp(self.now, KST).isoformat()},
                "x-original:hanayohiyori:123": {"status": "sent", "at": datetime.fromtimestamp(self.now, KST).isoformat(), "public_title": "공식 글 https://example.test/secret", "body":"private body"},
                "x-original:unknown:123": {"status": "sent", "at": datetime.fromtimestamp(self.now, KST).isoformat()},
            }))
            out = project(root, self.now)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(len(out["schedule"]["hanayo"]), 1)
            self.assertEqual(out["schedule"]["hanayo"][0]["time"], "18:00")
            self.assertEqual(out["schedule"]["sakihane"], [])
            self.assertEqual(set(out["activity"]["hanayo"]), {"youtube", "x-original"})
            self.assertEqual(out["activity"]["hanayo"]["x-original"]["title"], "공식 글")
            self.assertNotIn("private", json.dumps(out))
            self.assertNotIn("secret", json.dumps(out))

    def test_same_day_repeated_changes_and_cancellation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "notice_schedule_state.json"
            key = "hanayo:2026-12-22:unspecified"
            cafe = "https://cafe.naver.com/f-e/cafes/29424353/articles/123?menuid=431"
            x = "https://x.com/HanayoHiyori/status/456"
            row = {"status": "scheduled", "time": "18:00", "source": cafe}
            for i, update in enumerate((row, {**row, "time": "19:30"},
                                       {**row, "time": "21:00", "source": x},
                                       {**row, "time": "", "status": "cancelled", "source": x})):
                path.write_text(json.dumps({
                    key: update,
                    "sakihane:2026-12-22:unspecified": {**row, "source": x},
                    "hanayo:2026-12-23:unspecified": {**row, "source": "https://x.com/unknown/status/123"},
                }))
                result = project_schedule(root, self.now + i)
                self.assertTrue(result["schedule_available"])
                self.assertEqual(len(result["schedule"]["hanayo"]), 1)
                event = result["schedule"]["hanayo"][0]
                self.assertEqual(event["time"], update["time"] or None)
                self.assertEqual(event["status"], update["status"])
                self.assertEqual(event["url"], update["source"])
                self.assertEqual(result["schedule"]["sakihane"], [])

    def test_missing_data_not_normal(self):
        with tempfile.TemporaryDirectory() as directory:
            result = project(Path(directory), self.now)
            self.assertFalse(result["schedule_available"])
            self.assertFalse(result["activity_available"])

    def test_history_uses_actual_observation_not_poll_timestamp(self):
        prior = {"creators": {"hanayo": {"2026-12-21": {"followers": 100}, "2026-01-01": {"followers": 1}}}}
        creators = {"creators": {"hanayo": {"followers": 123, "followers_at": self.now}}}
        subs = {"creators": {"hanayo": {"count": 116000, "source_date": "2026-12-21"}}}
        kurve = {"status":{"7d":"unavailable"}, "periods":{"7d":{"checked_at":self.now, "creators":{"hanayo":{"average_estimate":100}}}}}
        result = history(prior, creators, subs, kurve, self.now)["creators"]["hanayo"]
        self.assertEqual(result, {"2026-12-21":{"followers":100,"subscribers":116000}, "2026-12-22":{"followers":123}})


if __name__ == "__main__":
    unittest.main()
