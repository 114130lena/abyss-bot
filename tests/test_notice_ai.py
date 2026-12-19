"""AI assistance must fail closed; actual alerts and hub remain deterministic."""
import json
import queue
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import notice_ai
import notice_intelligence as notice

POST = "2026-12-18T18:19:00+09:00"
URL = "https://cafe.naver.com/f-e/cafes/29424353/articles/1169278?menuid=382"
TITLE = "12월 18일 방송 일정!"


class NoticeAIValidationTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {
            "NOTICE_AI_ENABLED": "1",
            "GROQ_API_KEY": "unit-test-placeholder",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()

    @staticmethod
    def row(evidence, date="2026-12-19", status="break",
            time="", topic="unspecified"):
        return {"date": date, "status": status, "time": time,
                "time_note": "", "topic": topic, "evidence": evidence}

    def test_exact_source_break_is_valid(self):
        body = "오늘 오후 6시 방송!\n19일 휴방입니다."
        event = notice_ai._verified_event(
            self.row("19일 휴방입니다."), TITLE, body, POST)
        self.assertEqual((event["date"], event["status"], event["confidence"]),
                         ("2026-12-19", "break", "ai_verified"))

    def test_ai_cannot_invent_dates_or_quoted_evidence(self):
        body = "오늘 오후 6시 방송!\n19일 휴방입니다."
        self.assertIsNone(notice_ai._verified_event(
            self.row("20일 휴방입니다.", date="2026-12-20"), TITLE, body, POST))
        self.assertIsNone(notice_ai._verified_event(
            self.row("19일 휴방입니다.", date="2026-12-20"), TITLE, body, POST))

    def test_bare_seven_oclock_never_becomes_19(self):
        title = "금요일 . . ! !"
        body = "토요일은 7시부터 방송해요"
        self.assertIsNone(notice_ai._verified_event(
            self.row(body, status="scheduled", time="19:00"), title, body, POST))
        event = notice_ai._verified_event(
            self.row(body, status="scheduled"), title, body, POST)
        self.assertEqual(event["time"], "")
        self.assertIn("오전/오후 미확인", event["time_note"])

    def test_explicit_evening_time_is_allowed(self):
        title = "금요일 . . ! !"
        body = "토요일 오후 7시부터 방송해요"
        event = notice_ai._verified_event(
            self.row(body, status="scheduled", time="19:00"), title, body, POST)
        self.assertEqual(event["time"], "19:00")

    def test_unverified_platform_and_negated_break_rejected(self):
        body = "19일 휴방이 아니에요. 토요일 방송합니다"
        self.assertIsNone(notice_ai._verified_event(
            self.row("19일 휴방이 아니에요."), TITLE, body, POST))
        self.assertIsNone(notice_ai._verified_event(
            self.row("토요일 방송합니다", status="space", topic="x_space"),
            TITLE, body, POST))

    def test_real_hiyori_evening_space_label_corrected_only_with_rule_evidence(self):
        title = "금요일 . . ! !"
        body = ("오늘은..!!\n"
                "11시 스페이스로 변경되었어요!\n"
                "방송에서 만나자구 했는데.. 미안해요🥲\n"
                "토요일은 7시부터 오래 바요 도리!!\n"
                "이따 스페에서 같이 이야기해요!!!")
        row = self.row("11시 스페이스로 변경되었어요!",
                       date="2026-12-18", status="scheduled",
                       topic="x_space", time="23:00")
        verified = notice_ai._verified_event(row, title, body, POST)
        self.assertIsNotNone(verified)
        self.assertEqual(verified["status"], "space")
        self.assertEqual(verified["time"], "23:00")
        self.assertEqual(verified["topic"], "x_space")
        wrong_time = dict(row, time="11:00")
        self.assertIsNone(notice_ai._verified_event(wrong_time, title, body, POST))
        missing_later_reference = body.replace("이따 스페에서 같이 이야기해요!!!", "")
        self.assertIsNone(notice_ai._verified_event(
            row, title, missing_later_reference, POST))

    def test_no_network_by_default(self):
        with patch.dict("os.environ", {"NOTICE_AI_ENABLED": "0"}), \
             patch.object(notice_ai.requests, "post") as post:
            self.assertFalse(notice_ai.maybe_enqueue(
                "sakihane", TITLE, "19일 휴방입니다.", POST, URL, []))
            post.assert_not_called()

