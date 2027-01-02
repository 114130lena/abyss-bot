import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from scripts.creator_home_summary import project, history, broadcast_activity, delivery_records
from scripts.creator_public_metrics import live_thumbnail, merge, CREATORS
from resilience import native_gallery_count
import discord_event_dedup as dedup
import community_dashboard as community

class MysticReportsTests(unittest.TestCase):
    def test_viewer_retention_without_extended_subscriber_history(self):
        now=int(datetime(2027,1,2,tzinfo=timezone.utc).timestamp())
        prior={"creators":{"hanayo":{"2026-08-01":{"average_7d":123,"subscribers":300,"followers":500},"2025-12-01":{"average_7d":123}}}}
        result=history(prior,{}, {}, {},now)["creators"]["hanayo"]
        self.assertEqual(result,{"2026-08-01":{"average_7d":123}})
    def test_approved_thumbnail_not_reused_when_closed(self):
        image="https://livecloud.pstatic.net/live/{type}.jpg"
        self.assertEqual(live_thumbnail(image),"https://livecloud.pstatic.net/live/720.jpg")
        self.assertIsNone(live_thumbnail("https://pstatic.net.evil.example/a"))
        t=1900000200
        def snap(status,stamp):
            return {"checked_at":stamp,"creators":{k:{"status":status,"thumbnail_url":image} for k in CREATORS}}
        before=merge({},snap("OPEN",t),t)
        after=merge(before,snap("CLOSED",t+60),t+60)
        self.assertIsNotNone(before["creators"]["hanayo"]["thumbnail_url"])
        self.assertIsNone(after["creators"]["hanayo"]["thumbnail_url"])
    def test_read_only_delivery_and_media_unknown(self):
        now=int(datetime(2027,1,2,tzinfo=timezone.utc).timestamp())
        stamp=datetime.fromtimestamp(now-10,timezone.utc).isoformat()
        payload={"cafe:431:123":{"at":stamp,"status":"sent","receipt":{"id":"999999999999999999","channel_id":"123","webhook_id":"456"},"media_check":{"expected":3,"received":2,"source_complete":True}},"chzzk-live:hanayo:abc":{"at":stamp,"status":"uncertain"}}
        result=delivery_records(payload,now)
        self.assertEqual(result["count"],2)
        self.assertNotIn("999999999999999999",json.dumps(result))
        self.assertTrue(result["rows"][0]["receipt"])
        self.assertEqual(result["rows"][0]["media"]["received"],2)
        self.assertEqual(result["rows"][1]["status"],"uncertain")
    def test_native_gallery_ignores_banner_and_missing_response_unknown(self):
        self.assertIsNone(native_gallery_count({}))
        body={"components":[{"type":17,"components":[{"type":12,"items":[{"description":"첨부 이미지","media":{"url":"https://example.test/a"}},{"description":"공식 채널 배너","media":{"url":"https://example.test/b"}}]}]}]}
        self.assertEqual(native_gallery_count(body),1)
        self.assertEqual(native_gallery_count({"components":[]}),0)
        with tempfile.TemporaryDirectory() as path, patch.object(dedup,"LEDGER",Path(path)/"ledger.json"),patch.object(dedup,"LOCK",Path(path)/"ledger.lock"):
            self.assertTrue(dedup.claim("cafe:431:123"))
            dedup.update("cafe:431:123","sent",media_check={"expected":3,"received":2,"source_complete":True})
            record=json.loads(dedup.LEDGER.read_text())["cafe:431:123"]
            self.assertEqual(record["media_check"]["received"],2)
            self.assertFalse(dedup.claim("cafe:431:123"))
    def test_session_bounds_and_viewer_samples(self):
        utc=datetime(2027,1,2,0,0,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as path,patch.object(community,"SESSIONS",Path(path)/"community_live_sessions.json"):
            channel="49d2c3cf8f0b2843d934ec15e82bb54c"
            initial={"status":"OPEN","live_id":"42","open_date":utc.isoformat(),"viewers":100,"title":"공개 제목"}
            community.record_transition(channel,{},initial,utc)
            community.record_transition(channel,initial,{**initial,"viewers":900},utc+timedelta(seconds=10))
            community.record_transition(channel,initial,{**initial,"viewers":300},utc+timedelta(minutes=5))
            community.record_transition(channel,initial,{"status":"CLOSE"},utc+timedelta(minutes=5,seconds=10))
            result=broadcast_activity(Path(path),int((utc+timedelta(minutes=6)).timestamp()))
            self.assertEqual(len(result["sessions"]),1)
            row=result["sessions"][0]
            self.assertEqual(row["viewers"],{"count":2,"avg":200,"peak":300})
            self.assertEqual((row["seconds_min"],row["seconds_max"]),(300,310))
            self.assertEqual(row["title"],"공개 제목")
            self.assertTrue(row["start_exact"])

if __name__=="__main__":unittest.main()
