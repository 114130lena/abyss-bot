"""Offline low-risk maintenance checks."""
import hashlib
import tempfile
import unittest
import sys
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch,Mock
import resource_guard
import fanart_candidate_cache as fanart
import x_repost_notifier as repost

class MaintenanceTests(unittest.TestCase):
    def test_cpu_pressure_retains_observed_services_not_guessed_cause(self):
        old=[{"at":1,"cpu":95,"service_cpu":{}}]
        rows=resource_guard.cpu_pressure_evidence(old,{"at":700000,"cpu":90},
            {"bot":{"cpu":50},"containers":{"cpu":None},"arbitrary":{"cpu":90}})
        self.assertEqual(rows,[{"at":700000,"cpu":90,"service_cpu":{"bot":50},"status":"observed"}])
        self.assertEqual(resource_guard.cpu_pressure_evidence(rows,{"at":700060,"cpu":10},{}),rows)

    def test_new_artist_cache_requires_each_exact_url_and_digest(self):
        urls=["https://pbs.twimg.com/media/one.jpg","https://pbs.twimg.com/media/two.jpg"]
        with tempfile.TemporaryDirectory() as tmp, patch.object(fanart,"BASE",Path(tmp)):
            root=Path(tmp)/"fanart_candidates"/"hanayo"
            root.mkdir(parents=True)
            body=b"verified cached encoded image"
            name=hashlib.sha256(body).hexdigest()+".jpg"
            (root/name).write_bytes(body)
            relative="fanart_candidates/hanayo/"+name
            item={"group":"hanayo","image_urls":urls}
            partial=fanart._new_artist_evidence(item,{urls[0]:relative})
            self.assertEqual(partial,{"expected":2,"verified":1,"content_verified":False})
            full=fanart._new_artist_evidence(item,{urls[0]:relative,urls[1]:relative})
            self.assertTrue(full["content_verified"])
            (root/name).write_bytes(b"corrupt")
            self.assertFalse(fanart._new_artist_evidence(item,{urls[0]:relative,urls[1]:relative})["content_verified"])
            self.assertFalse(fanart._verified_cache_path("../secret","hanayo"))

    def test_bluebird_historical_partial_cache_backfills_missing_mapping(self):
        urls=["https://pbs.twimg.com/media/a.jpg","https://pbs.twimg.com/media/b.jpg"]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            directory=root/"fanart_candidates"/"hanayo"
            directory.mkdir(parents=True)
            first=b"first"
            filename=hashlib.sha256(first).hexdigest()+".jpg"
            (directory/filename).write_bytes(first)
            relative="fanart_candidates/hanayo/"+filename
            row={"group":"hanayo","source":"bluebird_hashtag_search","image_urls":urls,
                 "cached_files":[relative],"cached_media":{urls[0]:relative}}
            queue={"hanayo:1":row}
            second=b"second"
            with patch.object(fanart,"BASE",root), patch.object(fanart,"read",return_value=queue), \
                 patch.object(fanart,"write") as write, \
                 patch.object(fanart,"retrieve",return_value=(second,hashlib.sha256(second).hexdigest())) as fetch, \
                 patch.dict(sys.modules,{"fanart_weekly_cleanup":SimpleNamespace(disk_percent=lambda _:20,PRESSURE_PERCENT=95),
                     "archive_gallery":SimpleNamespace(post_key=lambda _:None)}):
                fanart._run_locked(Mock(),set(),set())
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(fetch.call_args.args[1],urls[1])
            self.assertTrue(row["cache_evidence"]["content_verified"])
            self.assertEqual((directory/filename).read_bytes(),first)
            write.assert_called_once()

    def test_repost_clock_prefers_authenticated_epoch_and_rejects_invalid_source_time(self):
        detected = 1798311600
        source = {"source": "bluebird-twscraper", "created_at": 1798308000,
                  "pub_date": "invalid"}
        self.assertEqual(repost._repost_clock(source, detected),
                         ("1798308000", "리트윗", "1798308000"))
        for fields in ({"created_at": detected + 1000, "pub_date": "invalid"},
                       {"created_at": None, "pub_date": "2026-12-27"},
                       {"source": "legacy", "created_at": 1798308000},
                       {"source": "bluebird-twscraper", "created_at": None, "pub_date": "invalid"}):
            with self.subTest(fields=fields):
                self.assertEqual(repost._repost_clock(dict(source, **fields), detected),
                                 (str(detected), "리트윗 감지", ""))

    def test_repost_canonical_clock_only_for_bluebird(self):
        post={"id":"88","text":"RT @artist: 원문","source_link":"https://x.com/artist/status/123",
              "url":"https://x.com/HanayoHiyori/status/88","pub_date":"2026-12-27T03:00:00+09:00"}
        for provider,label in (("bluebird-twscraper","<t:1798308000:f>에 리트윗됨"),
                               ("legacy","<t:1798311600:f>에 리트윗 감지됨")):
            with patch.object(repost.time,"time",return_value=1798311600), \
                 patch("x_post_media.resolve_media",return_value=([],"",False,True)), \
                 patch.object(repost,"send_webhook") as send, \
                 patch.object(repost,"get_banner",return_value=""), \
                 patch.object(repost,"avatar",return_value=""), \
                 patch.object(repost,"handle",return_value="@HanayoHiyori"), \
                 patch("x_repost_delivery_ledger.reserve",return_value=True), \
                 patch("x_repost_delivery_ledger.mark_sent"):
                repost.notify("hanayo",dict(post,source=provider),"https://discord.com/api/webhooks/123/test")
            payload=send.call_args.args[1]
            parts=payload["components"][-1]["components"]
            self.assertIn(label,str(parts))
            if provider=="legacy":
                self.assertNotIn("<t:1798308000:f>에 리트윗됨",str(parts))

if __name__ == "__main__":
    unittest.main()
