"""Reposts have a short linked header, full original body and reliable link button."""
import unittest
from unittest.mock import patch
import x_repost_notifier as repost


class RepostDisplayTests(unittest.TestCase):
    def test_reported_duplicate_title_is_removed(self):
        body="#hiyoriart_\n웨딩덕삼 ~ /하핫모드"
        post={"text":"RT @Goth_lukuru: "+body,
              "rss_title":"RT @Goth_lukuru: #hiyoriart_ 웨딩덕삼 ~ /하핫모드",
              "source_link":"https://x.com/Goth_lukuru/status/2137114009681662060",
              "url":"https://x.com/HanayoHiyori/status/999","id":"999"}
        title, text, url, target, verified = repost._repost_display("hanayo",post)
        self.assertEqual(title,"🔁 X 리트윗 · @Goth_lukuru")
        self.assertEqual(text,body)
        self.assertEqual(url,post["source_link"])
        self.assertTrue(verified)

    def test_long_body_keeps_links_and_tags(self):
        body="드디어 완성했어!!!\n\nhttps://www.pixiv.net/artworks/153799793\n\n#_hinart #huyart #hiyoriart_ https://t.co/1Ks4A8SVrx"
        post={"text":"RT @gamtae0217: "+body,"rss_title":"RT @gamtae0217: "+body,
              "url":"https://x.com/gamtae0217/status/2137166096935645229","id":"999"}
        title,text,url,target,verified=repost._repost_display("hanayo",post)
        self.assertEqual(title,"🔁 X 리트윗 · @gamtae0217")
        self.assertEqual(text,body)
        self.assertEqual(url,post["url"])

    def test_original_link_preferred_over_creator_wrapper(self):
        post={"source_link":"https://nitter.example/HanayoHiyori/status/333",
              "url":"https://x.com/artist/status/123","text":"RT @artist: 원문"}
        title,body,url,target,verified=repost._repost_display("hanayo",post)
        self.assertEqual(url,"https://x.com/artist/status/123")
        self.assertEqual(target,("artist","123"))
        self.assertTrue(verified)

    def test_missing_original_does_not_invent_status_id(self):
        post={"url":"https://x.com/HanayoHiyori/status/123","text":"RT @artist: 원문"}
        title,body,url,target,verified=repost._repost_display("hanayo",post)
        self.assertFalse(verified)
        self.assertEqual(url,post["url"])
        self.assertEqual(body,"원문")
        self.assertEqual(repost._repost_display("hanayo",{"url":"https://evil.example/artist/status/123"})[2],"")

    def test_nested_original_rt_text_is_not_stripped(self):
        post={"source_link":"https://x.com/artist/status/123","text":"RT @someone: original quoted text"}
        self.assertEqual(repost._repost_display("hanayo",post)[1],post["text"])

    def test_notify_adds_button_and_preserves_photo_and_thread(self):
        post={"id":"88","text":"RT @artist: 원문","rss_title":"RT @artist: 원문",
              "source_link":"https://x.com/artist/status/123","url":"https://x.com/HanayoHiyori/status/88"}
        photo="https://pbs.twimg.com/media/art.jpg"
        with patch("x_post_media.resolve_media",return_value=([photo],"",False,True)), \
             patch.object(repost,"send_webhook") as send, \
             patch.object(repost,"get_banner",return_value=""), \
             patch.object(repost,"avatar",return_value=""), \
             patch.object(repost,"handle",return_value="@HanayoHiyori"), \
             patch("x_repost_delivery_ledger.reserve",return_value=True), \
             patch("x_repost_delivery_ledger.mark_sent"):
            repost.notify("hanayo",post,"https://discord.com/api/webhooks/123/test")
        webhook,payload=send.call_args.args
        parts=payload["components"][-1]["components"]
        rows=[p for p in parts if p["type"]==1]
        links=[b for row in rows for b in row["components"] if b.get("label")=="원문 보기"]
        self.assertEqual(links[0]["url"],post["source_link"])
        self.assertTrue(all(len(row["components"])<=5 for row in rows))
        self.assertIn(photo,str(parts))
        self.assertIn("thread_id=1566509366591627344",webhook)
        self.assertEqual(payload["allowed_mentions"],{"parse":[]})
        self.assertNotIn("RT @artist:",str(parts))
        self.assertEqual(sum(p.get("content","").count("원문") for p in parts),1)


if __name__=="__main__":
    unittest.main()
