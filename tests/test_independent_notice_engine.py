"""Local mode and private offline replay must never change live data."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import notice_ai
import notice_intelligence as notice

POST = "2026-12-18T18:19:00+09:00"
TITLE = "방송 일정"
BODY = "오늘 오후 6시 방송합니다!\n19일 휴방입니다."
URL = "https://cafe.naver.com/f-e/cafes/1/articles/2?menuid=382"


class IndependentNoticeTests(unittest.TestCase):
    def test_retrospective_art_notice_and_mixed_future(self):
        published = "2026-12-28T05:33:00+09:00"
        title = "메이드 도리 그림 ! !"
        body = "27일 방송에서 그린 메이드 도리 입니다 🦉💗"
        diagnostics = {}
        self.assertEqual(notice.analyze_schedule(title, body, published, diagnostics=diagnostics), [])
        self.assertTrue(diagnostics["retrospective_only"])
        mixed = notice.analyze_schedule(title, body + "\n오늘 오후 7시 방송합니다!", published)
        self.assertEqual([(e["date"], e["time"]) for e in mixed], [("2026-12-28", "19:00")])
        future = notice.analyze_schedule(title, "27일 방송에서 그림 그릴게요", published)
        self.assertEqual(future[0]["date"], "2027-01-27")
        with patch("notice_ai._enabled", return_value=True):
            self.assertFalse(notice_ai._needs_assistance(title, body, published, [], diagnostics))
            with patch("notice_ai._proposals") as proposals:
                notice_ai._apply("hanayo", title, body, published, URL, [], diagnostics)
                proposals.assert_not_called()

    def test_retrospective_source_cleanup_and_card_correction(self):
        from discord_v2 import alert
        published = "2026-12-28T05:33:00+09:00"
        title = "메이드 도리 그림 ! !"
        body = "27일 방송에서 그린 메이드 도리 입니다 🦉💗"
        bad = {"date":"2027-01-27","kind":"📺 방송 예고","status":"scheduled",
               "topic":"unspecified","time":"","time_note":"시간 미정","confidence":"ai_verified"}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(notice, "SCHEDULE_FILE", Path(directory) / "notice_schedule_state.json"):
            path = notice.SCHEDULE_FILE
            unrelated = {"source": URL + "&other=1", "status":"scheduled"}
            notice._save(path, {"hanayo:2027-01-27:unspecified":{"source":URL,"status":"scheduled"},
                                "hanayo:2026-12-28:unspecified":unrelated,
                                "sakihane:2027-01-27:unspecified":{"source":URL,"status":"scheduled"}})
            digest = notice._notice_revision("hanayo", title, body, published, URL)
            notice._remember_revision("hanayo", URL, digest, [bad])
            diagnostics = {}
            events = notice.analyze_schedule(title, body, published, diagnostics=diagnostics)
            notice.record_schedule("hanayo", title, body, published, URL, events, diagnostics)
            self.assertEqual(notice._read(path), {"hanayo:2026-12-28:unspecified":unrelated,
                "sakihane:2027-01-27:unspecified":{"source":URL,"status":"scheduled"}})
            self.assertEqual(notice.accepted_notice_events("hanayo", title, body, published, URL, []), [])
            notice.record_schedule("hanayo", title, body, published, URL, [bad], {}, ai_revision=digest)
            self.assertNotIn("hanayo:2027-01-27:unspecified", notice._read(path))
            board = {"group":"hanayo","menu_id":"382"}
            article = {"id":"2","url":URL,"date":published}
            with patch("discord_event_dedup.get_status", return_value="sent"), \
                 patch("discord_event_dedup.get_receipt", return_value={"id":"123","channel_id":"456","webhook_id":"789"}), \
                 patch("discord_message_sync.cafe_existing_message", return_value="updated") as edit:
                notice.reconcile_cafe_message(board, article, title, body, [], diagnostics, {})
                edit.assert_called_once()
                components = str(edit.call_args.args[3]["components"])
                self.assertNotIn("방송 예고", components)
                self.assertNotIn("01/27", components)
                self.assertIn(body, components)
                notice.reconcile_cafe_message(board, article, title, body, [], diagnostics, {})
                edit.assert_called_once()

    def test_local_mode_overrides_groq_secret_and_enable_flag(self):
        with patch.dict(os.environ, {"ABYSS_NOTICE_MODE": "local",
                                     "NOTICE_AI_ENABLED": "1", "GROQ_API_KEY": "dummy"}):
            self.assertEqual(notice_ai.notice_mode(), "local")
            with patch("notice_ai.requests.post") as request:
                self.assertEqual(notice_ai._proposals(TITLE, BODY, POST), [])
                request.assert_not_called()
            with patch("notice_ai._proposals") as proposals:
                self.assertFalse(notice_ai.maybe_enqueue("sakihane", TITLE, BODY, POST, URL, []))
                notice_ai._apply("sakihane", TITLE, BODY, POST, URL, [], {})
                proposals.assert_not_called()

    def test_legacy_hybrid_and_invalid_config(self):
        with patch.dict(os.environ, {"ABYSS_NOTICE_MODE": "hybrid",
                                     "NOTICE_AI_ENABLED": "1", "GROQ_API_KEY": "dummy"}):
            self.assertEqual(notice_ai.notice_mode(), "hybrid")
        with patch.dict(os.environ, {"ABYSS_NOTICE_MODE": "typo",
                                     "NOTICE_AI_ENABLED": "1", "GROQ_API_KEY": "dummy"}):
            self.assertEqual(notice_ai.notice_mode(), "local")

    def test_replay_counts_matches_differences_and_verified_separately(self):
        events = notice.analyze_schedule(TITLE, BODY, POST, group="sakihane")
        self.assertTrue(events)
        row = {"group": "sakihane", "title": TITLE, "body": BODY, "published": POST,
               "truncated": False, "final": [notice._compact_event(e) for e in events],
               "source": URL, "review": "verified", "comparison": "agreement"}
        altered = dict(row, review="unreviewed", final=[])
        truncated = dict(row, truncated=True)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corpus = root / "notice_analysis_evidence.json"
            corpus.write_text(json.dumps({"version": 1, "notices": [row, altered, truncated]}))
            before = corpus.read_bytes()
            with patch("notice_ai._proposals", side_effect=AssertionError("network AI")), \
                 patch("requests.sessions.Session.request", side_effect=AssertionError("network")), \
                 patch("notice_intelligence.record_schedule", side_effect=AssertionError("write")):
                result = notice.local_replay_quality(root)
            self.assertEqual(result["status"], "observed")
            self.assertEqual((result["sampled"], result["matched"], result["different"], result["skipped"]), (2, 1, 1, 1))
            self.assertEqual((result["verified_sampled"], result["verified_matched"]), (1, 1))
            self.assertEqual(corpus.read_bytes(), before)
            self.assertEqual(list(root.iterdir()), [corpus])
            self.assertNotIn(URL, str(result))
            self.assertNotIn(BODY, str(result))

    def test_replay_conflict_is_not_match_or_automatic_correction(self):
        row = {"group": "sakihane", "title": TITLE, "body": "오늘 오후 7시 방송합니다. 오늘 오후 8시 방송합니다.",
               "published": POST, "truncated": False, "final": [], "comparison": "conflict"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "notice_analysis_evidence.json").write_text(json.dumps({"version": 1, "notices": [row]}))
            result = notice.local_replay_quality(root)
            self.assertEqual(result["review_required"], 1)
            self.assertEqual(result["matched"], 0)
            self.assertEqual(notice.local_replay_quality(root, time_budget=0)["sampled"], 0)

    def test_status_uses_same_read_only_policy_and_defers_under_pressure(self):
        from recovery_manager import local_notice_status
        with patch.dict(os.environ, {"ABYSS_NOTICE_MODE": "local"}), \
             patch("notice_intelligence.local_replay_quality", return_value={"status": "observed"}) as replay:
            for resource in ({"state": "limited"}, {"state": "unverified"}, {}):
                self.assertEqual(local_notice_status(Path("."), resource)["replay"]["status"], "deferred")
            replay.assert_not_called()
            self.assertEqual(local_notice_status(Path("."), {"state": "normal"}),
                             {"configured_mode": "local", "replay": {"status": "observed"}})
            replay.assert_called_once()
            replay.side_effect = OSError
            self.assertEqual(local_notice_status(Path("."), {"state": "normal"})["replay"]["status"], "unverified")

    def test_missing_corpus_is_unverified(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(notice.local_replay_quality(Path(directory))["status"], "unverified")


if __name__ == "__main__":
    unittest.main()
