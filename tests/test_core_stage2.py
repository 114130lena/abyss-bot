"""Independent core safety checks: no content disclosure or new delivery paths."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.operational_audit import notice_difference_diagnostics
import notice_intelligence as notice
from twitter_notifier import merge_source_post, fast_original_allowed

POST = "2026-12-18T18:19:00+09:00"
URL = "https://cafe.naver.com/f-e/cafes/1/articles/2?menuid=382"
TITLE = "12월 18일 방송 일정"
BODY = "오늘 오후 6시 방송합니다.\n19일 휴방입니다."


class Stage2Tests(unittest.TestCase):
    def test_difference_is_classified_without_exporting_notice(self):
        from notice_ai import _verified_event
        proposal = {"date":"2026-12-19","status":"break","time":"",
                    "time_note":"","topic":"unspecified","evidence":"19일 휴방입니다."}
        verified = _verified_event(proposal,TITLE,BODY,POST)
        self.assertIsNotNone(verified)
        row = {"group":"sakihane","title":TITLE,"body":BODY,"published":POST,
               "source":URL,"truncated":False,"final":[notice._compact_event(verified)]}
        revision = notice._notice_revision("sakihane",TITLE,BODY,POST,URL)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corpus = root/"notice_analysis_evidence.json"
            corpus.write_text(json.dumps({"version":1,"notices":[row]}))
            (root/"notice_ai_revisions.json").write_text(json.dumps({
                "sakihane|"+URL:{"digest":revision,"events":[verified]}}))
            before=corpus.read_bytes()
            with patch("notice_intelligence.analyze_schedule",return_value=[]), \
                 patch("requests.sessions.Session.request",side_effect=AssertionError("network")):
                result = notice_difference_diagnostics(root)
            self.assertEqual(result["categories"], {"verified_ai_addition_not_extracted":1})
            self.assertEqual(result["exact_revision_preserved"],1)
            self.assertEqual(result["recorded_ai_evidence_valid"],1)
            self.assertNotIn(URL,str(result))
            self.assertNotIn(BODY,str(result))
            self.assertNotIn("19일 휴방입니다.",str(result))
            self.assertEqual(corpus.read_bytes(),before)

    def test_deterministic_midnight_correction_separate_from_raw_match(self):
        published = "2026-12-18T00:11:34+09:00"
        source = "https://x.com/SakihaneHuya/status/2133580873421426720"
        text = "잠이 안 와서 뭐라도 해야겠습니다.\n내일은 방송도 하는 날이에요!"
        prior = {"group":"sakihane","source":URL,"published":"2026-12-14T10:43:17+09:00",
                 "body":"이번주는 오늘이랑 18일 방송 밖에 없네요"}
        actual = notice.analyze_schedule("",text,published,group="sakihane")
        self.assertEqual(actual[0]["date"],"2026-12-19")
        corrected = notice._midnight_schedule_context("sakihane","",text,published,source,actual,{},
                                                     corpus={"notices":[prior]})
        self.assertEqual(corrected[0]["date"],"2026-12-18")
        row = {"group":"sakihane","title":"","body":text,"published":published,
               "source":source,"truncated":False,"final":[notice._compact_event(corrected[0])]}
        corpus = {"version":1,"notices":[prior,row]}
        self.assertTrue(notice.replay_context_explanation(row,actual,corpus))
        # A conflicting or missing weekly plan may not be waved away.
        self.assertFalse(notice.replay_context_explanation(row,actual,{"notices":[row]}))
        row_bad = dict(row, final=[dict(row["final"][0], evidence="자정 이후 수면 문맥 · 기존 카페 주간 일정 incorrect")])
        self.assertFalse(notice.replay_context_explanation(row_bad,actual,corpus))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"notice_analysis_evidence.json"
            path.write_text(json.dumps(corpus))
            summary = notice_difference_diagnostics(directory)
            self.assertEqual(summary["contextual"],1)
            self.assertEqual(summary["different"],0)
            self.assertEqual(summary["matched"],0)
            replay = notice.local_replay_quality(directory)
            self.assertEqual(replay["contextual"],1)
            self.assertEqual(replay["different"],0)
            self.assertEqual(replay["matched"],0)

    def test_unverified_corpus_and_zero_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(notice_difference_diagnostics(directory)["status"],"unverified")
            (Path(directory)/"notice_analysis_evidence.json").write_text('{"version":1,"notices":[{}]}')
            self.assertEqual(notice_difference_diagnostics(directory,budget=0)["sampled"],0)

    def test_mirror_priority_unchanged(self):
        posts={}
        original={"id":"1","repost":False,"images":["a"]}
        rich={"id":"1","repost":False,"images":["a","b"]}
        repost={"id":"1","repost":True,"images":[]}
        for p in (original,rich,original,repost,rich):
            merge_source_post(posts,p)
        self.assertIs(posts["1"],repost)

    def test_fast_delivery_provenance_preserved(self):
        username="SakihaneHuya"
        fx="https://fxtwitter.com/"+username+"/feed.xml"
        self.assertTrue(fast_original_allowed({"source":fx},"original",False,username,fx))
        self.assertTrue(fast_original_allowed({"source_link":"https://x.com/SakihaneHuya/status/1"},
                        "original",False,username,fx))
        self.assertFalse(fast_original_allowed({"source_link":"https://x.com/other/status/1"},
                         "original",False,username,fx))
        self.assertTrue(fast_original_allowed({},"repost",True,username,fx))


if __name__ == "__main__":
    unittest.main()
