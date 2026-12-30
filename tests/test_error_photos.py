import json
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
import requests
import resilience
import cafe_notifier

class ErrorPhotoTests(unittest.TestCase):
    def setUp(self):
        self.last = patch.object(resilience, "_last_alert", {})
        self.webhook = patch.object(resilience, "BROADCAST_WEBHOOK", "https://example.invalid/live?thread_id=123&wait=false")
        self.last.start()
        self.webhook.start()
        self.addCleanup(self.last.stop)
        self.addCleanup(self.webhook.stop)

    def test_first_failure_attaches_exact_creator_photo(self):
        cases = (("X RSS", "error_hanayo.png"), ("후야 X RSS", "error_sakihane.webp"),
                 ("네이버 카페 431", "error_hanayo.png"), ("네이버 카페 382", "error_sakihane.webp"),
                 ("치지직 36ddb9bb4f17593b60f1b63cec86611d", "error_sakihane.webp"),
                 ("YouTube UCHAr9pWGS30akL4MQCQT4uQ", "error_hanayo.png"),
                 ("CHZZK replay", "error_hanayo.png"))
        with patch.object(resilience.requests, "post", return_value=Mock(status_code=200, json=Mock(return_value={"channel_id": "123"}))) as post:
            for service, filename in cases:
                resilience.warn_failure(service, 1, RuntimeError("test"))
                args, kw = post.call_args
                body = json.loads(kw["data"]["payload_json"])
                self.assertEqual(args[0], "https://example.invalid/live?thread_id=123&wait=true")
                self.assertEqual(body["attachments"][0]["filename"], filename)
                self.assertEqual(body["content"].splitlines()[0], ("도리야!" if "hanayo" in filename else "바쿠야!") + " 오류가 났어요~")
                self.assertTrue(body["content"].splitlines()[1].startswith("-# "))
                self.assertIn("원인 확인 필요", body["content"])
                self.assertNotIn("test", body["content"])
                self.assertEqual(body["allowed_mentions"], {"parse": []})
                self.assertEqual(kw["files"]["files[0]"][1], Path(resilience.__file__).with_name(filename).read_bytes())
            self.assertEqual(post.call_count, len(cases))

    def test_safe_platform_and_reason_labels(self):
        cases = (
            ("CHZZK replay", requests.ReadTimeout("secret"), "🟢 CHZZK · 다시보기 처리 실패 (응답 시간 초과)"),
            ("후야 X RSS", requests.ConnectionError("secret"), "🔵 X · 게시물 처리 실패 (연결 오류)"),
            ("네이버 카페 382", ValueError("secret"), "🟢 NAVER CAFE · 게시물 처리 실패 (데이터 또는 설정 오류)"),
        )
        for service, error, label in cases:
            with self.subTest(service=service):
                with patch.object(resilience.requests, "post", return_value=Mock(status_code=200, json=Mock(return_value={"channel_id": "123"}))) as post:
                    resilience.warn_failure(service, 1, error)
                    body = json.loads(post.call_args.kwargs["data"]["payload_json"])
                    self.assertEqual(body["content"].splitlines()[1], "-# " + label)
                    self.assertNotIn("secret", body["content"])
        for code, expected in ((401, "인증 실패"), (403, "접근 거부"), (429, "요청 제한"), (503, "서버 응답 오류")):
            response = requests.Response()
            response.status_code = code
            error = requests.HTTPError("secret", response=response)
            self.assertIn(expected, resilience._error_reason(error))
            self.assertNotIn("secret", resilience._error_reason(error))

    def test_repeated_failure_does_not_spam(self):
        with patch.object(resilience.requests, "post", return_value=Mock(status_code=200, json=Mock(return_value={"channel_id": "123"}))) as post:
            for attempt in range(1, 6):
                resilience.warn_failure("X RSS", attempt, RuntimeError("test"))
            self.assertEqual(post.call_count, 1)

    def test_shared_failure_is_not_attributed_to_creator(self):
        with patch.object(resilience.requests, "post", return_value=Mock(status_code=200, json=Mock(return_value={"channel_id": "123"}))) as post:
            resilience.warn_failure("치지직 unknown", 1, RuntimeError("후야"))
            post.assert_not_called()
            resilience.warn_failure("치지직 unknown", 3, RuntimeError("후야 secret"))
            post.assert_called_once()
            payload = post.call_args.kwargs["json"]
            self.assertIn("어비스봇", payload["content"])
            self.assertNotIn("후야", payload["content"])
            self.assertNotIn("secret", payload["content"])
            self.assertNotIn("files", post.call_args.kwargs)

    def test_missing_image_preserves_text_warning(self):
        with patch.object(resilience.Path, "read_bytes", side_effect=FileNotFoundError), patch.object(resilience.requests, "post", return_value=Mock(status_code=200, json=Mock(return_value={"channel_id": "123"}))) as post:
            resilience.warn_failure("X RSS", 1, RuntimeError("test"))
            post.assert_called_once()
            self.assertIn("도리야! 오류가 났어요~", post.call_args.kwargs["json"]["content"])
            self.assertNotIn("files", post.call_args.kwargs)

    def test_uncertain_delivery_never_retried(self):
        with patch.object(resilience.requests, "post", side_effect=requests.ReadTimeout) as post:
            resilience.warn_failure("X RSS", 1, RuntimeError("test"))
            post.assert_called_once()

    def test_live_delivery_failure_warns_after_persisting_review_state(self):
        import main
        key = "test-event"
        cid = "49d2c3cf8f0b2843d934ec15e82bb54c"
        state = {key: {"status": "queued", "live": {"channel_id": cid}}}
        error = requests.ReadTimeout("test")
        with patch.object(main, "_read_live_outbox", return_value=state), patch.object(main, "send_discord_notification", side_effect=error), patch("discord_event_dedup.get_status", return_value="uncertain"), patch.object(main, "save_json") as save, patch.object(main, "warn_failure") as warn:
            main._deliver_live_notification(key)
            save.assert_called_once()
            warn.assert_called_once_with("치지직 " + cid, 1, error)
            self.assertEqual(state[key]["status"], "needs_review")

    def test_confirmed_live_receipt_never_warns(self):
        import main
        key = "test-event"
        state = {key: {"status": "queued", "live": {"channel_id": "49d2c3cf8f0b2843d934ec15e82bb54c"}}}
        with patch.object(main, "_read_live_outbox", return_value=state), patch.object(main, "send_discord_notification", side_effect=ValueError("after receipt")), patch("discord_event_dedup.get_status", return_value="sent"), patch.object(main, "save_json"), patch.object(main, "warn_failure") as warn:
            main._deliver_live_notification(key)
            warn.assert_not_called()
            self.assertNotIn(key, state)

    def test_cafe_board_independent_first_failure_and_reset(self):
        boards = [{"menu_id": "431"}, {"menu_id": "382"}]
        def check(board):
            if board["menu_id"] == "382":
                raise ValueError("board only")
        with patch.object(cafe_notifier, "BOARDS", boards), patch.object(cafe_notifier, "_board_failures", {}), patch.object(cafe_notifier, "last_check", -1e9), patch.object(cafe_notifier, "WEBHOOK_URL", "https://example.invalid"), patch.object(cafe_notifier, "_check_cafe_board", side_effect=check), patch.object(cafe_notifier, "warn_failure") as warn:
            with self.assertRaises(cafe_notifier.CafeBoardCheckError):
                cafe_notifier.check_cafe()
            self.assertEqual(warn.call_args.args[:2], ("네이버 카페 382", 1))
            self.assertEqual(cafe_notifier._board_failures["431"], 0)
            self.assertEqual(cafe_notifier._board_failures["382"], 1)

if __name__ == "__main__":
    unittest.main()
