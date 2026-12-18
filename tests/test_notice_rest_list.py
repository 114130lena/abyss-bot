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