    def test_no_private_or_other_domains(self):
        for value in (
            "https://example.com/f-e/cafes/a/articles/1",
            "http://cafe.naver.com/f-e/cafes/1/articles/2",
            "https://cafe.naver.com.evil.org/f-e/cafes/1/articles/2",
        ):
            self.assertFalse(notice_ai.maybe_enqueue(
                "sakihane", TITLE, "19일 휴방입니다.", POST, value, []))

    def test_ambiguous_missing_event_only(self):
        self.assertTrue(notice_ai._needs_assistance(
            TITLE, "19일 휴방입니다.", POST, [], {}))
        self.assertFalse(notice_ai._needs_assistance(
            TITLE, "19일 휴방입니다.", POST,
            [{"date": "2026-12-19", "status": "break"}], {}))
        self.assertFalse(notice_ai._needs_assistance(
            TITLE, "19일 휴방입니다.", POST, [],
            {"cross_conflicts": ["2026-12-19"]}))

    def test_ai_proposal_has_structured_schema_and_bounded_timeout(self):
        reply = MagicMock()
        reply.json.return_value = {"choices": [{"message": {"content": json.dumps({
            "events": [self.row("19일 휴방입니다.")],
        }, ensure_ascii=False)}}]}
        with patch.object(notice_ai.requests, "post", return_value=reply) as post:
            records = notice_ai._proposals(TITLE, "19일 휴방입니다.", POST)
        self.assertEqual(len(records), 1)
        self.assertEqual(post.call_args.kwargs["timeout"], (2, 5))
        self.assertTrue(post.call_args.kwargs["json"]["response_format"]["json_schema"]["strict"])
        self.assertEqual(post.call_args.kwargs["json"]["model"], notice_ai.MODEL)

    def test_verified_ai_addition_updates_existing_hub_and_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice_schedule_state.json"
            body = "19일 휴방입니다."
            response = [self.row(body)]
            with patch.object(notice, "SCHEDULE_FILE", path), \
                 patch.object(notice_ai, "_proposals", return_value=response), \
                 patch.object(notice, "reconcile_cafe_message") as card, \
                 patch("community_dashboard.sync_once", return_value={"status": "updated"}) as sync:
                notice_ai._apply("sakihane", TITLE, body, POST, URL, [], {})
                state = notice._read(path)
                card.assert_called_once()
                self.assertEqual(card.call_args.args[4][0]["status"], "break")
            self.assertEqual(state["sakihane:2026-12-19:unspecified"]["status"], "break")
            self.assertEqual(state["sakihane:2026-12-19:unspecified"]["confidence"], "ai_verified")
            sync.assert_called_once_with(force=True)

    def test_ai_cannot_overwrite_another_source_or_known_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice_schedule_state.json"
            entry = {"sakihane:2026-12-19:unspecified": {
                "status": "scheduled", "time": "19:00",
                "source": "https://cafe.naver.com/f-e/cafes/29424353/articles/newer"}}
            notice._save(path, entry)
            body = "19일 휴방입니다."
            with patch.object(notice, "SCHEDULE_FILE", path), \
                 patch.object(notice_ai, "_proposals", return_value=[self.row(body)]), \
                 patch("community_dashboard.sync_once") as sync:
                notice_ai._apply("sakihane", TITLE, body, POST, URL, [], {})
                self.assertEqual(notice._read(path), entry)
                sync.assert_not_called()

    def test_verified_learning_retrieves_similar_example_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice_schedule_state.json"
            body = "19일 휴방입니다."
            with patch.object(notice, "SCHEDULE_FILE", path), \
                 patch.object(notice_ai, "_proposals", return_value=[self.row(body)]), \
                 patch("community_dashboard.sync_once", return_value={"status": "updated"}):
                notice_ai._apply("sakihane", TITLE, body, POST, URL, [], {})
                examples = notice_ai._learning_examples("방송 일정", "20일 휴방입니다")
                self.assertEqual(len(examples), 1)
                self.assertEqual(examples[0]["status"], "break")
                self.assertEqual(examples[0]["day_offset"], 1)
                self.assertEqual(notice_ai._learning_examples("점심", "맛있는 파스타 먹었어요"), [])
                # Repeated processing must not produce duplicate learning rows.
                notice_ai._apply("sakihane", TITLE, body, POST, URL, [], {})
                self.assertEqual(len(notice._read(path.with_name("notice_ai_learning.json"))["examples"]), 1)

