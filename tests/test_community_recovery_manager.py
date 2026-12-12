import tempfile
import unittest
import sqlite3
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from recovery_manager import observe, public_status, backup_databases

class RecoveryTests(unittest.TestCase):
    def test_recovery_and_stale_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            observe("archive",False,root,100)
            observe("archive",False,root,200)
            observe("archive",True,root,300)
            with patch("recovery_manager.time.time",return_value=301):
                item=public_status(root)["services"]["archive"]
                self.assertEqual(item["status"],"normal")
                self.assertEqual(item["recovered"],1)
                self.assertEqual(item["failures"],0)
            with patch("recovery_manager.time.time",return_value=5000):
                self.assertEqual(public_status(root)["services"]["archive"]["status"],"unverified")

    def test_backup_preserves_favorites_and_previous_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ("archive_auth.sqlite3","abyss_archive.sqlite3"):
                with closing(sqlite3.connect(root/name)) as db, db:
                    db.execute("CREATE TABLE favorites(id TEXT)")
                    db.execute("INSERT INTO favorites VALUES ('saved')")
            self.assertTrue(backup_databases(root))
            with closing(sqlite3.connect(root/"archive_auth.sqlite3")) as db, db:
                db.execute("INSERT INTO favorites VALUES ('new')")
            self.assertTrue(backup_databases(root))
            for generation, count in (("latest",2),("previous",1)):
                with closing(sqlite3.connect(root/"private_backups"/("archive_auth.sqlite3."+generation))) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM favorites").fetchone()[0],count)
            self.assertTrue((root/"archive_auth.sqlite3").exists())

    def test_missing_db_not_reported_success(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(backup_databases(Path(directory)))

class IncidentPolicyTests(unittest.TestCase):
    def setUp(self):
        self.now=100000
        self.report={"checked_at":self.now,"services":{"cafe":{"status":"retrying","checked_at":self.now,"failures":3,"reason":"rate_limit"},"youtube":{"status":"normal","checked_at":self.now,"last_success":self.now}},"bluebird_bridge":{"status":"failed","accounts":{"hanayohiyori":{"status":"failed","reason":"unavailable"},"sakihanehuya":{"status":"failed","reason":"unavailable"}}},"disk_used_percent":90,"memory_percent":40}
    def test_real_source_not_container(self):
        from recovery_manager import incident_plan
        self.report["bluebird_container"]={"status":"running"}
        d=incident_plan(self.report,now=self.now)
        by={x["key"]:x for x in d["incidents"]}
        self.assertTrue(by["cafe"]["persistent"])
        self.assertEqual(by["cafe"]["mode"],"automatic")
        self.assertEqual(by["bridge"]["mode"],"diagnose")
        self.assertNotIn("bridge",d["verified_normal"])
        self.assertIn("youtube",d["verified_normal"])
        self.assertFalse(by["archive"]["confirmed"])
        self.assertEqual(by["disk"]["mode"],"review")
    def test_stale_and_repeated_evidence(self):
        from recovery_manager import incident_plan
        first=incident_plan(self.report,now=self.now)
        same=incident_plan(self.report,first,now=self.now)
        self.assertFalse(next(i for i in same["incidents"] if i["key"]=="bridge")["persistent"])
        self.report["checked_at"]+=900
        second=incident_plan(self.report,first,now=self.now+900)
        self.assertTrue(next(i for i in second["incidents"] if i["key"]=="bridge")["persistent"])
        stale=incident_plan(self.report,second,now=self.now+4000)
        self.assertEqual(stale["incidents"],[])
        self.assertEqual(stale["verified_normal"],[])
    def test_bridge_verified_only_fresh_success(self):
        from recovery_manager import incident_plan
        b=self.report["bluebird_bridge"]
        b["status"]="fresh"
        for v in b["accounts"].values(): v.update(status="normal",last_success=self.now)
        self.assertIn("bridge",incident_plan(self.report,now=self.now)["verified_normal"])
        b["accounts"]["sakihanehuya"]["last_success"]=1
        self.assertNotIn("bridge",incident_plan(self.report,now=self.now)["verified_normal"])
    def test_backup_retry_low_disk(self):
        from recovery_manager import backup_retry_delay
        with patch("recovery_manager.shutil.disk_usage") as disk:
            disk.return_value.free=0
            self.assertIsNone(backup_retry_delay())
            disk.return_value.free=2*1024**3
            self.assertEqual(backup_retry_delay(),900)
