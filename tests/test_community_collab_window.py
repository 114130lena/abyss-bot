import unittest
from notice_intelligence import analyze_schedule
from notice_time_roles import extract_times

class CollabWindowTests(unittest.TestCase):
    def test_actual_monday_notice(self):
        body="하요링!! 오늘은! 랑이와 합방!! 오후 8시 입니다!🐯👻 밥두 다 먹었으니까! 일도 얼른 끝내구서 좀 더 일찍 7시반~8시 사이 올께요 도리!! 도리도 저녁밥 맛잇게 먹구 조금 이따 만나요!"
        events=analyze_schedule("월요일 ! !",body,"2026-12-07T18:00:00+09:00")
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]["date"],"2026-12-07")
        self.assertEqual(events[0]["time"],"19:30")
        self.assertEqual(events[0]["time_note"],"~20:00")
        self.assertEqual(events[0]["content"],"20:00 랑이와 합방")

    def test_choice_and_late_window_not_inferred(self):
        self.assertIsNone(extract_times("합방 오후 8시 혹은 9시"))
        self.assertIsNone(extract_times("합방 오후 8시 먼저 9시~10시 사이 올게요"))

    def test_general_patterns(self):
        from datetime import datetime
        posted=datetime(2026,12,7,17,0)
        for body, expected in [
            ("오후 8시에 방송 켜고 9시에 합방해요",("20:00","","21:00")),
            ("저녁 7시 반에 올게요. 8시에 콜라보",("19:30","","20:00")),
            ("오후 7시 반에서 8시 사이에 방송 시작",("19:30","20:00","")),
            ("합방 오후 8시! 먼저 7시 반에 올게요",("19:30","","20:00")),
            ("19:00 방송 시작, 20:00 대회 시작",("19:00","","20:00")),
        ]:
            with self.subTest(body=body):
                self.assertEqual(extract_times(body,posted,True),expected)
        self.assertIsNone(extract_times("7시 반~8시 사이에 올게요"))
        self.assertIsNone(extract_times("오후 8시 혹은 9시 방송 시작"))