    def test_learning_rejects_unverified_model_proposal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice_schedule_state.json"
            body = "19일 휴방입니다."
            with patch.object(notice, "SCHEDULE_FILE", path), \
                 patch.object(notice_ai, "_proposals", return_value=[self.row("20일 휴방입니다.")]), \
                 patch("community_dashboard.sync_once") as sync:
                notice_ai._apply("sakihane", TITLE, body, POST, URL, [], {})
                self.assertFalse(path.with_name("notice_ai_learning.json").exists())
                sync.assert_not_called()

    def test_learned_examples_do_not_replace_current_evidence(self):
        body = "19일 휴방입니다."
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(notice, "SCHEDULE_FILE", Path(tmp) / "notice_schedule_state.json"):
                event = notice_ai._verified_event(self.row(body), TITLE, body, POST)
                notice_ai._remember_verified(TITLE, body, POST, event)
                self.assertTrue(notice_ai._learning_examples(TITLE, body))
                self.assertIsNone(notice_ai._verified_event(self.row(body), TITLE, "20일 휴방입니다.", POST))
                reply = MagicMock()
                reply.json.return_value = {"choices": [{"message": {"content": '{"events":[]}'}}]}
                with patch.object(notice_ai.requests, "post", return_value=reply) as post:
                    notice_ai._proposals(TITLE, "20일 휴방입니다.", POST)
                    context = json.loads(post.call_args.kwargs["json"]["messages"][1]["content"])
                    self.assertEqual(context["body"], "20일 휴방입니다.")
                    self.assertEqual(context["verified_examples"][0]["evidence"], body)

