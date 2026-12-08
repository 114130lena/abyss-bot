"""Disk pressure never overrides explicit favorites or unverified protection."""
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import archive_gallery
import archive_store
import fanart_weekly_cleanup as cleanup


class PressureTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.base=self.root/"creator_media"
        self.cache=self.base/"fanart_candidates"/"hanayo"
        self.cache.mkdir(parents=True)
        self.now=time.time()
        self.queue={}
        self.owner="a"*43
        with closing(archive_gallery.favorite_db(self.root)) as db, db:
            pass

    def image(self,name,days):
        path=self.cache/(name+".jpg")
        path.write_bytes(b"image")
        os.utime(path,(self.now-days*86400,self.now-days*86400))
        return str(path.relative_to(self.base))

    def post(self,number,paths):
        self.queue[str(number)]={"post_url":f"https://x.com/artist/status/{number}","cached_files":paths,"group":"hanayo"}

    def index(self):
        (self.base/"fanart_discovery.json").write_text(json.dumps(self.queue))
        archive_store.import_state(self.root)

    def exists(self,p):
        return (self.base/p).is_file()

    def run_pressure(self,percent=96,dry=False):
        with patch.object(cleanup,"disk_percent",return_value=percent):
            return cleanup.reclaim_under_pressure(self.root,dry_run=dry,now=self.now)

    def test_threshold_oldest_first_and_favorite_shared_path(self):
        a=self.image("oldest",90); b=self.image("second",70)
        f=self.image("favorite",120); g=self.image("shared",110)
        legacy=self.image("legacy",100); fresh=self.image("fresh",1)
        unknown=self.image("unknown",200)
        self.post(1,[a]); self.post(2,[b]); self.post(3,[f,g])
        self.post(4,[g]); self.post(5,[legacy]); self.post(6,[fresh])
        self.index()
        self.assertTrue(archive_gallery.set_favorite(self.root,"x:3",True,self.owner))
        with closing(archive_gallery.favorite_db(self.root)) as db, db:
            db.execute("INSERT INTO favorites VALUES(?,?)",("x:5",1))
        self.assertEqual(self.run_pressure(94)["deleted_or_would_delete"],0)
        with patch.object(cleanup,"MAX_FILES",1):
            self.assertEqual(self.run_pressure(dry=True)["deleted_or_would_delete"],1)
            self.assertTrue(self.exists(a))
            result=self.run_pressure()
        self.assertEqual(result["deleted_or_would_delete"],1)
        self.assertFalse(self.exists(a))
        for p in (b,f,g,legacy,fresh,unknown):
            self.assertTrue(self.exists(p),p)
        self.assertIn("x:3",archive_gallery.favorite_keys(self.root,self.owner))
        paths,posts=cleanup.retired_candidates(self.root)
        self.assertIn(a,paths)
        self.assertIn("x:1",posts)
        self.assertFalse(archive_gallery.set_favorite(self.root,"x:1",True,self.owner))
        self.assertIn("1",json.loads((self.base/"fanart_discovery.json").read_text()))

    def test_file_favorite_and_banner_bookmark(self):
        a=self.image("file",80); b=self.image("bookmark",90); c=self.image("normal",100)
        self.post(1,[a]); self.post(2,[b]); self.post(3,[c]); self.index()
        with closing(archive_gallery.favorite_db(self.root)) as db, db:
            db.execute("INSERT INTO personal_favorites VALUES(?,?,?)",("owner","file:"+hashlib.sha256(a.encode()).hexdigest(),1))
        (self.base/"banner_bookmarks.json").write_text(json.dumps({"items":[{"post_url":"https://x.com/artist/status/2"}]}))
        self.assertEqual(self.run_pressure()["deleted_or_would_delete"],1)
        self.assertTrue(self.exists(a))
        self.assertTrue(self.exists(b))
        self.assertFalse(self.exists(c))

    def test_unresolved_favorite_stops_deletion(self):
        a=self.image("old",80); self.post(1,[a]); self.index()
        with closing(archive_gallery.favorite_db(self.root)) as db, db:
            db.execute("INSERT INTO favorites VALUES(?,?)",("x:999",1))
        self.assertEqual(self.run_pressure()["status"],"unresolved_favorite")
        self.assertTrue(self.exists(a))

    def test_corrupt_metadata_stops_deletion(self):
        a=self.image("old",80); self.post(1,[a]); self.index()
        (self.base/"fanart_discovery.json").write_text("{")
        self.assertEqual(self.run_pressure()["status"],"protection_unverified")
        self.assertTrue(self.exists(a))
