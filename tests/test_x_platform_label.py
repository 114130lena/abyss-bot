"""X shares the color-dot platform label without breaking historical cards."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import discord_v2 as v2
import discord_event_dedup as dedup
import delivery_review
import fanart_url_media
import resilience


class XPlatformLabelTests(unittest.TestCase):
    def test_new_cards_have_one_consistent_platform_label(self):
        for platform, expected in (("x", "🔵 X"), ("youtube", "🔴 YOUTUBE"),
                                   ("chzzk", "🟢 CHZZK · LIVE"), ("cafe", "🟢 NAVER CAFE")):
            with self.subTest(platform=platform):
                payload = v2.alert(platform, "하나요 히요리", title="Test",
                                   url="https://example.com/post", ping=False,
                                   schedule_events=[])
                labels = [p["content"] for c in payload["components"] if c["type"] == 17
                          for p in c["components"] if p["type"] == 10]
                self.assertEqual(labels.count("**" + expected + "**"), 1)
                self.assertNotIn("**𝕏 X**", labels)
        self.assertEqual(resilience._error_operation("X RSS"), "🔵 X · 게시물 처리 실패")
        self.assertEqual(resilience._error_operation("X 스페이스"), "🔵 X · 스페이스 처리 실패")

    def test_old_and_new_receipt_labels_match_same_exact_event(self):
        spec = dedup._official_source("x-original:hanayohiyori:12345")
        for label in v2.X_PLATFORM_LABELS:
            with self.subTest(label=label):
                msg = {"webhook_id": "111", "channel_id": "222", "components": [
                    {"type": 17, "components": [
                        {"type": 10, "content": "## 하나요 히요리 HANAYO HIYORI"},
                        {"type": 10, "content": "**" + label + "**\n▶️ [원본 X 영상 보기](https://x.com/HanayoHiyori/status/12345)"},
                        {"type": 10, "content": "## [공식 게시물](https://x.com/HanayoHiyori/status/12345)"},
                    ]}]}
                self.assertTrue(dedup._receipt_matches(msg, spec, "111", "222"))
                self.assertFalse(dedup._receipt_matches(msg, spec, "other", "222"))
                msg["components"][0]["components"][2]["content"] = "## [다른 게시물](https://x.com/HanayoHiyori/status/99999)"
                self.assertFalse(dedup._receipt_matches(msg, spec, "111", "222"))

    def test_old_and_new_labels_preserve_native_images_and_review_platform(self):
        for label in v2.X_PLATFORM_LABELS:
            with self.subTest(label=label):
                payload = {"components": [{"type": 17, "components": [
                    {"type": 10, "content": "**" + label + "**"},
                    {"type": 12, "items": [{"media": {"url": "https://pbs.twimg.com/media/photo.jpg"}}]},
                ]}]}
                self.assertTrue(fanart_url_media.has_post_photos(payload))
                with tempfile.TemporaryDirectory() as temp:
                    journal = Path(temp) / "review.jsonl"
                    with patch.object(delivery_review, "JOURNAL", journal):
                        delivery_review.record(payload, "ReadTimeout")
                    self.assertEqual(json.loads(journal.read_text())["platform"], "x")


if __name__ == "__main__":
    unittest.main()
