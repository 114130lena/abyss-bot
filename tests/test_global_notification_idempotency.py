"""Regression tests for exact-event idempotency across all Discord workers."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import requests

import discord_event_dedup as dedup
import resilience
from x_post_classification import classify


class EventLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.p = (patch.object(dedup, "LEDGER", root / "events.json"),
                  patch.object(dedup, "LOCK", root / "events.lock"))
        for obj in self.p:
            obj.start()

    def tearDown(self):
        for obj in reversed(self.p):
            obj.stop()
        self.temp.cleanup()

    def test_exact_event_across_two_sources_only_sends_once(self):
        payload = {"flags": 32768, "components": [],
                   "_abyss_event_key": "youtube:UCsomechannel123:video123"}
        with patch.object(resilience, "_send_webhook_transport") as delivery:
            resilience.send_webhook("https://discord.com/api/webhooks/123/secret", payload)
            resilience.send_webhook("https://discord.com/api/webhooks/123/secret", dict(payload))
        delivery.assert_called_once()
        self.assertNotIn("_abyss_event_key", delivery.call_args.args[1])
        self.assertEqual(next(iter(json.loads(dedup.LEDGER.read_text()).values()))["status"],"sent")

    def test_public_title_retained_only_for_sent_official_events(self):
        key="x-original:hanayohiyori:123"
        payload={"_abyss_event_key":key,"_abyss_activity_title":"공식 게시물 https://example.test/hidden","components":[]}
        with patch.object(resilience,"_send_webhook_transport") as delivery:
            resilience.send_webhook("https://discord.com/api/webhooks/123/secret",payload)
            resilience.send_webhook("https://discord.com/api/webhooks/123/secret",payload)
        delivery.assert_called_once()
        self.assertNotIn("_abyss_activity_title",delivery.call_args.args[1])
        self.assertEqual(json.loads(dedup.LEDGER.read_text())[key]["public_title"],"공식 게시물")
        for other,status in [("x-original:unknown:123","sent"),("x-original:sakihanehuya:123","uncertain")]:
            self.assertTrue(dedup.claim(other))
            dedup.update(other,status,public_title="do not publish")
            self.assertNotIn("public_title",json.loads(dedup.LEDGER.read_text())[other])

    def test_cafe_receipt_is_durable_and_never_reopens_delivery(self):
        key="cafe:431:123"
        receipt={"id":"12345","channel_id":"678","webhook_id":"999"}
        response=Mock(status_code=200)
        response.json.return_value={**receipt,"content":"private","mention_roles":[]}
        with patch.object(resilience.requests,"post",return_value=response) as post, \
             patch.object(resilience,"_collect_x_image_attachments",return_value=[]), \
             patch.object(resilience,"_collect_x_video_attachments",return_value=[]):
            resilience.send_webhook("https://discord.com/api/webhooks/999/secret",{"_abyss_event_key":key,"components":[]})
            self.assertEqual(dedup.get_receipt(key),receipt)
            resilience.send_webhook("https://discord.com/api/webhooks/999/secret",{"_abyss_event_key":key,"components":[]})
            post.assert_called_once()
        self.assertNotIn("private",dedup.LEDGER.read_text())
        self.assertFalse(dedup.remember_receipt(key,dict(receipt,id="987")))
        self.assertEqual(dedup.get_status(key),"sent")

    def test_distinct_platform_and_creator_events_are_independent(self):
        keys = ["youtube:hiyori:vid1", "youtube:huya:vid1",
                "cafe:431:vid1", "x-original:hanayohiyori:vid1",
                "x-space:hanayo:vid1:scheduled", "x-space:hanayo:vid1:live"]
        self.assertTrue(all(dedup.claim(key) for key in keys))
        self.assertTrue(all(not dedup.claim(key) for key in keys))

    def test_ambiguous_error_never_retries_on_next_poll(self):
        payload={"_abyss_event_key":"cafe:431:123"}
        with patch.object(resilience,"_send_webhook_transport",side_effect=TimeoutError("response dropped")) as send:
            with self.assertRaises(TimeoutError):
                resilience.send_webhook("https://discord.com/api/webhooks/1/secret",payload)
            resilience.send_webhook("https://discord.com/api/webhooks/1/secret",payload)
        send.assert_called_once()
        state=json.loads(dedup.LEDGER.read_text())
        self.assertEqual(state["cafe:431:123"]["status"],"uncertain")

    def test_preconnect_failure_releases_only_safe_claim_for_next_poll(self):
        payload = {"_abyss_event_key": "youtube:hanayo:preconnect"}
        with patch.object(resilience, "_send_webhook_transport",
                          side_effect=requests.ConnectTimeout("never connected")) as transport:
            with self.assertRaises(requests.ConnectTimeout):
                resilience.send_webhook("https://discord.com/api/webhooks/1/secret", payload)
            self.assertFalse(dedup.LEDGER.is_file() and
                             "youtube:hanayo:preconnect" in json.loads(
                                 dedup.LEDGER.read_text()))
            with self.assertRaises(requests.ConnectTimeout):
                resilience.send_webhook("https://discord.com/api/webhooks/1/secret", payload)
        self.assertEqual(transport.call_count, 2)

    def test_uncertain_claim_cannot_be_released_as_preconnect(self):
        key = "cafe:431:uncertain"
        self.assertTrue(dedup.claim(key))
        dedup.update(key, "uncertain")
        self.assertFalse(dedup.release_preconnect(key))
        self.assertFalse(dedup.claim(key))

    def test_http_5xx_is_uncertain_and_never_double_posts(self):
        response = Mock(status_code=502)
        response.raise_for_status.side_effect = requests.HTTPError("Bad Gateway")
        payload = {"_abyss_event_key": "cafe:431:502", "components": []}
        with patch.object(resilience.requests, "post", return_value=response) as post, \
             patch.object(resilience, "_collect_x_image_attachments", return_value=[]), \
             patch.object(resilience, "_collect_x_video_attachments", return_value=[]), \
             patch("delivery_review.record") as review:
            with self.assertRaises(requests.HTTPError):
                resilience.send_webhook("https://discord.com/api/webhooks/1/secret", payload)
            self.assertIsNone(resilience.send_webhook(
                "https://discord.com/api/webhooks/1/secret", payload))
        post.assert_called_once()
        review.assert_called_once()
        state = json.loads(dedup.LEDGER.read_text(encoding="utf-8"))
        self.assertEqual(state["cafe:431:502"]["status"], "uncertain")

    def test_source_clock_metadata_never_reaches_discord(self):
        accepted = Mock(status_code=200)
        accepted.json.return_value = {"id": "123", "mention_roles": []}
        payload = {"components": [], "_abyss_source_platform": "youtube",
                   "_abyss_source_time": "2026-11-11T00:00:00Z"}
        with patch.object(resilience.requests, "post", return_value=accepted) as post, \
             patch.object(resilience, "_collect_x_image_attachments", return_value=[]), \
             patch.object(resilience, "_collect_x_video_attachments", return_value=[]), \
             patch("delivery_latency.record_source_lag") as metric:
            resilience._send_webhook_transport(
                "https://discord.com/api/webhooks/1/secret", payload)
        actual = post.call_args.kwargs["json"]
        self.assertNotIn("_abyss_source_platform", actual)
        self.assertNotIn("_abyss_source_time", actual)
        metric.assert_called_once_with("youtube", "2026-11-11T00:00:00Z")

    def test_http_429_is_still_retryable(self):
        limited = Mock(status_code=429)
        limited.json.return_value = {"retry_after": 0}
        accepted = Mock(status_code=200)
        accepted.json.return_value = {"id": "123", "mention_roles": []}
        with patch.object(resilience.requests, "post", side_effect=[limited, accepted]) as post, \
             patch.object(resilience, "_collect_x_image_attachments", return_value=[]), \
             patch.object(resilience, "_collect_x_video_attachments", return_value=[]), \
             patch.object(resilience.time, "sleep"):
            resilience._send_webhook_transport(
                "https://discord.com/api/webhooks/1/secret", {"components": []})
        self.assertEqual(post.call_count, 2)

    def test_corrupt_history_fails_closed(self):
        dedup.LEDGER.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            dedup.claim("youtube:hanayo:123")
        dedup.LEDGER.write_text("[]", encoding="utf-8")
        with self.assertRaises(ValueError):
            dedup.claim("youtube:hanayo:123")

    def test_atomic_parallel_claim(self):
        key="chzzk-live:hanayo:abcd123"
        outcomes=[]
        def run():
            outcomes.append(dedup.claim(key))
        workers=[threading.Thread(target=run) for _ in range(12)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        self.assertEqual(outcomes.count(True),1)
        self.assertEqual(outcomes.count(False),11)

    def test_reconcile_hidden_components_read_only_exact_receipt(self):
        from datetime import datetime,timezone,timedelta
        import delivery_review
        at=datetime(2026,12,23,1,23,44,tzinfo=timezone.utc)
        key="x-original:hanayohiyori:2135546475195347403"
        dedup.claim(key,at)
        dedup.update(key,"uncertain",at)
        moment=at+timedelta(seconds=8)
        mid=str((int(moment.timestamp()*1000)-1420070400000)<<22)
        hidden={"id":mid,"channel_id":"222","webhook_id":"111","components":[]}
        full={**hidden,"timestamp":moment.isoformat(),"components":[{"type":17,"components":[
            {"type":10,"content":"## 하나요 히요리 HANAYO HIYORI"},
            {"type":10,"content":"**𝕏 X**"},
            {"type":10,"content":"## [공식 게시물](https://x.com/HanayoHiyori/status/2135546475195347403)"}]}]}
        def response(data):
            r=Mock(status_code=200);r.json.return_value=data;return r
        get=Mock(side_effect=[response({"id":"111","channel_id":"222"}),response([hidden]),response(full),response(full)])
        with patch.dict("os.environ",{"DISCORD_WEBHOOK_URL":"https://discord.com/api/webhooks/111/token","DISCORD_BOT_TOKEN":"test"}), patch.object(dedup,"_reconcile_checked",{}):
            self.assertTrue(dedup.reconcile_one(get=get,now=at+timedelta(minutes=30),sleep=lambda _:None))
        self.assertEqual(get.call_count,4)
        self.assertEqual(dedup.get_status(key),"sent")
        self.assertEqual(json.loads(dedup.LEDGER.read_text())[key]["receipt"]["id"],mid)
        with patch.object(delivery_review,"ROOT",Path(self.temp.name)):
            self.assertEqual(delivery_review.count_pending(),0)

    def test_missing_history_never_resends_or_clears_claim(self):
        from datetime import datetime,timezone,timedelta
        at=datetime(2026,12,23,1,23,44,tzinfo=timezone.utc)
        key="x-original:hanayohiyori:2135546475195347403"
        dedup.claim(key,at)
        a=Mock(status_code=200);a.json.return_value={"id":"111","channel_id":"222"}
        b=Mock(status_code=200);b.json.return_value=[]
        with patch.dict("os.environ",{"DISCORD_WEBHOOK_URL":"https://discord.com/api/webhooks/111/token","DISCORD_BOT_TOKEN":"test"}), patch.object(dedup,"_reconcile_checked",{}):
            self.assertFalse(dedup.reconcile_one(get=Mock(side_effect=[a,b]),now=at+timedelta(minutes=30)))
        self.assertEqual(dedup.get_status(key),"pending")
        self.assertFalse(dedup.claim(key))


class XClassificationTests(unittest.TestCase):
    def test_own_original(self):
        self.assertEqual(classify({"url":"https://x.com/HanayoHiyori/status/100",
                                   "rss_title":"오늘의 공지"}, "HanayoHiyori"),"original")

    def test_explicit_wrapper_is_repost(self):
        self.assertEqual(classify({"url":"https://x.com/HanayoHiyori/status/101",
                          "rss_title":"RT @mttpape: 스텔라이브 일러스트"},
                          "HanayoHiyori"),"repost")

    def test_off_author_fx_original_url_is_repost(self):
        self.assertEqual(classify({"url":"https://x.com/mttpape/status/2111459758842789889",
                          "rss_title":"스텔라이브 일러스트"},
                          "HanayoHiyori"),"repost")

    def test_nitter_original_author_url_is_repost(self):
        self.assertEqual(classify({"url":"https://x.com/HanayoHiyori/status/101",
                        "source_link":"https://nitter.mie.foundation/mttpape/status/100"},
                         "HanayoHiyori"),"repost")

    def test_reply_excluded(self):
        self.assertEqual(classify({"url":"https://x.com/HanayoHiyori/status/101",
                          "rss_title":"R to @someone: 답글"},
                          "HanayoHiyori"),"reply")

    def test_short_random_text_does_not_create_fake_repost(self):
        self.assertEqual(classify({"url":"https://x.com/HanayoHiyori/status/102",
                          "text":"RT @artist text is quoted below, not a retweet",
                          "rss_title":"공지"},
                          "HanayoHiyori"),"original")

    def test_untrusted_redirect_cannot_make_repost(self):
        self.assertEqual(classify({"url":"https://x.com/HanayoHiyori/status/102",
                          "source_link":"https://evil.example/mttpape/status/100"},
                          "HanayoHiyori"),"original")


if __name__ == "__main__":
    unittest.main()
