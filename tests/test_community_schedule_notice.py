"""Regression tests for advertised Cafe broadcast times in the community panel."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import community_dashboard as dashboard
import notice_intelligence as notice

KST = ZoneInfo("Asia/Seoul")
POST = "2026-11-16T16:30:00+09:00"
URL = "https://cafe.naver.com/f-e/cafes/29424353/articles/123?menuid=431"


class CafeScheduleTimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "notice_schedule_state.json"
        self.patches = [
            patch.object(notice, "SCHEDULE_FILE", self.state),
            patch.object(dashboard, "SCHEDULE", self.state),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def test_negated_break_same_day_nine_pm_from_afternoon_notice(self):
        result = notice.record_schedule(
            "hanayo", "수요일은 ! !",
            "휴방이 아닌\n9시 방송 입니다 !\n이따가 생방에서 바요 ~",
            POST, URL)
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "scheduled")
        self.assertEqual(result["time"], "21:00")
        card = str(dashboard.render(datetime(2026, 11, 16, 17, tzinfo=KST)))
        self.assertIn("**21:00**", card)

    def test_same_day_saturday_evening_cafe_notice(self):
        result = notice.record_schedule(
            "hanayo", "토요일 ! !",
            "하요링 ! !\n저녁 먹으면서 일을 끝내구있습니닷\n토요일 방송은\n9:00 이에요 ! ! !\n곧 방송에서 만나요",
            "2026-11-21T19:38:00+09:00",
            "https://cafe.naver.com/f-e/cafes/29424353/articles/1143080?menuid=431")
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "scheduled")
        self.assertEqual(result["time"], "21:00")
        card = str(dashboard.render(datetime(2026, 11, 21, 20, tzinfo=KST)))
        self.assertIn("**21:00**", card)

    def test_tomorrow_with_explicit_evening_clock(self):
        result = notice.record_schedule(
            "sakihane", "내일 방송 공지", "내일 오후 8시 30분 방송 예정",
            POST, URL)
        self.assertEqual(result["time"], "20:30")
        self.assertIn("sakihane:2026-11-17", str(notice._read(self.state)))

    def test_month_day_and_24_hour_time(self):
        result = notice.record_schedule(
            "hanayo", "방송 일정", "11월 17일 21:00 방송 시작", POST, URL)
        self.assertEqual(result["time"], "21:00")

    def test_bare_clock_is_ambiguous_when_posted_before_noon(self):
        result = notice.record_schedule(
            "hanayo", "내일 방송 공지", "내일 9시 방송", POST, URL)
        self.assertEqual(result["time"], "")
        self.assertIn("오전/오후 미확인", result["time_note"])
        card = str(dashboard.render(datetime(2026, 11, 16, 17, tzinfo=KST)))
        self.assertIn("**9시**", card)
        self.assertIn("오전·오후 미확정", card)

    def test_multiple_conflicting_times_dont_guess(self):
        result = notice.record_schedule(
            "hanayo", "오늘 방송 공지", "오늘 오후 8시 혹은 9시 방송",
            POST, URL)
        self.assertIsNone(result)
        # A conflicting 20:00 / 9시 announcement must not be guessed.

    def test_changed_old_time_ignored(self):
        result = notice.record_schedule(
            "hanayo", "일정 변경 안내",
            "내일 방송\n변경 전 20:00\n변경 후 21:00",
            POST, URL)
        self.assertEqual(result["time"], "21:00")

    def test_corrected_clock_roles_real_dec19_notice(self):
        from discord_v2 import alert
        published = "2026-12-19T12:58:00+09:00"
        title = "토요일 ! !"
        body = ("토요일은! 다시 방송에서 만나는 날!!👻\n"
                "낮 회의루 7시 예정이 정정되어서 미리 공지드려요!!\n"
                "이따 오후 8시 방송에서 만나요 도리!!\n"
                "오늘은.. 새벽까지\n오래 같이 함께해요...🦉🌕")
        prior = notice.record_schedule("hanayo", "토요일 방송 일정",
            "토요일 7시 방송 예정", "2026-12-19T09:00:00+09:00", URL)
        self.assertEqual(prior["time"], "")
        diagnostics = {}
        events = notice.analyze_schedule(title, body, published, group="hanayo", diagnostics=diagnostics)
        self.assertEqual([(e["date"], e["kind"], e["time"]) for e in events],
                         [("2026-12-19", "🔄 일정 변경 안내", "20:00")])
        self.assertEqual(diagnostics["clock_correction"]["superseded_clock"], "7시")
        self.assertIn(events[0]["evidence"], body)
        self.assertFalse(diagnostics["conflicting_days"])
        self.assertFalse(diagnostics["cross_conflicts"])
        new_url = URL.replace("/123?", "/1170213?")
        notice.record_schedule("hanayo", title, body, published, new_url,
                               events=events, diagnostics=diagnostics)
        self.assertEqual(len(notice._read(self.state)), 1)
        self.assertEqual(next(iter(notice._read(self.state).values()))["time"], "20:00")
        card = str(alert("cafe", "하나요 히요리", title=title, body=body,
                         date=published, url=new_url, schedule_events=events))
        self.assertIn("일정 변경 안내", card)
        self.assertIn("12/19 · 20:00 · 방송 예정", card)
        hub = str(dashboard.render(datetime(2026, 12, 19, 13, tzinfo=KST)))
        self.assertIn("**20:00**", hub)
        self.assertNotIn("오전·오후 미확정", hub)

    def test_clock_correction_variations_and_guardrails(self):
        from notice_context import scoped_clock_correction
        from discord_v2 import _parse_korean_datetime
        published = "2026-12-19T12:58:00+09:00"
        posted = _parse_korean_datetime(published)
        for body in (
            "오늘 7시 방송 예정이 변경되었습니다. 이따 오후 8시 방송 시작합니다",
            "오늘 방송은 오후 7시 예정이 조정됐어요! 오후 8시 방송합니다",
            "오늘 방송 7시 일정이 연기되었어요. 이따 오후 8시 생방에서 만나요",
        ):
            with self.subTest(body=body):
                events = notice.analyze_schedule("오늘 방송 공지", body, published)
                self.assertEqual([(e["kind"], e["time"]) for e in events],
                                 [("🔄 일정 변경 안내", "20:00")])
        for body in (
            "오늘 오후 7시 방송합니다! 오늘 오후 8시 방송합니다!",
            "오늘 7시 예정이 변경되지 않았어요. 이따 오후 8시 방송합니다",
            "오늘 7시 예정이 변경됐어요. 아마 오후 8시 방송합니다",
            "오늘 회의 7시 예정이 변경됐어요. 오후 8시 방송합니다",
            "오늘 7시 예정이 변경됐어요. 내일 오후 8시 방송합니다",
            "오늘 7시 예정이 변경됐어요. 오후 8시 방송합니다 또는 9시 방송합니다",
            "오늘 7시 예정이 변경됐어요. 오후 8시 방송 종료",
        ):
            with self.subTest(body=body):
                self.assertIsNone(scoped_clock_correction("오늘 방송 공지", body, posted, notice._event_key))

    def test_newer_notice_updates_time_without_change_keyword(self):
        notice.record_schedule("hanayo", "오늘 방송", "오늘 오후 8시 방송", POST, URL)
        result = notice.record_schedule(
            "hanayo", "오늘 방송", "오늘 오후 9시 방송",
            "2026-11-16T17:30:00+09:00", URL + "&new=1")
        self.assertEqual(result["time"], "21:00")
        notice.record_schedule("hanayo", "오늘 방송", "오늘 오후 8시 방송", POST, URL)
        self.assertEqual(next(iter(notice._read(self.state).values()))["time"], "21:00")

    def test_real_huya_nov24_notice_separates_tomorrow_break(self):
        result = notice.record_schedule(
            "sakihane", "11월 24일 방송 일정!",
            "오늘 방송 6시 부터 시작합니다!\n어제 하려고했던 좀비게임 제드 존 해보려고해용\n솔플임!\n25일은 휴방입니다~\n우에엥 졸린다~ 다들 이따보아요!\n게임 재밌겠다!",
            1795504478853, URL)
        self.assertEqual(result["status"], "scheduled")
        self.assertEqual(result["time"], "18:00")
        state = notice._read(self.state)
        self.assertEqual(state["sakihane:2026-11-25:unspecified"]["status"], "break")

    def test_real_hiyori_space_repairs_wrong_next_day(self):
        notice._save(self.state, {"hanayo:2026-11-24:unspecified": {
            "status": "scheduled", "time": "23:00", "source": URL}})
        result = notice.record_schedule(
            "hanayo", "월요일은 . . !",
            "내일 낮일정을 위해 방송을 쉬어갑니다아..!!\n오늘은 대신 밤 11시 스페로 만나요!!!",
            1795438230447, URL)
        self.assertEqual(result["status"], "break")
        self.assertNotIn("hanayo:2026-11-24:unspecified", notice._read(self.state))
        self.assertIn("hanayo:2026-11-23:unspecified", notice._read(self.state))
        space = notice._read(self.state)["hanayo:2026-11-23:x_space"]
        self.assertEqual(space["status"], "space")
        self.assertEqual(space["platform"], "x")
        self.assertEqual(space["time"], "23:00")
        card = str(dashboard.render(datetime(2026, 11, 23, 22, tzinfo=KST)))
        self.assertIn("X 스페이스", card)
        self.assertNotIn("X 스페이스", str(dashboard.render(datetime(2026, 11, 24, 10, tzinfo=KST))))

    def test_hiyori_dec18_broadcast_replaced_by_space_and_saturday_return(self):
        published = "2026-12-18T18:19:00+09:00"
        body = ("오늘은..!!\n"
                "11시 스페이스로 변경되었어요!\n"
                "방송에서 만나자구 했는데.. 미안해요🥲\n"
                "일 + 요리부 잘 마무리하구서 올께요!\n"
                "토요일은 7시부터 오래 바요 도리!!\n"
                "이따 스페에서 같이 이야기해요!!!")
        events = notice.analyze_schedule("금요일 . . ! !", body, published, group="hanayo")
        self.assertEqual([(e["date"], e["status"]) for e in events], [
            ("2026-12-18", "cancelled"),
            ("2026-12-18", "space"),
            ("2026-12-19", "scheduled"),
        ])
        self.assertEqual(next(e["time"] for e in events if e["status"] == "space"), "23:00")
        tomorrow = next(e for e in events if e["date"] == "2026-12-19")
        self.assertEqual(tomorrow["time"], "")
        self.assertIn("7시", tomorrow["time_note"])
        self.assertIn("오전/오후 미확인", tomorrow["time_note"])
        notice.record_schedule("hanayo", "금요일 . . ! !", body, published, URL,
                               events=events)
        state = notice._read(self.state)
        self.assertEqual(state["hanayo:2026-12-18:unspecified"]["status"], "cancelled")
        self.assertEqual(state["hanayo:2026-12-18:x_space"]["time"], "23:00")
        self.assertEqual(state["hanayo:2026-12-19:unspecified"]["status"], "scheduled")
        card = dashboard.render(datetime(2026, 12, 18, 19, tzinfo=KST))
        panels = card["components"][0]["components"]
        hiyori = next(part["content"] for part in panels
                      if part.get("content", "").startswith("### 하나요 히요리 · 방송 일정"))
        self.assertEqual(panels[0]["type"], 12)
        self.assertNotIn("🔄", hiyori)
        self.assertIn("기존 방송에서 스페이스로 변경", hiyori)
        self.assertIn("🎙️ [**12/18 (금)**]", hiyori)
        self.assertIn("X 스페이스 · **23:00**", hiyori)
        self.assertIn("📺 [**12/19 (토)**]", hiyori)
        self.assertIn("**7시**", hiyori)
        self.assertIn("오전·오후 미확정", hiyori)
        self.assertTrue(all(line.startswith(("🎙️", "📺", "-# ")) for line in hiyori.splitlines()[1:]))

    def test_space_change_without_explicit_broadcast_replacement_is_not_cancelled(self):
        events = notice.analyze_schedule("금요일 . . ! !",
            "오늘은 11시 스페이스로 변경되었어요! 이따 스페에서 이야기해요!",
            "2026-12-18T18:19:00+09:00", group="hanayo")
        self.assertFalse(any(e["status"] == "cancelled" for e in events))

    def test_space_only_notice_is_not_chzzk_broadcast(self):
        events = notice.analyze_schedule("오늘 공지", "오늘 밤 11시 스페이스 진행합니다", POST)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], "space")
        self.assertEqual(events[0]["time"], "23:00")

    def test_real_friday_late_notice_ignores_yesterday_morning(self):
        events = notice.analyze_schedule(
            "금요일 ! !", "11:30 방송 입니다!!\n어제 아침에 방종하구 자고\n평소보단 짧방이 될 것 같아요\n오늘 넘 늦게 안자도록 할께요! 이따 방송에서 만나요",
            "2026-11-20T20:52:00+09:00")
        self.assertEqual(events[0]["time"], "23:30")
        self.assertEqual(events[0]["play_type"], "짧은 방송")

    def test_tomorrow_colon_clock_is_ambiguous(self):
        events = notice.analyze_schedule("내일 방송 공지", "내일 9:30 방송", POST)
        self.assertEqual(events[0]["time"], "")
        self.assertIn("오전/오후 미확인", events[0]["time_note"])

    def test_real_tuesday_break_and_tomorrow_live_flattened(self):
        published = "2026-11-24T19:02:00+09:00"
        body = "회사 일정으루 휴방입니다..!! 무사히 미라클모닝(?)을 하고 지금은 밥도 먹구있어요 맛있다아🍚 모두 저녁 맛있게 먹구!! 내일은 생방으로 만나요 여러부운!!👻💗"
        notice._save(self.state, {"hanayo:2026-11-25:unspecified": {
            "status": "break", "time": "", "source": URL, "published_at": published}})
        events = notice.analyze_schedule("화요일은 . . !", body, published)
        self.assertEqual([(e["date"], e["status"]) for e in events],
                         [("2026-11-24", "break"), ("2026-11-25", "scheduled")])
        self.assertEqual(events[1]["time_note"], "시간 미정")
        notice.record_schedule("hanayo", "화요일은 . . !", body, published, URL)
        state = notice._read(self.state)
        self.assertEqual(state["hanayo:2026-11-25:unspecified"]["status"], "scheduled")
        card = str(dashboard.render(datetime(2026, 11, 25, 18, tzinfo=KST)))
        self.assertIn("방송 예정 · 시간 미정", card)
        self.assertNotIn("11/24", card)

    def test_real_huya_nov29_connector_and_approximate_time(self):
        from discord_v2 import alert
        published = "2026-11-29T15:31:00+09:00"
        body = ("오늘 방송은 조금 여유롭게 시작합니다~\n"
                "오후 7시 쯤에 시작하려고해요!\n"
                "뭐 할지는 아직 정하진 않았지만 좀 피곤해서 편안한 게임이 하고싶습니댜...\n"
                "그리고 30일은 휴방입니당!\n이따 보아요 바쿠씨!!\n조금만 더 누워 있을게용...")
        notice._save(self.state, {"sakihane:2026-11-29:unspecified": {
            "status": "break", "time": "", "source": URL, "published_at": published}})
        for connector in ("그리고 ", "참고로 ", "또한 ", "아 맞다! ", ""):
            with self.subTest(connector=connector):
                variant = body.replace("그리고 ", connector)
                events = notice.analyze_schedule("11월 29일 방송 일정!", variant, published)
                self.assertEqual([(e["date"], e["status"], e["time"]) for e in events],
                                 [("2026-11-29", "scheduled", "19:00"), ("2026-11-30", "break", "")])
                self.assertEqual(events[0]["time_note"], "전후")
                self.assertFalse(events[0].get("content"))
        notice.record_schedule("sakihane", "11월 29일 방송 일정!", body, published, URL)
        card = str(dashboard.render(datetime(2026, 11, 29, 17, tzinfo=KST)))
        self.assertIn("전후**", card)
        self.assertIn("🌙 [**11/30 (월)**]", card)
        self.assertNotIn("🌙 [**11/29 (일)**]", card)
        payload = str(alert("cafe", "사키하네 후야", title="11월 29일 방송 일정!",
                            body=body, date=published, url=URL))
        self.assertIn("방송 예고", payload)
        self.assertIn("19:00 전후", payload)

    def test_december_rest_and_indirect_return(self):
        published = "2026-12-01T16:16:00+09:00"
        title = "12월 1일 휴방 일정"
        body = ("컨디션 문제로 쉬어갑니다용...\n"
                "11월의 마지막을 같이 못 놀아서 아쉬운데 12월의 시작 까지 같이 못 있어줘서 미안해요\n"
                "피로가 좀 누적이 되었는지 자꾸 텐션이 떨어지네요\n"
                "오늘 하루 푹 쉬고 내일 찾아오도록 하겠습니다!")
        notice._save(self.state, {"sakihane:2026-12-02:unspecified": {
            "status": "break", "source": URL, "time": "", "published_at": published}})
        events = notice.analyze_schedule(title, body, published)
        self.assertEqual([(e["date"], e["status"]) for e in events],
                         [("2026-12-01", "break"), ("2026-12-02", "scheduled")])
        self.assertEqual(events[1]["confidence"], "contextual")
        self.assertIn("찾아오도록", events[1]["evidence"])
        notice.record_schedule("sakihane", title, body, published, URL)
        card = str(dashboard.render(datetime(2026, 12, 2, 7, tzinfo=KST)))
        self.assertIn("방송 예정 · 시간 미정", card)
        self.assertNotIn("🌙 [**12/02 (수)**]", card)
        self.assertNotIn("🌙 [**12/01 (화)**]", card)

    def test_context_return_variants_and_non_broadcast(self):
        published = "2026-12-01T16:16:00+09:00"
        for phrase in ("내일 찾아올게요", "내일 다시 올게요", "오늘 푹 쉬고 내일 만나요"):
            with self.subTest(phrase=phrase):
                events = notice.analyze_schedule("12월 1일 휴방 일정", phrase, published)
                self.assertEqual(events[-1]["status"], "scheduled")
                self.assertEqual(events[-1]["date"], "2026-12-02")
        for phrase in ("내일 올 수 있을 것 같아요", "내일 회사에 찾아오겠습니다", "내일 카페에 찾아올게요"):
            with self.subTest(phrase=phrase):
                events = notice.analyze_schedule("12월 1일 휴방 일정", phrase, published)
                self.assertFalse(any(e["date"] == "2026-12-02" for e in events))

    def test_explicit_rest_interval(self):
        events = notice.analyze_schedule("12월 1일 휴방 일정", "모레까지 쉬겠습니다",
                                         "2026-12-01T16:16:00+09:00")
        self.assertEqual([(e["date"], e["status"]) for e in events],
                         [("2026-12-01", "break"), ("2026-12-02", "break"), ("2026-12-03", "break")])

    def test_missing_publication_date_never_invents_today(self):
        self.assertIsNone(notice.record_schedule(
            "hanayo", "오늘 방송", "오후 9시 방송", "", URL))

    def test_reconcile_cached_complete_cafe_notice_when_detail_api_unavailable(self):
        article = {"id": "123", "title": "12월 18일 방송 일정!",
                   "date": "2026-12-18T15:12:00+09:00", "url": URL}
        original_body = ("오늘 방송은 오후 6시부터 시작합니다~!\n"
                         "19일 20일은 휴방이니 오늘 재미있게 놀아봅시다!")
        notice._save(notice._analysis_path(self.state), {"notices": [{
            "group": "sakihane", "source": URL, "published": article["date"],
            "body": original_body, "truncated": False}]})
        boards = [{"menu_id": "382", "group": "sakihane"}]
        with patch("cafe_notifier.BOARDS", boards), \
             patch("cafe_notifier.get_articles", return_value=[article]), \
             patch("cafe_notifier.article_detail", side_effect=ValueError("Full body unavailable")):
            count = notice.reconcile_recent_cafe_schedules(
                datetime(2026, 12, 18, 16, tzinfo=KST))
        data = notice._read(self.state)
        self.assertEqual(count, 1)
        self.assertEqual(data["sakihane:2026-12-18:unspecified"]["time"], "18:00")
        self.assertEqual(data["sakihane:2026-12-19:unspecified"]["status"], "break")
        self.assertEqual(data["sakihane:2026-12-20:unspecified"]["status"], "break")

    def test_cached_cafe_notice_rejects_truncated_or_wrong_publication(self):
        article = {"date": "2026-12-18T15:12:00+09:00", "url": URL}
        notice._save(notice._analysis_path(self.state), {"notices": [{
            "group": "sakihane", "source": URL, "published": article["date"],
            "body": "19일 20일 휴방", "truncated": True}]})
        self.assertEqual(notice._saved_cafe_notice_body("sakihane", article), "")
        article["date"] = "2026-12-19T15:12:00+09:00"
        self.assertEqual(notice._saved_cafe_notice_body("sakihane", article), "")

    def test_reconcile_recent_seen_cafe_notice_without_notifying(self):
        article = {"id": "123", "title": "오늘 방송",
                   "date": POST, "url": URL}
        boards = [{"menu_id": "431", "group": "hanayo"}]
        with patch("cafe_notifier.BOARDS", boards), \
             patch("cafe_notifier.get_articles", return_value=[article]), \
             patch("cafe_notifier.article_detail", return_value=("오늘 오후 9시 방송합니다", [])):
            count = notice.reconcile_recent_cafe_schedules(
                datetime(2026, 11, 16, 17, tzinfo=KST))
        self.assertEqual(count, 1)
        self.assertTrue(self.state.exists())


    def test_personal_next_day_reason_is_not_broadcast_date(self):
        published = "2026-12-09T17:50:00+09:00"
        body = ("하요링!! 오늘은! 오후 9시 방송이에요!👻 "
                "내일은 오전 일정이 잇는 날이라서 평소보다는 짧방이 됩니닷🥲 "
                "이따 저녁밥도 맛있게 먹구 방도 따뜻하게 하구! 방송에서 만나요 도리이!!")
        notice._save(self.state, {"hanayo:2026-12-10:unspecified": {
            "status":"scheduled", "time":"21:00", "source":URL, "published_at":published}})
        result = notice.record_schedule("hanayo", "수요일 ! !", body, published, URL)
        self.assertEqual(result["time"], "21:00")
        self.assertEqual(result["play_type"], "짧은 방송")
        state = notice._read(self.state)
        self.assertIn("hanayo:2026-12-09:unspecified", state)
        self.assertNotIn("hanayo:2026-12-10:unspecified", state)

    def test_personal_reason_does_not_hide_real_future_broadcast(self):
        published = "2026-12-09T17:50:00+09:00"
        events = notice.analyze_schedule("내일 방송 일정", "내일 오전 일정이 있어서 오후 9시 방송 예정", published)
        self.assertEqual([(e["date"],e["time"]) for e in events], [("2026-12-10","21:00")])

    def test_personal_reason_with_separate_clock_is_ignored(self):
        published = "2026-12-09T17:50:00+09:00"
        for reason in ("내일 오전 8시 병원 일정 때문에 짧은 방송이 됩니다",
                       "모레 출근 때문에 일찍 끝낼게요",
                       "내일 회사 약속이 있어서 짧방이에요"):
            with self.subTest(reason=reason):
                events = notice.analyze_schedule("수요일 ! !", "오늘 오후 9시 방송입니다! "+reason, published)
                self.assertEqual([(e["date"],e["time"]) for e in events], [("2026-12-09","21:00")])


    def test_scope_pure_personal_appointment_and_clock(self):
        published="2026-12-09T17:50:00+09:00"
        for reason in ("내일 오전 8시 병원 예약이 있어요", "모레 회사 일정이 있어요",
                       "내일 오전 7시 출근해요"):
            with self.subTest(reason=reason):
                events=notice.analyze_schedule("방송 공지", "오늘 오후 9시 방송입니다! "+reason,published)
                self.assertEqual([(e["date"],e["time"]) for e in events],[("2026-12-09","21:00")])

    def test_conflicting_relative_dates_refuse_to_guess(self):
        published="2026-12-09T17:50:00+09:00"
        events=notice.analyze_schedule("방송 공지", "오늘 또는 내일 오후 9시 방송입니다",published)
        self.assertEqual(events,[])

    def test_separate_dated_broadcasts_keep_separate_times(self):
        published="2026-12-09T17:50:00+09:00"
        events=notice.analyze_schedule("방송 공지", "오늘 오후 9시 방송입니다! 내일 오후 8시 방송 예정입니다",published)
        self.assertEqual([(e["date"],e["time"]) for e in events],[("2026-12-09","21:00"),("2026-12-10","20:00")])

    def test_undated_broadcast_cannot_borrow_personal_date(self):
        published="2026-12-09T17:50:00+09:00"
        self.assertEqual(notice.analyze_schedule("안내", "내일 오전 병원 예약이 있어요! 오후 9시 방송입니다",published),[])


    def test_real_huya_dec13_rest_range_alert_and_hub(self):
        from discord_v2 import alert
        published="2026-12-13T15:08:00+09:00"
        title="12월 13일 방송 일정!"
        body=("좀보이드 마지막 날...!\n내실을 더 다지고 싶다.... 요리 하고싶다....\n"
              "통나무 썰어서 집짓는거 못해서 아쉽다.......\n아무튼 오늘도 잘 부탁드립니다!\n"
              "오늘은 체력 비축을 위해 좀 여유롭게 오후 7시에 오도록 할게요.\n"
              "내일은 실버팰리스 나오는 날이라 가급적이면 일찍 해보고싶네요!\n"
              "그리고 다음주는 15~17일 휴방입니다!\n이따 봐요옹")
        expected=[("2026-12-13","scheduled","19:00"),
                  ("2026-12-15","break",""),("2026-12-16","break",""),("2026-12-17","break","")]
        events=notice.analyze_schedule(title,body,published)
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],expected)
        notice.record_schedule("sakihane",title,body,published,URL)
        state=notice._read(self.state)
        for day,status,clock in expected:
            event=state["sakihane:"+day+":unspecified"]
            self.assertEqual((event["status"],event["time"]),(status,clock))
        self.assertNotIn("sakihane:2026-12-14:unspecified",state)
        payload=str(alert("cafe","사키하네 후야",title=title,body=body,date=published,url=URL))
        for day in ("15","16","17"):
            self.assertIn("12/"+day+" · 휴방",payload)
        self.assertIn("12/13 · 19:00 · 방송 예정",payload)
        card=str(dashboard.render(datetime(2026,12,15,10,tzinfo=KST)))
        self.assertIn("🌙 [**12/15 (화)**]",card)

    def test_inclusive_rest_range_variants(self):
        published="2026-12-13T15:08:00+09:00"
        for phrase in ("15~17일 휴방입니다","15일～17일 휴방","12월 15~17일 휴방",
                       "12월 15일부터 17일까지 휴방","15–17일 방송은 휴방"):
            with self.subTest(phrase=phrase):
                events=notice.analyze_schedule("12월 13일 방송 일정!",
                    "오늘 오후 7시 방송입니다! "+phrase,published)
                self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],
                  [("2026-12-13","scheduled","19:00"),("2026-12-15","break",""),
                   ("2026-12-16","break",""),("2026-12-17","break","")])

    def test_explicit_rest_range_crosses_year(self):
        events=notice.analyze_schedule("12월 30일~1월 2일 휴방 안내","푹 쉬고 오겠습니다.",
                                       "2026-12-28T15:00:00+09:00")
        self.assertEqual([(e["date"],e["status"]) for e in events],
                         [(d,"break") for d in ("2026-12-30","2026-12-31","2027-01-01","2027-01-02")])

    def test_invalid_uncertain_or_negated_rest_range_no_endpoint_leak(self):
        published="2026-12-13T15:08:00+09:00"
        for phrase in ("17~15일 휴방","15~32일 휴방","15~17일 휴방이 아닙니다",
                       "아마 15~17일 휴방","15~17일 휴방할 수도 있어요"):
            with self.subTest(phrase=phrase):
                events=notice.analyze_schedule("12월 13일 방송 일정",
                    "오늘 오후 7시 방송입니다! "+phrase,published)
                self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],
                                 [("2026-12-13","scheduled","19:00")])

    def test_date_range_without_rest_predicate_not_rest(self):
        events=notice.analyze_schedule("12월 13일 방송 일정",
            "오늘 오후 7시 방송입니다! 15~17일 게임 할인 기간이에요",
            "2026-12-13T15:08:00+09:00")
        self.assertFalse(any(e["status"]=="break" for e in events))


    def test_structured_weekday_schedule_uses_explicit_week_scope(self):
        published="2026-12-13T15:08:00+09:00"
        events=notice.analyze_schedule("다음 주 방송 일정",
            "화요일은 휴방입니다. 수요일은 오후 8시 방송 예정입니다. 목요일은 방송 시간이 미정입니다.",
            published)
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],
          [("2026-12-15","break",""),("2026-12-16","scheduled","20:00"),("2026-12-17","scheduled","")])

    def test_structured_headings_and_clock_roles(self):
        published="2026-12-13T15:08:00+09:00"
        events=notice.analyze_schedule("방송 일정",
            "12월 15일\n휴방입니다\n12월 16일\n오후 8시에 방송 시작합니다",
            published)
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],
                         [("2026-12-15","break",""),("2026-12-16","scheduled","20:00")])

    def test_structured_date_list_and_multiple_clauses(self):
        published="2026-12-13T15:08:00+09:00"
        events=notice.analyze_schedule("12월 13일 방송 일정",
            "오늘 오후 7시 방송합니다! 15일, 16일, 17일 휴방입니다",published)
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],
          [("2026-12-13","scheduled","19:00"),("2026-12-15","break",""),
           ("2026-12-16","break",""),("2026-12-17","break","")])
        events=notice.analyze_schedule("방송 일정",
            "오늘 오후 7시 방송, 내일 휴방, 모레 오후 8시 방송",published)
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],
          [("2026-12-13","scheduled","19:00"),("2026-12-14","break",""),("2026-12-15","scheduled","20:00")])

    def test_structured_frame_excludes_tentative_and_personal_dates(self):
        from discord_v2 import _parse_korean_datetime
        from notice_context import schedule_frames
        published="2026-12-13T15:08:00+09:00"
        body=("오늘 오후 7시 방송합니다! 내일 오전 8시 병원 예약이 있어요! "
              "15일은 휴방할 수도 있어요! 16일 방송 예정입니다!")
        frames=schedule_frames("방송 일정",body,_parse_korean_datetime(published),notice._event_key)
        self.assertEqual([(f.days[0],f.action,f.certainty) for f in frames],
          [("2026-12-13","scheduled","explicit"),("2026-12-14","other","excluded"),
           ("2026-12-15","break","tentative"),("2026-12-16","scheduled","explicit")])
        events=notice.analyze_schedule("방송 일정",body,published)
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],
          [("2026-12-13","scheduled","19:00"),("2026-12-16","scheduled","")])

    def test_structured_weekday_no_implicit_next_week(self):
        from discord_v2 import _parse_korean_datetime
        from notice_context import schedule_frames
        published="2026-12-13T15:08:00+09:00"
        self.assertEqual(schedule_frames("공지","화요일은 휴방입니다",
                         _parse_korean_datetime(published),notice._event_key),[])


    def test_structured_conflicting_clocks_not_guessed(self):
        events=notice.analyze_schedule("방송 일정",
            "오늘 오후 7시 방송합니다! 오늘 오후 8시 방송합니다!",
            "2026-12-13T15:08:00+09:00")
        self.assertEqual(events,[])


    def test_engine_scope_continuation_and_creator_dictionary(self):
        from discord_v2 import _parse_korean_datetime
        from notice_context import schedule_frames
        from notice_normalizer import normalize_creator
        published="2026-12-13T15:08:00+09:00"
        self.assertEqual(normalize_creator("휴방입니당","sakihane"),"휴방입니다")
        self.assertEqual(normalize_creator("휴방입니당","hanayo"),"휴방입니당")
        frames=schedule_frames("방송 일정","내일 방송 예정입니다. 시간은 오후 8시입니다.",
                              _parse_korean_datetime(published),notice._event_key,group="sakihane")
        self.assertEqual(len(frames),1)
        self.assertEqual(frames[0].date_source,"continuation")
        self.assertEqual(frames[0].clocks,("오후 8시",))
        events=notice.analyze_schedule("방송 일정","내일 방송 예정입니다. 시간은 오후 8시입니다.",published,group="sakihane")
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],[("2026-12-14","scheduled","20:00")])
        frames=schedule_frames("방송 일정","내일 방송 예정입니다. 병원 예약이 있어요. 시간은 오후 8시입니다.",
                              _parse_korean_datetime(published),notice._event_key)
        self.assertEqual(frames[0].clocks,())

    def test_engine_private_corpus_dedup_and_no_automatic_learning(self):
        import json
        from datetime import timedelta
        now=datetime.now(KST)
        published=(now-timedelta(minutes=1)).isoformat()
        body="오늘 오후 11시 방송합니다!"
        diag={}
        events=notice.analyze_schedule("오늘 방송 일정",body,published,group="sakihane",diagnostics=diag)
        self.assertTrue(events)
        self.assertTrue(diag["legacy"])
        self.assertTrue(diag["frame_candidates"])
        notice.record_schedule("sakihane","오늘 방송 일정",body,published,URL,events=events,diagnostics=diag)
        notice.record_schedule("sakihane","오늘 방송 일정",body,published,URL,events=events,diagnostics=diag)
        path=notice._analysis_path(self.state)
        data=json.loads(path.read_text())
        self.assertEqual(len(data["notices"]),1)
        self.assertEqual(data["notices"][0]["review"],"unreviewed")
        self.assertEqual(len(data["history"]),1)
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        quality=notice.public_analysis_quality(self.state.parent)
        self.assertEqual(quality["notices"],1)
        self.assertEqual(quality["reviewed"],0)
        self.assertNotIn(body,str(quality))
        self.assertNotIn(URL,str(quality))
        data["notices"][0]["final"]=[{"date":"2099-01-01","time":"00:00","status":"break"}]
        data["notices"][0]["review"]="verified"
        path.write_text(json.dumps(data))
        self.assertEqual(notice.analyze_schedule("오늘 방송 일정",body,published,group="sakihane"),events)

    def test_engine_actual_comparison_uses_precise_api_and_prior_notice(self):
        from datetime import timedelta
        now=datetime.now(KST)
        actual=(now-timedelta(days=1)).replace(hour=20,minute=10,second=0,microsecond=0)
        published=actual.replace(hour=15).isoformat()
        day=actual.date().isoformat()
        title=day+" 방송 일정"
        notice.record_schedule("sakihane",title,"오후 8시 방송합니다",published,URL)
        notice._save(self.state.parent/"community_live_sessions.json",{"sessions":[
          {"id":"real","group":"sakihane","started":actual.isoformat(),"start_source":"api_open_date"},
          {"id":"estimate","group":"sakihane","started":actual.isoformat(),"start_source":"first_live_poll"}]})
        quality=notice.public_analysis_quality(self.state.parent,now=now)
        self.assertEqual(quality["actual_comparison"],{"samples":1,"early":0,"within_5min":0,"late":1})
        # Later correction must not retroactively count as a prediction.
        notice.record_schedule("sakihane",title,"오후 9시 방송합니다",
            (actual+timedelta(minutes=1)).isoformat(),URL+"&new=1")
        self.assertEqual(notice.public_analysis_quality(self.state.parent,now=now)["actual_comparison"]["late"],1)

    def test_engine_conflict_and_unreviewed_case_observed(self):
        from datetime import timedelta
        now=datetime.now(KST)
        published=(now-timedelta(minutes=1)).isoformat()
        body="오늘 오후 7시 방송합니다! 오늘 오후 8시 방송합니다!"
        diag={}
        events=notice.analyze_schedule("오늘 방송 일정",body,published,diagnostics=diag)
        self.assertEqual(events,[])
        self.assertTrue(diag["conflicting_days"])
        notice.record_schedule("sakihane","오늘 방송 일정",body,published,URL,events=events,diagnostics=diag)
        quality=notice.public_analysis_quality(self.state.parent)
        self.assertEqual(quality["comparison"]["conflict"],1)
        self.assertEqual(quality["without_events"],1)
        self.assertEqual(quality["reviewed"],0)


    def test_cafe_correction_edits_only_original_text_and_keeps_media(self):
        from copy import deepcopy
        from unittest.mock import Mock
        from discord_v2 import alert
        from discord_message_sync import cafe_existing_message
        receipt={"id":"12345","channel_id":"678","webhook_id":"999"}
        hook="https://discord.com/api/webhooks/999/token"
        before=alert("cafe","하나요 히요리",role_id="123",title="오늘 방송",
                     body="오늘 오후 7시 방송합니다",url=URL,date=POST,
                     images=["https://example.org/original.png"],schedule_events=[])
        original={**receipt,"flags":32768,"components":deepcopy(before["components"]),"attachments":[]}
        target=alert("cafe","하나요 히요리",title="오늘 방송 수정",
                     body="오늘 오후 8시 방송합니다",url=URL,date=POST,schedule_events=[])
        get=Mock(return_value=Mock(status_code=200,json=lambda:deepcopy(original)))
        def accepted(url,**kwargs):
            value=kwargs["json"]
            self.assertEqual(value["allowed_mentions"]["parse"],[])
            self.assertEqual(value["allowed_mentions"]["roles"],[])
            self.assertIn("https://example.org/original.png",str(value))
            self.assertIn("<@&123>",str(value))
            self.assertIn("오늘 오후 8시 방송합니다",str(value))
            self.assertNotIn("오늘 오후 7시 방송합니다",str(value))
            return Mock(status_code=200,json=lambda:{**receipt,"components":value["components"]})
        edit=Mock(side_effect=accepted)
        self.assertEqual(cafe_existing_message(receipt,hook,URL,target,get=get,patch=edit),"updated")
        edit.assert_called_once()
        self.assertIn("/messages/12345",edit.call_args.args[0])
        self.assertEqual(cafe_existing_message(receipt,hook,URL,before,get=get,patch=edit),"unchanged")
        self.assertEqual(edit.call_count,1)
        wrong=dict(receipt,webhook_id="42")
        self.assertEqual(cafe_existing_message(wrong,hook,URL,target,get=get,patch=edit),"identity_unverified")
        self.assertEqual(edit.call_count,1)

    def test_cafe_correction_preserves_attachment_reference(self):
        from discord_message_sync import _writable_cafe_components
        media="https://cdn.discordapp.com/attachments/1/2/pic.png"
        original=[{"type":12,"items":[{"media":{"url":media,"width":200,"proxy_url":media},"description":"팬아트"}]}]
        attachments=[{"id":"2","filename":"pic.png","url":media}]
        result=_writable_cafe_components(original,attachments)
        # A retained CDN attachment is not a new multipart upload.
        self.assertEqual(result,[{"type":12,"items":[{"media":{"url":media},"description":"팬아트"}]}])

    def test_cafe_correction_retains_profile_and_fanart_through_patch(self):
        from copy import deepcopy
        import io
        import json
        from PIL import Image
        from unittest.mock import MagicMock, Mock
        from discord_message_sync import cafe_existing_message, _cafe_media_slots
        receipt={"id":"12345","channel_id":"678","webhook_id":"999"}
        hook="https://discord.com/api/webhooks/999/token"
        urls=["https://cdn.discordapp.com/attachments/678/111/profile.png?ex=old",
              "https://cdn.discordapp.com/attachments/678/222/art.png?ex=old"]
        # This is the real failing Discord V2 layout: consumed uploads are
        # represented in media components but absent from message attachments.
        parts=[{"type":9,"components":[{"type":10,"content":"하나요 히요리"}],
                "accessory":{"type":11,"media":{"url":urls[0]}}},
               {"type":10,"content":"**🟢 NAVER CAFE**"},
               {"type":10,"content":"## [공지]("+URL+")"},
               {"type":10,"content":"기존 일정"},
               {"type":12,"items":[{"media":{"url":urls[1]},"description":"팬아트"}]}]
        original={**receipt,"flags":32768,"attachments":[],
                  "components":[{"type":17,"components":parts}]}
        target=deepcopy(original)
        target["components"][0]["components"][3]["content"]="변경 일정"
        image=io.BytesIO()
        Image.new("RGB",(8,8),"red").save(image,format="PNG")
        raw=image.getvalue()
        def download(url,**kw):
            if "/webhooks/" in url:
                return Mock(status_code=200,json=lambda:deepcopy(original))
            response=MagicMock()
            response.__enter__.return_value=response
            response.status_code=200
            response.iter_content.return_value=[raw]
            return response
        get=Mock(side_effect=download)
        def accepted(url,**kwargs):
            payload=json.loads(kwargs["data"]["payload_json"])
            self.assertNotIn("attachments",payload)
            files=kwargs["files"]
            self.assertEqual(len(files),2)
            slots=_cafe_media_slots(payload["components"])
            for index,slot in enumerate(slots):
                filename,data,mime=files["files[%d]"%index]
                self.assertEqual(data,raw)
                self.assertEqual(mime,"image/png")
                self.assertEqual(slot["url"],"attachment://"+filename)
                slot.update({"url":"https://cdn.discordapp.com/attachments/678/%d/%s"%(900+index,filename),
                             "width":8,"height":8})
            return {**receipt,"attachments":[],"components":payload["components"]}
        def patch_ok(url,**kwargs):
            return Mock(status_code=200,json=lambda:accepted(url,**kwargs))
        self.assertEqual(cafe_existing_message(receipt,hook,URL,target,get=get,patch=Mock(side_effect=patch_ok)),"updated")
        def patch_bad(url,**kwargs):
            ack=accepted(url,**kwargs)
            _cafe_media_slots(ack["components"])[-1]["width"]=None
            return Mock(status_code=200,json=lambda:ack)
        self.assertEqual(cafe_existing_message(receipt,hook,URL,target,get=get,patch=Mock(side_effect=patch_bad)),"edit_unverified")
        def download_missing(url,**kw):
            if "/webhooks/" in url:
                return Mock(status_code=200,json=lambda:deepcopy(original))
            response=MagicMock()
            response.__enter__.return_value=response
            response.status_code=404
            return response
        do_edit=Mock()
        self.assertEqual(cafe_existing_message(receipt,hook,URL,target,get=download_missing,patch=do_edit),"media_unavailable")
        do_edit.assert_not_called()

    def test_cafe_correction_bounded_legacy_lookup_unique_source(self):
        from unittest.mock import Mock
        from discord_message_sync import cafe_history_receipt
        from discord_v2 import alert
        receipt={"id":"12345","channel_id":"678","webhook_id":"999"}
        msg={**receipt,"components":alert("cafe","하나요 히요리",title="오늘",url=URL,schedule_events=[])["components"]}
        get=Mock(side_effect=[Mock(status_code=200,json=lambda:{"id":"999","channel_id":"678"}),
                              Mock(status_code=200,json=lambda:[msg,dict(msg,webhook_id="888")])])
        cache={}
        self.assertEqual(cafe_history_receipt("https://discord.com/api/webhooks/999/token",URL,"bot",cache,get=get),receipt)
        self.assertEqual(cafe_history_receipt("https://discord.com/api/webhooks/999/token",URL,"bot",cache,get=get),receipt)
        self.assertEqual(get.call_count,2)
        cache["999"].append(dict(msg,id="987"))
        self.assertIsNone(cafe_history_receipt("https://discord.com/api/webhooks/999/token",URL,"bot",cache,get=get))

    def test_cafe_correction_guard_and_dedup(self):
        board={"menu_id":"431","group":"hanayo"}
        article={"id":"123","url":URL,"date":POST}
        events=notice.analyze_schedule("오늘 방송","오늘 오후 8시 방송합니다",POST)
        self.assertTrue(events)
        with patch("discord_event_dedup.get_status",return_value="sent"), \
             patch("discord_event_dedup.get_receipt",return_value={"id":"12345","channel_id":"678","webhook_id":"999"}), \
             patch("discord_message_sync.cafe_existing_message",return_value="updated") as edit:
            notice.reconcile_cafe_message(board,article,"오늘 방송","오늘 오후 8시 방송합니다",events,{}, {})
            notice.reconcile_cafe_message(board,article,"오늘 방송","오늘 오후 8시 방송합니다",events,{}, {})
            edit.assert_called_once()
            notice.reconcile_cafe_message(board,article,"오늘 방송","불확실",[],{"conflicting_days":["2026-11-16"]},{})
            edit.assert_called_once()
        self.assertEqual(notice.public_correction_quality(self.state.parent)["review_required"],1)

    def test_cafe_conflict_preserves_prior_calendar(self):
        notice.record_schedule("hanayo","오늘 방송","오늘 오후 7시 방송합니다",POST,URL)
        old=notice._read(self.state)
        events=notice.analyze_schedule("오늘 방송","오늘 오후 8시 방송합니다",POST)
        notice.record_schedule("hanayo","오늘 방송","오늘 오후 8시 방송합니다",POST,URL,
                               events=events,diagnostics={"conflicting_days":["2026-11-17"]})
        self.assertEqual(notice._read(self.state),old)


    def test_real_huya_dec14_weekly_recap_and_indirect_return(self):
        from discord_v2 import alert
        # The copied Discord text does not include the publication timestamp.
        # Exercise an explicit representative morning timestamp, not a guessed
        # real timestamp, plus the midnight ambiguity case below.
        published="2026-12-14T10:00:00+09:00"
        title="12월 14일 방송 일정!"
        body=("오늘은 실버 팰리스 오픈! 밥 먹고 마실 것도 여유롭게 챙기고 1시 쯤 오겠습니다! "
              "스토리는 지난번에 봤으니 빠르게 슉슉 넘어가는 걸로...! "
              "일찍 켜서 아무래도 늦게까지는 못할 것 같아요... "
              "그리고 15~17일 휴방입니다! 이번주는 오늘이랑 18일 방송 밖에 없네요 "
              "으아아 컨디션 관리랑 크리스마스 콘서트 준비 잘 하고 올게요!")
        # Cafe may flatten the line after 없네요 without a punctuation mark.
        expected=[("2026-12-14","scheduled","13:00"),
                  ("2026-12-15","break",""),("2026-12-16","break",""),
                  ("2026-12-17","break",""),("2026-12-18","scheduled","")]
        diag={}
        events=notice.analyze_schedule(title,body,published,group="sakihane",diagnostics=diag)
        self.assertEqual([(e["date"],e["status"],e["time"]) for e in events],expected)
        self.assertEqual(events[0]["time_note"],"전후")
        self.assertEqual(events[-1]["time_note"],"시간 미정")
        self.assertFalse(diag["conflicting_days"])
        self.assertFalse(diag["cross_conflicts"])
        notice.record_schedule("sakihane",title,body,published,URL,events=events,diagnostics=diag)
        state=notice._read(self.state)
        self.assertEqual([(state["sakihane:"+day+":unspecified"]["status"],
                           state["sakihane:"+day+":unspecified"]["time"]) for day,_,_ in expected],
                         [(status,clock) for _,status,clock in expected])
        card=str(alert("cafe","사키하네 후야",title=title,body=body,date=published,url=URL,schedule_events=events))
        self.assertIn("방송 예고",card)
        self.assertIn("12/14 · 13:00 전후 · 방송 예정",card)
        self.assertIn("12/18 · 시간 미정 · 방송 예정",card)

    def test_weekly_recap_only_names_confirmed_days(self):
        from discord_v2 import _parse_korean_datetime
        from notice_analyzer import weekly_only_days
        posted=_parse_korean_datetime("2026-12-14T10:00:00+09:00")
        for text in ("이번주는 오늘이랑 18일 방송 밖에 없네요",
                     "이번 주에는 오늘과 18일 방송밖에 없습니다",
                     "이번 주 오늘, 18일 방송 밖에 없어요"):
            self.assertEqual(weekly_only_days(text,posted,notice._event_key),("2026-12-14","2026-12-18"))
        for text in ("이번주는 오늘이랑 18일 방송 밖에 없을 것 같아요",
                     "이번주는 오늘이랑 25일 방송 밖에 없네요",
                     "이번주는 오늘이랑 18일 약속 밖에 없네요",
                     "다음주는 오늘이랑 18일 방송 밖에 없네요"):
            self.assertIsNone(weekly_only_days(text,posted,notice._event_key))
        events=notice.analyze_schedule("12월 14일 방송 일정!",
            "오늘 오후 1시 방송합니다! 이번주는 오늘이랑 18일 방송 밖에 없네요!",
            posted.isoformat())
        self.assertEqual([(e["date"],e["status"]) for e in events],
                         [("2026-12-14","scheduled"),("2026-12-18","scheduled")])

    def test_return_clock_requires_unique_future_and_broadcast_scope(self):
        from notice_time_roles import scoped_return_clock
        from discord_v2 import _parse_korean_datetime
        morning=_parse_korean_datetime("2026-12-14T10:00:00+09:00")
        midnight=_parse_korean_datetime("2026-12-14T00:15:00+09:00")
        self.assertEqual(scoped_return_clock("밥 먹고 1시 쯤 오겠습니다! 지난번에 봤어요",morning),"13:00")
        self.assertIsNone(scoped_return_clock("1시 쯤 오겠습니다",midnight))
        for text in ("내일 1시 쯤 오겠습니다","병원에서 1시 쯤 오겠습니다",
                     "아마 1시 쯤 오겠습니다","1시 또는 2시 쯤 오겠습니다",
                     "1시 쯤 오겠습니다! 2시 방송합니다"):
            self.assertIsNone(scoped_return_clock(text,morning))

    def test_midnight_x_tomorrow_requires_sleep_and_verified_weekly_plan(self):
        published = "2026-12-18T00:11:34+09:00"
        url = "https://x.com/SakihaneHuya/status/2133580873421426720"
        body = ("청소~ 청소를 하쟈~\n방송을 안하니까 스케쥴 끝나고 집 와서 낮잠 자는게 루틴이 되어버렸어요\n"
                "잠이 안 와서 뭐라도 해야겠습니다...\n내일은 방송도 하는 날이에요!\n메이플도 찍먹 하려고 하는데 스킬이 너무 다 화려해서 당황해하는 중이에요. 이게 메이플이구나...")
        prior = {"group": "sakihane", "source": URL, "published": "2026-12-14T10:43:17+09:00",
                 "body": "그리고 15~17일 휴방입니다!\n이번주는 오늘이랑 18일 방송 밖에 없네요 으아아\n컨디션 관리랑 크리스마스 콘서트 준비 잘 하고 올게요!"}
        event = {"date": "2026-12-19", "status": "scheduled", "topic": "unspecified",
                 "kind": "📺 방송 예고", "time": "", "time_note": "시간 미정"}
        notice._save(notice._analysis_path(self.state), {"notices": [prior]})
        context = notice._midnight_schedule_context
        self.assertEqual(context("sakihane", "", body, published, url, [event], {})[0]["date"], "2026-12-18")
        for candidate, stamp, state in (
            ("내일은 방송도 하는 날이에요!", published, {}),
            (body, "2026-12-18T10:11:34+09:00", {}),
            (body + "\n19일 방송", published, {}),
            (body + "\n일정 변경", published, {}),
            (body, published, {"sakihane:2026-12-19:unspecified": {"source": URL, "status": "scheduled"}}),
            (body, published, {"sakihane:2026-12-18:unspecified": {"source": URL, "status": "break"}}),
        ):
            self.assertEqual(context("sakihane", "", candidate, stamp, url, [event], state), [event])
        # Repair an already-seen incorrect date without posting another alert.
        notice._save(self.state, {"sakihane:2026-12-19:unspecified":
                     {"source": url, "status": "scheduled", "published_at": published}})
        notice._save(notice._analysis_path(self.state), {"notices": [prior, {
            "group": "sakihane", "source": url, "published": published, "title": "", "body": body}]})
        with patch.object(notice, "_record_analysis_evidence"):
            self.assertEqual(notice.reconcile_midnight_x_schedules(datetime(2026, 12, 18, 1, tzinfo=KST)), 1)
        state = notice._read(self.state)
        self.assertNotIn("sakihane:2026-12-19:unspecified", state)
        self.assertEqual(state["sakihane:2026-12-18:unspecified"]["published_at"], published)
        self.assertEqual(state["sakihane:2026-12-18:unspecified"]["time_note"], "시간 미정")


if __name__ == "__main__":
    unittest.main()


