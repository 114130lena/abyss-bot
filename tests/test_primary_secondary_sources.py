"""Only effective primary/delivery failures count as platform incidents."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import requests

class YouTubeRoutingTests(unittest.TestCase):
    def setUp(self):
        import youtube_notifier as yt
        self.yt=yt
        for field in ("_channel_failures","_channel_critical_failures","_channel_retry_at","_last_rss_attempt","_last_rss_success"):
            p=patch.object(yt,field,{})
            p.start(); self.addCleanup(p.stop)
        for field,value in (("_channel_delivery_failures",set()),("_last_effective",None)):
            p=patch.object(yt,field,value)
            p.start(); self.addCleanup(p.stop)

    def test_verified_primary_ignores_secondary_503_and_throttles(self):
        yt=self.yt
        with patch.object(yt,"_websub_ready",return_value=True), \
             patch.object(yt,"_fetch_uploads",side_effect=requests.HTTPError("503")) as fetch, \
             patch.object(yt,"warn_failure") as warn, patch("recovery_manager.observe") as obs:
            yt._check_youtube_channels(["a"])
            yt._check_youtube_channels(["a"])
        self.assertEqual(fetch.call_count,1)
        warn.assert_not_called()
        self.assertTrue(all(c.args==("youtube",True) and c.kwargs["route"]=="websub" for c in obs.call_args_list))

    @staticmethod
    def http503():
        response = requests.Response()
        response.status_code = 503
        return requests.HTTPError("upstream unavailable", response=response)

    def test_all_routes_unavailable_alerts_only_after_an_actual_failed_retry(self):
        yt=self.yt
        with patch.object(yt,"_websub_ready",return_value=False), \
             patch.object(yt,"_fetch_uploads",side_effect=self.http503()) as fetch, \
             patch.object(yt,"warn_failure") as warn, patch("recovery_manager.observe") as obs:
            yt._check_youtube_channels(["a"])
            yt._check_youtube_channels(["a"])
            warn.assert_not_called()
            self.assertEqual(fetch.call_count,1)
            obs.assert_called_once()
            self.assertEqual(obs.call_args.args,("youtube",False))
            self.assertEqual(obs.call_args.kwargs["reason"],"upstream")
            yt._channel_retry_at["a"]=0
            yt._check_youtube_channels(["a"])
            warn.assert_called_once()
            self.assertEqual(warn.call_args.args[:2],("YouTube a",2))
            self.assertEqual(warn.call_args.kwargs["phase"],"fetch")

    def test_retry_success_does_not_send_warning_and_resets_streak(self):
        yt=self.yt
        with patch.object(yt,"_websub_ready",return_value=False), \
             patch.object(yt,"_fetch_uploads",side_effect=[self.http503(),[],self.http503()]), \
             patch.object(yt,"_load_seen",return_value={"a":[]}), \
             patch.object(yt,"warn_failure") as warn, patch("recovery_manager.observe") as obs:
            yt._check_youtube_channels(["a"])
            yt._channel_retry_at["a"]=0
            yt._check_youtube_channels(["a"])
            self.assertEqual(obs.call_args.args,("youtube",True))
            self.assertNotIn("a",yt._channel_critical_failures)
            yt._check_youtube_channels(["a"])
            warn.assert_not_called()
            self.assertEqual(yt._channel_critical_failures["a"],1)

    def test_primary_recovery_during_backoff_resets_streak(self):
        yt=self.yt
        with patch.object(yt,"_websub_ready",return_value=False) as primary, \
             patch.object(yt,"_fetch_uploads",side_effect=self.http503()), \
             patch.object(yt,"warn_failure") as warn, patch("recovery_manager.observe") as obs:
            yt._check_youtube_channels(["a"])
            primary.return_value=True
            yt._check_youtube_channels(["a"])
            self.assertEqual(obs.call_args.args,("youtube",True))
            self.assertNotIn("a",yt._channel_critical_failures)
            primary.return_value=False
            yt._channel_retry_at["a"]=0
            yt._check_youtube_channels(["a"])
            warn.assert_not_called()

    def test_secondary_failures_do_not_count_as_critical_failures(self):
        yt=self.yt
        with patch.object(yt,"_websub_ready",return_value=True) as primary, \
             patch.object(yt,"_fetch_uploads",side_effect=self.http503()), \
             patch.object(yt,"warn_failure") as warn, patch("recovery_manager.observe"):
            for _ in range(3):
                yt._channel_retry_at["a"]=0
                yt._last_rss_attempt["a"]=-1e9
                yt._check_youtube_channels(["a"])
            primary.return_value=False
            yt._channel_retry_at["a"]=0
            yt._check_youtube_channels(["a"])
            warn.assert_not_called()
            self.assertEqual(yt._channel_critical_failures["a"],1)

    def test_rss_delivery_failure_must_not_be_hidden(self):
        yt=self.yt
        video={"id":"new"}
        with patch.object(yt,"_websub_ready",return_value=True), \
             patch.object(yt,"_fetch_uploads",return_value=[video]), \
             patch.object(yt,"_load_seen",return_value={"a":[]}), \
             patch.object(yt,"_notify",side_effect=RuntimeError("Discord failed")), \
             patch.object(yt,"warn_failure") as warn, patch("recovery_manager.observe") as obs:
            yt._check_youtube_channels(["a"])
            warn.assert_not_called()
            self.assertEqual(obs.call_args.args,("youtube",False))
            yt._channel_retry_at["a"]=0
            yt._check_youtube_channels(["a"])
            warn.assert_called_once()
            self.assertEqual(warn.call_args.kwargs["phase"],"delivery")
            self.assertEqual(obs.call_args.args,("youtube",False))

    def test_alert_phase_labels_are_distinct(self):
        from resilience import _error_operation, _error_reason
        self.assertIn("RSS 영상 수집",_error_operation("YouTube a","fetch"))
        self.assertIn("영상 알림 처리",_error_operation("YouTube a","delivery"))
        self.assertIn("HTTP 503",_error_reason(self.http503()))

    def test_subscription_request_not_enough_and_expiry(self):
        import youtube_websub as ws
        thread=Mock();thread.is_alive.return_value=True
        with patch.object(ws,"_SERVER_THREAD",thread),patch.object(ws,"_PUSH_FAILED",False),\
             patch.object(ws,"_PENDING",{}),patch.object(ws,"_LEASES",{}),\
             patch.object(ws.time,"monotonic",return_value=100):
            ws._mark_lease("a","subscribe",300)
            self.assertFalse(ws.primary_ready("a"))
            ws._PENDING["a"]=200
            ws._mark_lease("a","subscribe",300)
            self.assertTrue(ws.primary_ready("a"))
            ws._mark_push(False)
            self.assertFalse(ws.primary_ready("a"))
            ws._mark_push(True)
            ws._mark_lease("a","unsubscribe",0)
            self.assertFalse(ws.primary_ready("a"))

    def test_uninitialized_channel_requires_rss(self):
        yt=self.yt
        with patch("youtube_websub.primary_ready",return_value=True),patch.object(yt,"_load_seen",return_value={}):
            self.assertFalse(yt._websub_ready("a"))

class XRoutingTests(unittest.TestCase):
    def test_healthy_primary_skips_frequent_optional_network_calls(self):
        import twitter_notifier as h
        import twitter_huya_notifier as u
        for mod in (h,u):
            with self.subTest(mod=mod.__name__),patch("x_fx_feed.fetch_bluebird_events",return_value=[]),\
                 patch("x_fx_feed.bluebird_primary_health",return_value=True),\
                 patch.object(mod,"_last_backup_sweep",100),patch.object(mod.time,"monotonic",return_value=101),\
                 patch.object(mod,"_fetch_posts") as fetch,patch("x_fx_feed.fetch_creator_originals") as fx:
                self.assertEqual(mod._fetch_merged_posts(),[])
                fetch.assert_not_called(); fx.assert_not_called()

    def test_account_failure_does_not_use_fresh_file_as_primary_proof(self):
        import x_fx_feed as x
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"bridge.json"
            path.write_text(json.dumps({"version":1,"updated_at":100,
              "health":{"hanayohiyori":{"status":"failed","last_success":99}}}))
            with patch.object(x,"BLUEBIRD_BRIDGE_PATH",path):
                self.assertFalse(x.bluebird_primary_health("HanayoHiyori",100))
                data=json.loads(path.read_text());data["health"]["hanayohiyori"]["status"]="normal"
                path.write_text(json.dumps(data))
                self.assertTrue(x.bluebird_primary_health("HanayoHiyori",100))
                self.assertFalse(x.bluebird_primary_health("HanayoHiyori",1000))

class OptionalHealthTests(unittest.TestCase):
    def test_disabled_clip_and_responding_empty_fanart_are_not_incidents(self):
        import health_monitor
        report={"clip":{"configured":True,"enabled":False,"state_exists":False},
                "fanart":{"global_search_age_hours":0.5,"global_sources":{
                 "hanayo":{"status":"source_responding"},"sakihane":{"status":"source_responding"}}}}
        with patch.dict("os.environ",{"FANART_FX_SEARCH_ENABLED":"1","SERVER_BANNER_ENABLED":"0"}):
            warnings=health_monitor.health_warnings(report)
        self.assertNotIn("clip_collection",warnings)
        self.assertNotIn("fanart_hashtag_search",warnings)

