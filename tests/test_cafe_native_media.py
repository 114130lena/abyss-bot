"""Offline Cafe media regression: no network and no Discord writes."""
import io
import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch, Mock
from PIL import Image
import cafe_notifier
import discord_v2
import discord_message_sync
import resilience

IMAGE = "https://cafefiles.pstatic.net/photo.gif"
VIDEO = "https://video.pstatic.net/clip.mp4"
BANNER = "https://cafefiles.pstatic.net/banner.jpg"


def gif():
    out = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(out, "GIF", save_all=True,
        append_images=[Image.new("RGB", (4, 4), "blue")], duration=100, loop=0)
    return out.getvalue()


def response(raw, mime="image/gif", status=200):
    res = Mock(status_code=status, headers={"Content-Type": mime, "Content-Length": str(len(raw))})
    res.__enter__ = Mock(return_value=res)
    res.__exit__ = Mock(return_value=False)
    res.iter_content.return_value = [raw]
    return res


def card(urls):
    return discord_v2.alert("cafe", "creator", BANNER, title="Test",
            url="https://cafe.naver.com/test", images=urls, schedule_events=[])


def galleries(payload):
    return [p for box in payload["components"] for p in box.get("components",[]) if p.get("type")==12]


class CafeNativeMediaTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cache=patch.object(resilience,"BASE_DIR",Path(temp.name))
        cache.start()
        self.addCleanup(cache.stop)

    def test_parse_original_gif_video_and_lazy_fallback(self):
        parser = cafe_notifier._CafeHtmlParser()
        parser.feed('<img src="https://example.com/thumb.jpg" data-original="'+IMAGE+'">'
                    '<img data-original="data:image/gif,invalid" data-src="https://example.com/2.png">'
                    '<video><source src="'+VIDEO+'"></video>')
        self.assertEqual(parser.media, [IMAGE,"https://example.com/2.png",VIDEO])
        self.assertTrue(parser.has_video)
        self.assertEqual(len(parser.images), 2)

    def test_video_player_without_direct_source(self):
        parser = cafe_notifier._CafeHtmlParser()
        parser.feed('<div class="se-module-video"><iframe src="https://serviceapi.nmv.naver.com/player"></iframe></div>')
        self.assertTrue(parser.has_video)
        self.assertEqual(parser.media, [])

    def test_detail_keeps_media_order_and_fallback(self):
        res = Mock()
        res.json.return_value = {"result":{"article":{"contentHtml":'<p>본문</p><video src="'+VIDEO+'"></video><img src="'+IMAGE+'">'}}}
        article = {"id":"1", "summary":"preview", "images":[]}
        with patch.object(cafe_notifier,"_request_session",return_value=Mock(get=Mock(return_value=res))) as session:
            body, media = cafe_notifier.article_detail(article)
        self.assertIn("/cafe-articleapi/v4/cafes/", session.return_value.get.call_args.args[0])
        self.assertEqual(body, "본문")
        self.assertEqual(media, [VIDEO,IMAGE])
        self.assertTrue(article["_cafe_has_video"])

    def test_transient_detail_error_retries_before_using_preview(self):
        bad = Mock(status_code=503)
        good = Mock(status_code=200)
        good.json.return_value = {"result": {"article": {
            "contentHtml": '<p>본문</p><img src="' + IMAGE + '">'
        }}}
        session = Mock(get=Mock(side_effect=[bad, good]))
        article = {"id": "1", "summary": "preview", "images": []}
        with patch.object(cafe_notifier, "_request_session", return_value=session):
            body, media = cafe_notifier.article_detail(article)
        self.assertEqual((body, media), ("본문", [IMAGE]))
        self.assertTrue(article["_cafe_media_known"])
        self.assertEqual(session.get.call_count, 2)

    def test_board_represent_image_survives_detail_api_failure(self):
        listing = Mock()
        listing.json.return_value = {"result": {"articleList": [
            {"item": {"articleId": 1188345, "subject": "그림",
                      "representImage": IMAGE, "representImageType": "I",
                      "hasImage": True, "summary": "본문"}},
            {"item": {"articleId": 1188346, "subject": "공지", "hasImage": False}},
        ]}}
        detail = Mock()
        detail.raise_for_status.side_effect = cafe_notifier.requests.HTTPError("500")
        session = Mock(get=Mock(side_effect=[listing, detail]))
        with patch.object(cafe_notifier, "_request_session", return_value=session):
            articles = cafe_notifier.get_articles("431")
            body, media = cafe_notifier.article_detail(articles[0])
        self.assertEqual(articles[1]["images"], [])
        self.assertEqual((body, media), ("본문", [IMAGE]))
        self.assertFalse(articles[0]["_cafe_media_known"])

    def test_gallery_caps_cafe_and_x_independently(self):
        urls = ["https://example.com/%d.jpg"%i for i in range(12)]
        self.assertEqual(len(galleries(card(urls))[0]["items"]),10)
        x = discord_v2.alert("x","creator",images=urls,title="test")
        self.assertEqual(len(galleries(x)[0]["items"]),4)

    def test_gif_bytes_are_preserved_and_banner_not_downloaded(self):
        data = gif()
        payload = card([IMAGE])
        with patch.object(resilience.requests,"get",return_value=response(data)) as get:
            files = resilience._collect_cafe_media_attachments(payload)
        self.assertEqual(files,[("abyss_cafe_original_0.gif",data,"image/gif")])
        self.assertEqual(Image.open(io.BytesIO(files[0][1])).n_frames,2)
        self.assertEqual(get.call_count,1)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(galleries(payload)[0]["items"][0]["media"]["url"],"attachment://abyss_cafe_original_0.gif")
        self.assertEqual(galleries(payload)[-1]["items"][0]["media"]["url"],BANNER)

    def test_multiple_images_download_concurrently_in_gallery_order(self):
        import threading
        urls = [IMAGE + "?index=" + str(i) for i in range(4)]
        barrier = threading.Barrier(4)
        raws = {url: gif() + bytes([i]) for i, url in enumerate(urls)}
        def download(source, maximum, deadline):
            barrier.wait(timeout=3)
            return raws[source], (".gif", "image/gif")
        payload = card(urls)
        with patch.object(resilience, "_download_cafe_media", side_effect=download), \
             patch.object(resilience, "_preserve_original_media"):
            files = resilience._collect_cafe_media_attachments(payload)
        self.assertEqual([file[1] for file in files], [raws[url] for url in urls])
        self.assertEqual([item["media"]["url"] for item in galleries(payload)[0]["items"]],
                         ["attachment://abyss_cafe_original_" + str(i) + ".gif" for i in range(4)])

    def test_parallel_batch_still_enforces_total_upload_limit(self):
        payload = card([IMAGE, IMAGE + "?second"])
        raw = b"x" * 4_000_000
        with patch.object(resilience, "_download_cafe_media", return_value=(raw, (".gif", "image/gif"))), \
             patch.object(resilience, "_preserve_original_media"):
            files = resilience._collect_cafe_media_attachments(payload)
        self.assertEqual(len(files), 1)
        self.assertEqual(len(galleries(payload)[0]["items"]), 1)
        self.assertIn("게시글 원문에서 확인", str(payload))

    def test_mp4_header_and_correction_preservation(self):
        # Minimal container signature for the format guard, not a playable clip.
        data = b"\x00\x00\x00\x18ftypisom" + b"\x00"*16
        payload=card([VIDEO])
        with patch.object(resilience.requests,"get",return_value=response(data,"video/mp4")):
            files=resilience._collect_cafe_media_attachments(payload)
        self.assertEqual(files,[("abyss_cafe_original_0.mp4",data,"video/mp4")])
        cdn="https://cdn.discordapp.com/attachments/1/2/video.mp4"
        actual=discord_message_sync._read_cafe_image(cdn,Mock(return_value=response(data,"video/mp4")))
        self.assertEqual(actual,(data,("mp4","video/mp4")))
        with self.assertRaises(ValueError):
            resilience._cafe_media_kind(b"not a video","video/mp4")

    def test_failed_download_keeps_notification_and_original_link(self):
        payload=card([IMAGE])
        with patch.object(resilience.requests,"get",return_value=response(b"bad",status=403)):
            self.assertEqual(resilience._collect_cafe_media_attachments(payload),[])
        self.assertEqual(len(galleries(payload)),1)
        self.assertIn("게시글 원문에서 확인",str(payload))
        self.assertIn("https://cafe.naver.com/test",str(payload))

    def test_external_and_lookalike_hosts_are_never_downloaded(self):
        payload=card(["https://pstatic.net.evil.example/photo.gif","https://127.0.0.1/a.jpg"])
        with patch.object(resilience.requests,"get") as get:
            self.assertEqual(resilience._collect_cafe_media_attachments(payload),[])
        get.assert_not_called()

    def test_transport_posts_original_gif_as_multipart(self):
        raw=gif()
        payload=card([IMAGE])
        payload["_abyss_source_platform"]="cafe"
        posted=[]
        def post(url, **kwargs):
            self.assertNotIn("json",kwargs)
            data=json.loads(kwargs["data"]["payload_json"])
            self.assertNotIn("_abyss_source_platform",data)
            name, stream, mime=kwargs["files"]["files[0]"]
            self.assertEqual((name,stream.read(),mime),("abyss_cafe_original_0.gif",raw,"image/gif"))
            self.assertIn("attachment://"+name,str(data))
            posted.append(data)
            result=Mock(status_code=200)
            result.json.return_value={"id":"1","channel_id":"2","webhook_id":"3"}
            return result
        with patch.object(resilience.requests,"get",return_value=response(raw)), \
             patch.object(resilience.requests,"post",side_effect=post), \
             patch.dict("os.environ",{"ABYSS_RANDOM_MEDIA":"0","ABYSS_NOTIFICATION_FANART":"0"}), \
             patch("delivery_latency.record_stages"), patch("delivery_latency.record_transport"):
            result=resilience._send_webhook_transport("https://discord.com/api/webhooks/1/test",payload)
        self.assertEqual(result["id"],"1")
        self.assertEqual(len(posted),1)

    def test_deleted_cafe_image_is_recovered_from_exact_cache(self):
        data=gif()
        with patch.object(resilience.requests,"get",return_value=response(data)):
            self.assertEqual(len(resilience._collect_cafe_media_attachments(card([IMAGE]))),1)
        with patch.object(resilience.requests,"get",return_value=response(b"",status=404)):
            restored=resilience._collect_cafe_media_attachments(card([IMAGE]))
            unrelated=resilience._collect_cafe_media_attachments(card([IMAGE+"?different=1"]))
        self.assertEqual(restored[0][1],data)
        self.assertEqual(unrelated,[])

    def test_schedule_and_body_have_visible_gap(self):
        events=[{"kind":"🌙 휴방 안내","date":"2026-12-28","status":"break"},
                {"kind":"🌙 휴방 안내","date":"2026-12-29","status":"scheduled","time_note":"시간 미정"}]
        payload=discord_v2.alert("cafe","creator",title="공지",body="하요링!!",schedule_events=events)
        body=next(p["content"] for p in payload["components"][-1]["components"]
                  if p.get("type")==10 and "하요링!!" in p.get("content",""))
        self.assertIn("12/29 · 시간 미정 · 방송 예정\n\n하요링!!",body)
        self.assertNotIn("\u200b",body)
        self.assertNotIn("\n\n\n",body)
        self.assertIn("12/28 · 휴방\n\n-# 12/29",body)

    def test_written_timestamp_uses_native_discord_format(self):
        expected = "<t:1761897600:f>에 작성됨"
        for platform in ("cafe", "x"):
            for source in (1761897600, 1761897600000, "2025-10-31T08:00:00Z", "2025-10-31T17:00:00+09:00", "Fri, 31 Oct 2025 08:00:00 GMT"):
                payload = discord_v2.alert(platform, "creator", title="공지", date=source, schedule_events=[])
                self.assertIn(expected, [p.get("content") for p in payload["components"][-1]["components"]])

    def test_missing_or_date_only_written_time_not_invented(self):
        for source in ("", "2026-12-29", "invalid"):
            payload = discord_v2.alert("cafe", "creator", title="공지", date=source, schedule_events=[])
            self.assertIn("작성 시간 정보 없음", [p.get("content") for p in payload["components"][-1]["components"]])

    def test_oversize_and_retry(self):
        payload=card([IMAGE])
        oversized=response(gif())
        oversized.headers["Content-Length"]="8000000"
        with patch.object(resilience.requests,"get",return_value=oversized):
            self.assertEqual(resilience._collect_cafe_media_attachments(payload),[])
        payload=card([IMAGE])
        with patch.object(resilience.requests,"get",side_effect=[response(b"",status=503),response(gif())]) as get:
            self.assertEqual(len(resilience._collect_cafe_media_attachments(payload)),1)
            self.assertEqual(get.call_count,2)


if __name__ == "__main__":
    unittest.main()
