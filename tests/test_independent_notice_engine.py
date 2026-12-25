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