    def test_learning_retains_old_and_more_than_eighty_unique_examples(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice_schedule_state.json"
            learning = path.with_name("notice_ai_learning.json")
            with patch.object(notice, "SCHEDULE_FILE", path):
                for i in range(85):
                    body = "오래전 방송 공지: %d회차 휴방입니다." % i
                    event = {"date":"2025-01-02","status":"break","time":"","topic":"unspecified",
                             "kind":"🌙 휴방 안내","confidence":"explicit","evidence":body}
                    notice_ai._remember_verified("방송 일정", body, "2025-01-01T12:00:00+09:00", event)
                self.assertEqual(len(notice._read(learning)["examples"]),85)
                self.assertEqual(len(notice_ai._learning_examples("방송 일정","오래전 방송 공지 휴방입니다")),3)
                # Same language and outcome on another publication date is not a new lesson.
                event["date"]="2025-02-02"
                notice_ai._remember_verified("방송 일정",body,"2025-02-01T12:00:00+09:00",event)
                self.assertEqual(len(notice._read(learning)["examples"]),85)

    def test_learning_prunes_rejected_and_malformed_rows_without_relearning(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice_schedule_state.json"
            learning=path.with_name("notice_ai_learning.json")
            with patch.object(notice, "SCHEDULE_FILE", path):
                body="19일 휴방입니다."
                event=notice_ai._verified_event(self.row(body),TITLE,body,POST)
                notice_ai._remember_verified(TITLE,body,POST,event)
                data=notice._read(learning)
                data["examples"][0]["review"]="incorrect"
                data["examples"].append({"published":POST,"time":"99:99"})
                notice._save(learning,data)
                self.assertEqual(notice_ai._learning_examples(TITLE,body),[])
                self.assertEqual(notice._read(learning)["examples"],[])
                self.assertEqual(len(notice._read(learning)["rejected"]),1)
                notice_ai._remember_verified(TITLE,body,POST,event)
                self.assertEqual(notice._read(learning)["examples"],[])

    def test_learning_replaces_verified_same_article_not_independent_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"notice_schedule_state.json"
            learning=path.with_name("notice_ai_learning.json")
            with patch.object(notice,"SCHEDULE_FILE",path):
                def remember(clock,source):
                    body="오늘 오후 "+str(int(clock[:2])-12)+"시 방송합니다."
                    event={"date":"2026-12-18","status":"scheduled","time":clock,
                           "topic":"unspecified","kind":"📺 방송 예고","confidence":"explicit","evidence":body}
                    notice_ai._remember_verified(TITLE,body,POST,event,source=source,group="sakihane")
                remember("19:00",URL)
                remember("20:00",URL.replace("1169278","1169279"))
                self.assertEqual(len(notice._read(learning)["examples"]),2)
                remember("21:00",URL)
                self.assertEqual({row["time"] for row in notice._read(learning)["examples"]},{"20:00","21:00"})

    def test_bounded_queue_deduplicates_and_never_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(notice, "SCHEDULE_FILE", Path(tmp) / "notice_schedule_state.json"), \
                 patch.object(notice_ai, "USAGE_FILE", Path(tmp) / "usage.json"), \
                 patch.object(notice_ai, "_QUEUE", queue.Queue(maxsize=8)), \
                 patch.object(notice_ai.threading, "Thread") as thread, \
                 patch.object(notice_ai, "_WORKER", None):
                notice.record_schedule("sakihane", TITLE, "19일 휴방입니다.", POST, URL, events=[])
                self.assertTrue(notice_ai.maybe_enqueue(
                    "sakihane", TITLE, "19일 휴방입니다.", POST, URL, []))
                self.assertFalse(notice_ai.maybe_enqueue(
                    "sakihane", TITLE, "19일 휴방입니다.", POST, URL, []))
                self.assertEqual(notice_ai._QUEUE.qsize(), 1)
                thread.assert_called_once()


    def test_ai_addition_survives_same_revision_and_old_result_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice_schedule_state.json"
            body = "오늘 오후 7시 방송합니다.\n19일 휴방입니다."
            changed = body.replace("오후 7시", "오후 8시")
            rule = notice.analyze_schedule(TITLE, body.splitlines()[0], POST, "sakihane")
            with patch.object(notice, "SCHEDULE_FILE", path), \
                 patch.object(notice_ai, "_proposals", return_value=[self.row("19일 휴방입니다.")]), \
                 patch.object(notice, "reconcile_cafe_message"), \
                 patch("community_dashboard.sync_once", return_value={"status":"updated"}):
                notice.record_schedule("sakihane", TITLE, body, POST, URL, events=rule)
                rev = notice._notice_revision("sakihane", TITLE, body, POST, URL)
                notice_ai._apply("sakihane",TITLE,body,POST,URL,rule,{},rev)
                notice.record_schedule("sakihane",TITLE,body,POST,URL,events=rule)
                self.assertEqual(notice._read(path)["sakihane:2026-12-19:unspecified"]["status"],"break")
                new = notice.analyze_schedule(TITLE,changed.splitlines()[0],POST,"sakihane")
                notice.record_schedule("sakihane",TITLE,changed,POST,URL,events=new)
                notice_ai._apply("sakihane",TITLE,body,POST,URL,rule,{},rev)
                self.assertEqual(notice._read(path)["sakihane:2026-12-18:unspecified"]["time"],"20:00")

    def test_old_model_response_rejected_after_network_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"notice_schedule_state.json"
            body="오늘 오후 7시 방송합니다.\n19일 휴방입니다."
            changed="오늘 오후 8시 방송합니다."
            old=notice.analyze_schedule(TITLE,body.splitlines()[0],POST,"sakihane")
            new=notice.analyze_schedule(TITLE,changed,POST,"sakihane")
            def propose(*args):
                notice.record_schedule("sakihane",TITLE,changed,POST,URL,events=new)
                return [self.row("19일 휴방입니다.")]
            with patch.object(notice,"SCHEDULE_FILE",path), \
                 patch.object(notice_ai,"_proposals",side_effect=propose), \
                 patch("community_dashboard.sync_once") as sync:
                notice.record_schedule("sakihane",TITLE,body,POST,URL,events=old)
                rev=notice._notice_revision("sakihane",TITLE,body,POST,URL)
                notice_ai._apply("sakihane",TITLE,body,POST,URL,old,{},rev)
                self.assertEqual(notice._read(path)["sakihane:2026-12-18:unspecified"]["time"],"20:00")
                self.assertNotIn("sakihane:2026-12-19:unspecified",notice._read(path))
                sync.assert_not_called()

    def test_negative_broadcast_and_space(self):
        for body, topic in (("오늘 오후 8시 방송 안 합니다","unspecified"),
                            ("오늘 오후 8시 방송은 없습니다","unspecified"),
                            ("오늘 오후 8시 스페이스는 안 합니다","x_space"),
                            ("오늘 오후 8시 스페이스 취소","x_space")):
            with self.subTest(body=body):
                status = "space" if topic == "x_space" else "scheduled"
                row = self.row(body,date="2026-12-18",status=status,time="20:00",topic=topic)
                self.assertIsNone(notice_ai._verified_event(row,TITLE,body,POST))
                events = notice.analyze_schedule(TITLE,body,POST,"sakihane")
                self.assertFalse(any(e["status"] in ("scheduled","space") for e in events))
                self.assertTrue(any(e["status"]=="cancelled" and e["topic"]==topic for e in events))


if __name__ == "__main__":
    unittest.main()


