"""Timestamp accuracy, optional media limits and safe notice editing."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from discord_v2 import alert, _source_timestamp
from discord_message_sync import _cafe_body_index
from resilience import _fit_optional_media
import random_media


def urls(payload):
    return [v for v in str(payload).split("'") if v.startswith(("https://", "attachment://"))]


class NotificationPolishTests(unittest.TestCase):
    def test_platform_timestamps(self):
        for platform, replay, label, suffix in [
            ("cafe", False, "", "작성됨"), ("x", False, "", "작성됨"),
            ("x", False, "리트윗", "리트윗됨"),
            ("x", False, "리트윗 감지", "리트윗 감지됨"),
            ("youtube", False, "", "업로드됨"), ("chzzk", False, "", "방송 시작"),
            ("chzzk", True, "", "등록됨"), ("cafe", False, "수정", "수정됨")]:
            with self.subTest(platform=platform, replay=replay, label=label):
                result = alert(platform, "하나요 히요리", date="2026-12-30T18:00:00+09:00",
                               replay=replay, date_label=label, schedule_events=[])
                self.assertIn(_source_timestamp("2026-12-30T18:00:00+09:00",
                                  label or {"cafe":"작성","x":"작성","youtube":"업로드",
                                            "chzzk":"등록" if replay else "방송 시작"}[platform]), str(result))
                self.assertIn("에 " + suffix, str(result))
        self.assertEqual(_source_timestamp("2026-12-30", "등록"), "등록 시간 정보 없음")
        self.assertEqual(_source_timestamp("invalid"), "작성 시간 정보 없음")

    def test_every_platform_keeps_timestamp_row_even_with_missing_source(self):
        for platform, replay, label in (("cafe",False,"작성"), ("x",False,"작성"),
                                         ("youtube",False,"업로드"), ("chzzk",False,"방송 시작"),
                                         ("chzzk",True,"등록")):
            for creator in ("하나요 히요리", "사키하네 후야"):
                with self.subTest(platform=platform, creator=creator, replay=replay):
                    card = alert(platform, creator, banner="https://example.com/banner.jpg",
                                 title="제목", body="본문", url="https://example.com/post",
                                 images=["https://example.com/image.jpg"], replay=replay,
                                 avatar="https://example.com/avatar.jpg", schedule_events=[])
                    parts = card["components"][-1]["components"]
                    self.assertIn(label + " 시간 정보 없음", str(parts))
                    self.assertLessEqual(len(parts), 10)

    def test_timestamp_divider_survives_full_card_component_budget(self):
        for platform, replay, label in (
            ("cafe", False, "작성"), ("x", False, "작성"),
            ("x", False, "리트윗"), ("x", False, "리트윗 감지"),
            ("x", False, "스페이스 시작"), ("youtube", False, "업로드"),
            ("chzzk", False, "방송 시작"), ("chzzk", True, "등록")):
            for creator in ("하나요 히요리", "사키하네 후야"):
                for date in ("2026-12-30T18:00:00+09:00", ""):
                    with self.subTest(platform=platform, label=label, creator=creator, date=date):
                        card = alert(platform, creator,
                                     banner="https://example.com/banner.jpg",
                                     avatar="https://example.com/profile.jpg",
                                     role_id="123456789", title="제목", body="본문",
                                     url="https://example.com/post",
                                     images=["https://example.com/photo.jpg"],
                                     replay=replay, date_label=label, date=date,
                                     schedule_events=[], source_button_label="원문 보기")
                        parts = card["components"][-1]["components"]
                        timestamp = _source_timestamp(date, label)
                        stamp_index = next(i for i, part in enumerate(parts)
                                           if part.get("content") == timestamp)
                        self.assertGreater(stamp_index, 1)
                        self.assertEqual(parts[1]["type"], 14)
                        self.assertTrue(parts[1]["divider"])
                        self.assertEqual(parts[stamp_index - 1]["type"], 14)
                        self.assertTrue(parts[stamp_index - 1]["divider"])
                        self.assertFalse(any(p["type"] == 14 for p in parts[stamp_index+1:]))
                        self.assertLessEqual(len(parts), 10)
                        self.assertIn("본문", str(parts))
                        self.assertIn("https://example.com/photo.jpg", str(parts))
                        self.assertIn("https://example.com/banner.jpg", str(parts))
                        self.assertIn("원문 보기", str(parts))

    def test_short_alert_has_no_divider_after_timestamp(self):
        for platform, replay, label in (
            ("chzzk", False, "방송 시작"), ("chzzk", True, "등록"),
            ("youtube", False, "업로드"), ("cafe", False, "작성"),
            ("x", False, "작성"), ("x", False, "리트윗"),
            ("x", False, "스페이스 시작")):
            for creator in ("하나요 히요리", "사키하네 후야"):
                with self.subTest(platform=platform, replay=replay, creator=creator, label=label):
                    card = alert(platform, creator,
                                 banner="https://example.com/banner.jpg",
                                 title="제목", date="2026-12-30T18:00:00+09:00",
                                 replay=replay, date_label=label, schedule_events=[])
                    parts = card["components"][-1]["components"]
                    timestamp = _source_timestamp("2026-12-30T18:00:00+09:00", label)
                    index = next(i for i, p in enumerate(parts) if p.get("content") == timestamp)
                    self.assertEqual(parts[index-1]["type"], 14)
                    self.assertFalse(any(p["type"] == 14 for p in parts[index+1:]))
                    self.assertIn("공식 채널", parts[index+1]["content"])
                    self.assertEqual(parts[index+2]["type"], 12)

    def test_fanart_footer_has_no_divider_after_timestamp(self):
        import fanart_url_media
        import os
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"HANAYO_CHZZK_URL":"https://chzzk.naver.com/123"}), \
             patch.object(fanart_url_media, "HISTORY", Path(tmp)/"history.json"), \
             patch.object(fanart_url_media, "candidates", return_value=[{
                 "post_url":"https://x.com/artist/status/123", "artist":"@artist",
                 "images":["https://pbs.twimg.com/media/art.jpg"]}]):
            card = alert("chzzk", "하나요 히요리",
                         banner="https://example.com/banner.jpg",
                         avatar="https://example.com/profile.jpg",
                         title="방송", url="https://chzzk.naver.com/live/123",
                         date="2026-12-30T18:00:00+09:00")
            result, selected = fanart_url_media.apply(card, group="hanayo")
            self.assertIsNotNone(selected)
            parts = result["components"][-1]["components"]
            stamp = _source_timestamp("2026-12-30T18:00:00+09:00", "방송 시작")
            index = next(i for i, p in enumerate(parts) if p.get("content") == stamp)
            self.assertEqual(parts[index-1]["type"], 14)
            self.assertFalse(any(p["type"] == 14 for p in parts[index+1:]))
            self.assertIn("FAN ART", parts[index+1]["content"])
            self.assertIn("https://pbs.twimg.com/media/art.jpg", str(parts[index+2]))
            self.assertIn("원본 게시물", str(parts[-1]))

    def test_compact_cafe_title_and_body_are_editable_and_legacy_compatible(self):
        import discord_message_sync as sync
        import discord_event_dedup as dedup
        url = "https://cafe.naver.com/f-e/cafes/29424353/articles/123?menuid=431"
        compact = alert("cafe", "하나요 히요리", banner="https://example.com/banner.jpg",
                        avatar="https://example.com/avatar.jpg", title="공지", body="본문",
                        images=["https://example.com/image.jpg"], url=url, schedule_events=[])
        legacy = copy.deepcopy(compact)
        parts, i = sync._cafe_parts(compact["components"], url)
        self.assertTrue(parts[i]["content"].startswith("**🟢 NAVER CAFE**\n## ["))
        self.assertEqual(parts[sync._cafe_body_index(parts, i)]["content"], "본문")
        self.assertEqual(len(parts), 10)
        self.assertEqual(parts[1]["type"], 14)
        old = legacy["components"][-1]["components"]
        old.pop(1)
        old[i-1]["content"] = "**🟢 NAVER CAFE**"
        old.insert(i, {"type":10,"content":"## [공지]("+url+")"})
        p, j = sync._cafe_parts(legacy["components"], url)
        title = sync._cafe_title_line(parts[i]["content"])
        self.assertEqual(sync._cafe_title_line(p[j]["content"]), title)
        self.assertEqual(sync._cafe_title_in_layout(p[j]["content"], title), title)
        self.assertEqual(sync._cafe_title_in_layout(parts[i]["content"], title), parts[i]["content"])
        for payload in (compact, legacy):
            payload.update(webhook_id="111", channel_id="222")
            self.assertTrue(dedup._receipt_matches(payload, dedup._official_source("cafe:431:123"), "111", "222"))
            self.assertFalse(dedup._receipt_matches(payload, dedup._official_source("cafe:431:124"), "111", "222"))

    def test_full_x_title_remains_exact_receipt_with_video_fallback(self):
        import discord_event_dedup as dedup
        url = "https://x.com/HanayoHiyori/status/12345"
        card = alert("x", "하나요 히요리", banner="https://example.com/banner.jpg",
                     avatar="https://example.com/avatar.jpg", title="공식 게시글", body="본문",
                     images=["https://example.com/image.jpg"], url=url)
        card.update(webhook_id="111",channel_id="222")
        parts = card["components"][-1]["components"]
        self.assertEqual(parts[1]["type"], 14)
        platform = next(p for p in parts if p.get("content","").startswith("**🔵 X**"))
        self.assertIn("\n## [", platform["content"])
        platform["content"] += "\n▶️ [원본 X 영상 보기]("+url+")"
        self.assertTrue(dedup._receipt_matches(card,dedup._official_source("x-original:hanayohiyori:12345"),"111","222"))
        self.assertFalse(dedup._receipt_matches(card,dedup._official_source("x-original:hanayohiyori:99999"),"111","222"))

    def test_repost_header_has_no_redundant_platform(self):
        from x_repost_notifier import _repost_display
        title, body, url, _, verified = _repost_display("hanayo", {
            "text":"RT @artist: 원문", "url":"https://x.com/artist/status/123"})
        self.assertEqual(title, "🔁 리트윗 · @artist")
        self.assertEqual(body, "원문")
        self.assertEqual(url, "https://x.com/artist/status/123")
        self.assertTrue(verified)

    def test_timestamp_is_not_an_editable_body(self):
        parts = [{"type":10,"content":"## [notice](https://example.com)"},
                 {"type":10,"content":"<t:1798606800:f>에 작성됨"}]
        self.assertIsNone(_cafe_body_index(parts, 0))

    def test_corrupt_candidate_is_skipped_without_deleting(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad, good = Path(tmp)/"bad.png", Path(tmp)/"good.png"
            bad.write_bytes(b"not an image")
            Image.new("RGB", (20,20), "red").save(good)
            with patch.object(random_media, "MEDIA_LAST", Path(tmp)/"last.json"), \
                 patch.object(random_media.random.SystemRandom, "choice", side_effect=lambda v:v[0]):
                result = random_media._choose_pool("hanayo","banner",[(bad,"bad"),(good,"good")])
            self.assertEqual(result, (good,"good"))
            self.assertTrue(bad.exists())

    def test_native_files_have_priority_and_hidden_banner_not_uploaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"art.png"
            Image.new("RGB",(20,20),"red").save(path)
            original = alert("cafe","하나요 히요리","https://example.com/banner",
                             avatar="https://example.com/avatar", title="제목",
                             schedule_events=[])
            selected = ("hanayo", {"profile":(path,"p"),"banner":(path,"b")})
            def prepared():
                import json
                return json.loads(json.dumps(original).replace("https://example.com/avatar","attachment://abyss_profile.png").replace("https://example.com/banner","attachment://abyss_banner.png"))
            for count in (0,1,8,9,10):
                payload=prepared()
                actual=_fit_optional_media(payload,original,selected,count,0)
                self.assertEqual(len(actual[1]) if actual else 0,min(2,10-count))
                if count==10:
                    self.assertIn("https://example.com/avatar",urls(payload))
                    self.assertIn("https://example.com/banner",urls(payload))
            payload=prepared()
            import json
            payload=json.loads(json.dumps(payload).replace("attachment://abyss_banner.png","https://example.com/fanart"))
            actual=_fit_optional_media(payload,original,selected,0,0)
            self.assertEqual(list(actual[1]),["profile"])
            self.assertIn("https://example.com/fanart",urls(payload))
            payload=prepared()
            self.assertIsNone(_fit_optional_media(payload,original,selected,0,7_500_000))

    def test_dashboard_reference_delay_and_info_route(self):
        html = (Path(__file__).resolve().parents[1]/"site"/"index.html").read_text(encoding="utf-8")
        self.assertIn('id="about" class="panel" hidden', html)
        self.assertIn("sections:['about']", html)
        self.assertIn('data-route="about"', html)
        self.assertIn("STELLIVE 공식 사이트가 아닙니다", html)
        self.assertIn("팬아트의 저작권은 각 창작자", html)
        self.assertIn("!reference(x.id)&&valid(x.q)&&x.q.samples>=10", html)
        self.assertIn("stale||reference(id)||!has||!p95||q.samples<10?'neutral'", html)
        self.assertIn("q.p95>120?'pending':'ok'", html)
        self.assertIn("#quality .quality-reference[hidden]{display:none}", html)

    def test_failed_detail_does_not_replay_an_older_cafe_revision(self):
        import notice_intelligence as notice
        import cafe_notifier as cafe
        from datetime import datetime
        from zoneinfo import ZoneInfo
        source = "https://cafe.naver.com/f-e/cafes/29424353/articles/999?menuid=431"
        date = "2026-12-30T14:00:00+09:00"
        article = {"id":"999","url":source,"title":"방송 공지","date":date}
        with tempfile.TemporaryDirectory() as tmp, \
            patch.object(notice,"SCHEDULE_FILE",Path(tmp)/"schedule.json"), \
            patch.object(cafe,"BOARDS",[{"group":"hanayo","menu_id":"431"}]), \
            patch.object(cafe,"get_articles",return_value=[article]), \
            patch.object(cafe,"article_detail",side_effect=ValueError("unavailable")), \
            patch.object(notice,"_saved_cafe_notice_body",return_value="오늘 오후 6시 방송해요"), \
            patch.object(notice,"reconcile_midnight_x_schedules",return_value=0), \
            patch.object(notice,"reconcile_cafe_message") as update:
            notice._remember_revision("hanayo", source,
                notice._notice_revision("hanayo",article["title"],"오늘 오후 8시 방송해요",date,source), [])
            with patch.object(notice,"record_schedule") as record:
                notice.reconcile_recent_cafe_schedules(datetime(2026,12,30,19,tzinfo=ZoneInfo("Asia/Seoul")))
            record.assert_not_called()
            update.assert_not_called()
