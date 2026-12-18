import unittest
from datetime import datetime
from notice_analyzer import rest_list

class RestListTests(unittest.TestCase):
    def test_public_notice(self):
        posted = datetime.fromisoformat("2026-12-18T15:12:00+09:00")
        for line in ("19일 20일은 휴방이니 오늘 재미있게 놀아봅시다", "19일, 20일 휴방", "19일과 20일 휴방"):
            self.assertEqual(rest_list(line, posted), ("2026-12-19", "2026-12-20"))
        self.assertEqual(rest_list("19일 20일 휴방이 아닙니다", posted), ())
        self.assertEqual(rest_list("19일 20일 휴방할 수도 있어요", posted), ())
        self.assertIsNone(rest_list("20일 휴방", posted))

    def test_full_schedule(self):
        from notice_intelligence import analyze_schedule
        events = analyze_schedule("12월 18일 방송 일정!", "오늘 방송은 오후 6시부터 시작합니다~!\n19일 20일은 휴방이니 오늘 재미있게 놀아봅시다!", "2026-12-18T15:12:00+09:00", group="sakihane")
        self.assertEqual({(e["date"], e["status"]) for e in events}, {("2026-12-18", "scheduled"), ("2026-12-19", "break"), ("2026-12-20", "break")})
        self.assertEqual(next(e["time"] for e in events if e["date"] == "2026-12-18"), "18:00")
