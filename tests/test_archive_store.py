import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
import archive_store as a
import resource_guard as r

class ArchiveTests(unittest.TestCase):
    def test_import_idempotent_and_preserve_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            media=root/'creator_media'
            media.mkdir()
            (media/'sample.jpg').write_bytes(b'original')
            source=root/'notice_schedule_state.json'
            source.write_text(json.dumps({'hanayo:2026-12-02:unspecified':{'status':'scheduled'}}))
            original=source.read_bytes()
            a.import_state(root)
            a.import_state(root)
            with closing(a.connect(root)) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertEqual(db.execute('SELECT count(*) FROM records').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM images').fetchone()[0],1)
            self.assertEqual(source.read_bytes(),original)
            self.assertEqual((media/'sample.jpg').read_bytes(),b'original')
    def test_unchanged_images_are_not_rewritten_and_missing_are_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            media=root/'creator_media'
            media.mkdir()
            path=media/'sample.jpg'
            path.write_bytes(b'original')
            a.import_state(root)
            with closing(a.connect(root)) as db, db:
                db.execute("CREATE TABLE changes (n INTEGER)")
                db.execute("CREATE TRIGGER image_updates AFTER UPDATE ON images BEGIN INSERT INTO changes VALUES(1); END")
            a.import_state(root)
            with closing(a.connect(root)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM changes").fetchone()[0],0)
            path.write_bytes(b'changed content')
            a.import_state(root)
            path.unlink()
            a.import_state(root)
            with closing(a.connect(root)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM changes").fetchone()[0],2)
                self.assertEqual(db.execute("SELECT available FROM images").fetchone()[0],0)

    def test_service_usage_and_optional_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cg=root/'system.slice'/'chzzk-bot.service'
            cg.mkdir(parents=True)
            (cg/'cpu.stat').write_text('usage_usec 1000000\n')
            (cg/'memory.current').write_text('1048576')
            first,counters=r.service_usage(root,now=1)
            self.assertEqual(first['bot'],{'cpu':None,'memory_bytes':1048576})
            (cg/'cpu.stat').write_text('usage_usec 1500000\n')
            with patch.object(r.os,'cpu_count',return_value=1):
                second,_=r.service_usage(root,counters,now=2)
            self.assertEqual(second['bot']['cpu'],50)
            with r.optional_slot(root) as acquired:
                self.assertTrue(acquired)
                with r.optional_slot(root) as second:
                    self.assertFalse(second)
            with r.optional_slot(root) as acquired:
                self.assertTrue(acquired)

    def test_gallery_cache_reuse_and_pressure_release(self):
        import archive_gallery as g
        with tempfile.TemporaryDirectory() as tmp, patch.object(g,'_CATALOG_CACHE',None), patch.object(g,'post_catalog',return_value={}) as build:
            with patch.object(r,'memory_pressure',return_value=50):
                g.gallery_catalog(tmp)
                g.gallery_catalog(tmp)
                self.assertEqual(build.call_count,1)
            with patch.object(r,'memory_pressure',return_value=80):
                g.gallery_catalog(tmp)
                self.assertIsNone(g._CATALOG_CACHE)
                self.assertEqual(build.call_count,2)

    def test_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            for v in (1,2,3,100):
                a.quality('cafe','source_lag',v,tmp)
            result=a.quality_summary(tmp)[0]
            self.assertEqual(result['samples'],4)
            self.assertEqual(result['p95'],100)
            self.assertEqual(result['p99'],100)
    def test_resource_limits(self):
        from types import SimpleNamespace
        gib=1024**3
        with patch.object(r,'defer_optional',return_value=False),patch.object(r.shutil,'disk_usage',return_value=SimpleNamespace(total=20*gib,used=5*gib,free=15*gib)):
            with patch.object(r,'memory_pressure',return_value=90),patch.object(r,'cpu_pressure',return_value=10):
                self.assertFalse(r.allow_background())
            with patch.object(r,'memory_pressure',return_value=30),patch.object(r,'cpu_pressure',return_value=90):
                self.assertFalse(r.allow_background())
            with patch.object(r,'memory_pressure',return_value=30),patch.object(r,'cpu_pressure',return_value=10):
                self.assertTrue(r.allow_background())
        with patch.object(r,'defer_optional',return_value=False),patch.object(r.shutil,'disk_usage',return_value=SimpleNamespace(total=20*gib,used=19*gib,free=512*1024**2)):
            self.assertFalse(r.allow_background())
        with patch.object(r,'defer_optional',return_value=True):
            self.assertFalse(r.allow_background())
    def test_public_summary_excludes_private_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            a.put_record('replay','1',{'title':'test','private_path':'secret'},tmp)
            self.assertNotIn('secret',json.dumps(a.public_summary(tmp)))

    def test_gallery_paths_and_search(self):
        from archive_gallery import image_path, images, gallery
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            media=root/'creator_media'
            (media/'hanayo').mkdir(parents=True)
            (media/'hanayo'/'sample.jpg').write_bytes(b'original')
            (root/'outside.jpg').write_bytes(b'private')
            a.import_state(root)
            self.assertIsNone(image_path(root,'../outside.jpg'))
            self.assertIsNone(image_path(root,str(root/'outside.jpg')))
            self.assertEqual(image_path(root,'hanayo/sample.jpg'),media/'hanayo'/'sample.jpg')
            self.assertEqual(images(root,'sample',0,'hanayo')[1],1)
            self.assertEqual(images(root,'sample',0,'sakihane')[1],0)
            self.assertIn('&lt;script&gt;',gallery(root,'<script>'))

    def test_replay_refresh_both_groups_without_notifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch('chzzk_replay_notifier.fetch_replays',side_effect=lambda ch:[{'id':ch,'title':'live'}]),patch('chzzk_replay_notifier.notify') as send:
                a.refresh_replays(tmp)
                send.assert_not_called()
            self.assertEqual({v['group'] for v in a.public_summary(tmp)['replays']},{'hanayo','sakihane'})

    def test_personal_favorites_are_isolated_and_legacy_preserved(self):
        import secrets
        from archive_gallery import favorite_db, favorite_keys, set_favorite
        with tempfile.TemporaryDirectory() as tmp:
            first, second = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with closing(favorite_db(tmp)) as db, db:
                db.execute("INSERT INTO favorites VALUES (?,?)", ("legacy", 1))
            media=Path(tmp)/"creator_media"
            media.mkdir()
            (media/"test.jpg").write_bytes(b"test")
            with patch("archive_gallery.post_catalog", return_value={"post": {"paths":["test.jpg"]}}):
                self.assertTrue(set_favorite(tmp, "post", True, first))
                self.assertIn("post", favorite_keys(tmp, first))
                self.assertEqual(favorite_keys(tmp, second), {})
                self.assertTrue(set_favorite(tmp, "post", True, second))
                self.assertTrue(set_favorite(tmp, "post", False, first))
                self.assertIn("post", favorite_keys(tmp, second))
                self.assertEqual(favorite_keys(tmp, first), {})
                self.assertFalse(set_favorite(tmp, "post", True, ""))
            with closing(favorite_db(tmp)) as db:
                self.assertEqual(db.execute("SELECT post_key FROM favorites").fetchone()[0], "legacy")
                self.assertNotEqual(db.execute("SELECT owner FROM personal_favorites").fetchone()[0], second)

    def test_replay_archive_not_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            with closing(a.connect(tmp)) as db, db:
                db.executemany("INSERT INTO records VALUES (?,?,?,?)", [("replay",str(i),json.dumps({"id":str(i)}),"now") for i in range(501)])
            self.assertEqual(len(a.public_summary(tmp)["replays"]),501)

    def test_unchanged_replay_does_not_rewrite_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            a.put_record("replay","1",{"title":"same"},tmp)
            with closing(a.connect(tmp)) as db, db:
                db.execute("UPDATE records SET updated_at='original'")
            a.put_record("replay","1",{"title":"same"},tmp)
            with closing(a.connect(tmp)) as db:
                self.assertEqual(db.execute("SELECT updated_at FROM records").fetchone()[0],"original")

    def test_quality_multiple_groups_and_ties(self):
        with tempfile.TemporaryDirectory() as tmp:
            for v in (1,1,2,3,100):
                a.quality("cafe","source_lag",v,tmp)
            a.quality("x","transport",9,tmp)
            rows={(x["platform"],x["metric"]):x for x in a.quality_summary(tmp)}
            self.assertEqual(rows["cafe","source_lag"]["p50"],2)
            self.assertEqual(rows["cafe","source_lag"]["p99"],100)
            self.assertEqual(rows["x","transport"]["p95"],9)

    def test_candidate_download_streamed_and_pixel_limit(self):
        import io
        from PIL import Image
        from unittest.mock import MagicMock
        import fanart_candidate_cache as cache
        buf=io.BytesIO()
        Image.new("RGB",(200,200)).save(buf,format="PNG")
        session=MagicMock()
        response=session.get.return_value.__enter__.return_value
        response.headers={"Content-Type":"image/png"}
        response.iter_content.side_effect=lambda _: iter([buf.getvalue()])
        data,digest=cache.retrieve(session,"https://pbs.twimg.com/media/example.png")
        import hashlib
        self.assertEqual(hashlib.sha256(data).hexdigest(),digest)
        with patch.object(cache,"MAX_PIXELS",100):
            with self.assertRaises(ValueError):
                cache.retrieve(session,"https://pbs.twimg.com/media/example.png")
        with patch.object(cache,"MAX_BYTES",10):
            with self.assertRaises(ValueError):
                cache.retrieve(session,"https://pbs.twimg.com/media/example.png")
