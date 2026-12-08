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
