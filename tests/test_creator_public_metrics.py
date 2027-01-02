import json
import unittest
from unittest.mock import patch
from scripts.creator_public_metrics import collect, CREATORS, merge, rank_list, subscriber_text, WINDOW, youtube_subscribers, profile_url

class MetricsTests(unittest.TestCase):
    def snapshot(self, t, state="OPEN", viewers=100, followers=123, youtube="구독자 1.2만명"):
        return {"checked_at":t,"ranking_size":20,"creators":{k:{"status":state,"viewers":viewers,"rank":1,"followers":followers,"youtube":youtube} for k in CREATORS}}
    def test_header_subscribers(self):
        obj={"header":{"pageHeaderRenderer":{"metadataRows":[{"metadataParts":[{"text":{"content":"@handle"}},{"text":{"content":"구독자 1.23만명"}}]}]}}}
        self.assertEqual(subscriber_text("var ytInitialData = "+json.dumps(obj)+";"),"구독자 1.23만명")
        self.assertIsNone(subscriber_text("var ytInitialData = "+json.dumps({"contents":obj})+";"))
    def test_youtube_data_api_and_handle_fallback(self):
        channel = CREATORS["hanayo"][1]
        with patch.dict("os.environ", {"YOUTUBE_DATA_API_KEY":"test-only"}), patch("scripts.creator_public_metrics.fetch",return_value=json.dumps({"items":[{"id":channel,"statistics":{"subscriberCount":"179000","hiddenSubscriberCount":False}}]})) as fetch:
            self.assertEqual(youtube_subscribers("hanayo",channel,True),"179,000 subscribers")
            self.assertIn("youtube/v3/channels",fetch.call_args.args[0])
        with patch.dict("os.environ", {"YOUTUBE_DATA_API_KEY":""}), patch("scripts.creator_public_metrics.fetch",return_value='var ytInitialData = {"header":{"subscriberCountText":{"simpleText":"179K subscribers"}}};') as fetch:
            self.assertEqual(youtube_subscribers("hanayo",channel,True),"179K subscribers")
            self.assertIn("@HanayoHiyori/about",fetch.call_args.args[0])
    def test_list_ties_and_invalid(self):
        data={"data":[{"channel":{"channelId":"a"},"concurrentUserCount":4},{"channelId":"b","concurrentUserCount":4},{"channelId":"c","concurrentUserCount":2}]}
        self.assertEqual(rank_list(data),{"size":3,"ranks":{"a":1,"b":1,"c":3}})
        data["data"].append(data["data"][0])
        self.assertEqual(rank_list(data),{})
    def test_history_no_offline_or_failed_sample(self):
        t=1900000200
        a=merge({},self.snapshot(t),t)
        b=merge(a,self.snapshot(t+600,viewers=200),t+600)
        c=merge(b,self.snapshot(t+1200,"CLOSED",0,None,None),t+1200)
        row=c["creators"]["hanayo"]
        self.assertEqual((row["average"],row["sample_count"],row["viewers"],row["rank"]),(150,2,None,None))
        self.assertEqual((row["followers"],row["followers_at"]),(123,t+600))
        d=merge(c,self.snapshot(t+WINDOW+1800,"UNKNOWN",None,None,None),t+WINDOW+1800)
        self.assertIsNone(d["creators"]["hanayo"]["average"])
    def test_profile_cdn_validation_and_last_known_value(self):
        url="https://nng-phinf.pstatic.net/creator/avatar.png?type=f120_120"
        self.assertEqual(profile_url(url),url)
        for invalid in ("https://pstatic.net.evil.example/avatar.png","http://nng-phinf.pstatic.net/avatar.png","https://pstatic.net@evil.example/a","https://nng-phinf.pstatic.net:444/a","javascript:alert(1)","https://nng-phinf.pstatic.net/a\n"):
            self.assertIsNone(profile_url(invalid))
        t=1900000200
        initial=self.snapshot(t)
        initial["creators"]["hanayo"]["profile_url"]=url
        a=merge({},initial,t)
        later=self.snapshot(t+600)
        later["creators"]["hanayo"]["profile_url"]="https://evil.example/image.png"
        b=merge(a,later,t+600)
        self.assertEqual(b["creators"]["hanayo"]["profile_url"],url)
        self.assertEqual(b["creators"]["hanayo"]["profile_url_at"],t)
        self.assertIsNone(b["creators"]["sakihane"]["profile_url"])

    def test_live_status_fallback_and_conflicting_closed(self):
        def lookup(url):
            if "/live-detail" in url:
                return {"status":"CLOSED"} if CREATORS["sakihane"][0] in url else {}
            if "/channels/" in url:
                return {"openLive":True,"followerCount":120}
            return {}
        with patch("scripts.creator_public_metrics.content",side_effect=lookup):
            snapshot=collect()
        self.assertEqual(snapshot["creators"]["hanayo"]["status"],"OPEN")
        self.assertEqual(snapshot["creators"]["sakihane"]["status"],"UNKNOWN")

    def test_chzzk_official_akamai_thumbnail_is_retained(self):
        from scripts.creator_public_metrics import live_thumbnail
        url="https://livecloud-thumb.akamaized.net/chzzk/livecloud/KR/stream/123/live/456/record/789/thumbnail/image_{type}.jpg"
        self.assertEqual(live_thumbnail(url),url.replace("{type}","720"))
        self.assertIsNone(profile_url(url))
        for invalid in ("https://livecloud-thumb.akamaized.net.evil.example/chzzk/image.jpg",
                        "https://livecloud-thumb.akamaized.net/other/image.jpg",
                        "http://livecloud-thumb.akamaized.net/chzzk/image.jpg",
                        "https://livecloud-thumb.akamaized.net:444/chzzk/image.jpg"):
            self.assertIsNone(live_thumbnail(invalid))
        snapshot=self.snapshot(1900000200)
        snapshot["creators"]["hanayo"]["thumbnail_url"]=url
        self.assertEqual(merge({},snapshot,1900000200)["creators"]["hanayo"]["thumbnail_url"],url.replace("{type}","720"))

    def test_live_image_falls_back_to_valid_default(self):
        def lookup(url):
            if "/live-detail" in url:
                return {"status":"OPEN","liveImageUrl":"https://invalid.example/a",
                        "defaultThumbnailImageUrl":"https://livecloud.pstatic.net/live/{type}.jpg"}
            return {}
        with patch("scripts.creator_public_metrics.content",side_effect=lookup):
            self.assertEqual(collect()["creators"]["hanayo"]["thumbnail_url"],
                             "https://livecloud.pstatic.net/live/720.jpg")

    def test_same_bucket_and_stale(self):
        t=1900000200
        a=merge({},self.snapshot(t),t)
        b=merge(a,self.snapshot(t+5,viewers=60),t+5)
        self.assertEqual(b["creators"]["hanayo"]["sample_count"],1)
        self.assertEqual(b["creators"]["hanayo"]["average"],60)
        with self.assertRaises(ValueError): merge(b,self.snapshot(t),t+3600)

if __name__=="__main__": unittest.main()
