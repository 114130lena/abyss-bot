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

    def test_notice_learning_backup_and_isolated_restore(self):
        from recovery_manager import public_backup_evidence
        import time
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ("archive_auth.sqlite3","abyss_archive.sqlite3"):
                with closing(sqlite3.connect(root/name)) as db, db:
                    db.execute("CREATE TABLE sample(id TEXT)")
            learning = root/"notice_ai_learning.json"
            learning.write_text('{"version":1,"examples":[{"test":"prior"}]}')
            self.assertTrue(backup_databases(root))
            learning.write_text('{"version":1,"examples":[{"test":"new"}]}')
            self.assertTrue(backup_databases(root))
            dest=root/"private_backups"
            self.assertIn("prior",(dest/"notice_ai_learning.json.previous").read_text())
            self.assertIn("new",(dest/"notice_ai_learning.json.latest").read_text())
            evidence=public_backup_evidence(root,{"last_success":int(time.time())})
            self.assertTrue(evidence["restore_verified"])
            self.assertFalse(evidence["offsite_verified"])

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

class ResourceControlTests(unittest.TestCase):
    def point(self,at,cpu=20,memory=40,disk=30,free=10*1024**3):
        return {"at":at,"cpu":cpu,"memory":memory,"disk":disk,"disk_free":free,"memory_available":512*1024**2,"inode":10,"swap":0}

    def test_pressure_hysteresis_and_recovery(self):
        from resource_guard import evaluate
        first=evaluate(self.point(100,cpu=90))
        self.assertEqual(first["state"],"warning")
        second=evaluate(self.point(160,cpu=90),first)
        self.assertEqual(second["state"],"limited")
        for stamp in (220,280):
            second=evaluate(self.point(stamp),second)
            self.assertEqual(second["state"],"limited")
        self.assertEqual(evaluate(self.point(340),second)["state"],"normal")

    def test_emergency_disk_and_stale_samples(self):
        from resource_guard import evaluate
        self.assertEqual(evaluate(self.point(100,free=100))["state"],"critical")
        first=evaluate(self.point(100,cpu=95))
        self.assertEqual(evaluate(self.point(160,cpu=95),first)["state"],"critical")
        self.assertEqual(evaluate(self.point(1000,cpu=95),first)["state"],"warning")

    def test_bounded_history_and_no_duplicate_sample(self):
        from resource_guard import append_history
        first=append_history([],self.point(1000000))
        self.assertEqual(len(append_history(first,self.point(1000060))),1)
        self.assertEqual(len(append_history(first,self.point(1000300))),2)
        self.assertEqual(len(append_history(first,self.point(2000000))),1)

    def test_stale_guard_and_optional_policy(self):
        from resource_guard import public_resource_state, defer_optional, _write, evaluate
        import time
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(public_resource_state(folder)["state"],"unverified")
            self.assertFalse(defer_optional(folder))
            stamp=int(time.time())
            _write(folder,evaluate(self.point(stamp,free=100)))
            self.assertTrue(defer_optional(folder))
            self.assertEqual(public_resource_state(folder,stamp+181)["state"],"unverified")

    def test_incident_timeline_only_verified_recovery(self):
        from recovery_manager import incident_history
        p={"checked_at":1000,"incidents":[{"key":"bridge","confirmed":True,"reason":"unknown"}],"verified_normal":[]}
        hist=incident_history(p,now=1000)
        self.assertEqual(len(hist["events"]),1)
        self.assertIn("bridge",hist["active"])
        p={"checked_at":1100,"incidents":[],"verified_normal":[]}
        hist=incident_history(p,hist,now=1100)
        self.assertIn("bridge",hist["active"])
        p["verified_normal"]=["bridge"]
        hist=incident_history(p,hist,now=1100)
        self.assertEqual(hist["events"][-1]["duration"],100)
        self.assertNotIn("bridge",hist["active"])

    def test_absolute_disk_pressure_not_closed_on_low_percentage(self):
        from resource_guard import evaluate
        from recovery_manager import incident_plan
        now=100000
        report={"checked_at":now,"disk_used_percent":40,"memory_percent":40,
                "resource_control":evaluate(self.point(now,free=100))}
        plan=incident_plan(report,now=now)
        self.assertNotIn("disk",plan["verified_normal"])
        item=next(i for i in plan["incidents"] if i["key"]=="disk")
        self.assertEqual(item["reason"],"resource_protect")
        self.assertTrue(item["persistent"])
        report["resource_control"]={"state":"unverified"}
        self.assertNotIn("disk",incident_plan(report,now=now)["verified_normal"])

    def test_public_collection_python_blocks_compile(self):
        from pathlib import Path
        import re, textwrap
        source=(Path(__file__).resolve().parents[1]/".github/workflows/archive-public.yml").read_text()
        blocks=re.findall(r"<<'(PY|DIAG)'[^\n]*\n(.*?)\n          \1\s*\n",source,re.S)
        self.assertGreaterEqual(len(blocks),3)
        for label,body in blocks:
            compile(textwrap.dedent(body),label,"exec")

class LongTermStabilityTests(unittest.TestCase):
    def test_backup_rotation_preserves_verified_previous_when_latest_corrupt(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ("archive_auth.sqlite3","abyss_archive.sqlite3"):
                with closing(sqlite3.connect(root/name)) as db,db:
                    db.execute("CREATE TABLE favorites(id TEXT)")
                    db.execute("INSERT INTO favorites VALUES ('first')")
            self.assertTrue(backup_databases(root))
            self.assertTrue(backup_databases(root))
            current=root/"private_backups"/"archive_auth.sqlite3.latest"
            previous=root/"private_backups"/"archive_auth.sqlite3.previous"
            before=previous.read_bytes()
            current.write_bytes(b"damaged sqlite")
            self.assertTrue(backup_databases(root))
            self.assertEqual(previous.read_bytes(),before)
            with closing(sqlite3.connect(current)) as db:
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone(),("ok",))
                self.assertEqual(db.execute("SELECT count(*) FROM favorites").fetchone()[0],1)

    def test_reliability_ignores_duplicate_slots_and_counts_gap(self):
        from recovery_manager import reliability_history
        stamp=86400*100
        plan={"checked_at":stamp,"verified_normal":["bridge"],
              "incidents":[{"key":"youtube","confirmed":True}]}
        first=reliability_history(plan,now=stamp)
        same=reliability_history(plan,first,now=stamp+10)
        self.assertEqual(same["week"]["observed"],1)
        plan["checked_at"]=stamp+1800
        second=reliability_history(plan,same,now=stamp+1800)
        self.assertEqual(second["week"]["observed"],2)
        self.assertEqual(second["week"]["missing"],1)
        self.assertEqual(second["week"]["services"]["bridge"]["normal"],2)
        self.assertEqual(second["week"]["services"]["youtube"]["failed"],2)
        self.assertEqual(second["week"]["services"]["cafe"]["unknown"],2)

    def test_stale_and_old_samples_never_invent_normal(self):
        from recovery_manager import reliability_history
        stamp=86400*100
        first=reliability_history({"checked_at":stamp,"verified_normal":["bridge"]},now=stamp)
        second=reliability_history({"checked_at":stamp,"verified_normal":["bridge"]},first,now=stamp+86400*31)
        self.assertEqual(second["week"]["observed"],0)
        self.assertEqual(second["week"]["services"]["bridge"]["normal"],0)
        self.assertGreater(second["week"]["missing"],0)
        self.assertEqual(second["days"],{})

    def test_compatibility_reason_is_actionable(self):
        from recovery_manager import incident_plan
        report={"checked_at":1000,"bluebird_bridge":{"status":"failed","accounts":{
            "hanayohiyori":{"status":"failed","reason":"compatibility"},
            "sakihanehuya":{"status":"failed","reason":"compatibility"}}}}
        item=next(i for i in incident_plan(report,now=1000)["incidents"] if i["key"]=="bridge")
        self.assertEqual(item["reason"],"compatibility")
        self.assertEqual(item["mode"],"diagnose")


class LocalReliabilityTests(unittest.TestCase):
    def test_local_slots_survive_publication_gap_without_invented_success(self):
        import json
        from pathlib import Path
        from recovery_manager import record_local_reliability,read_local_reliability
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            bridge=root/"bridge.json"
            stamp=86400*100
            def write_sources(at):
                (root/"recovery_state.json").write_text(json.dumps({
                    "cafe":{"status":"normal","checked_at":at,"last_success":at},
                    "youtube":{"status":"retrying","checked_at":at,"failures":3}
                }))
                bridge.write_text(json.dumps({"version":1,"updated_at":at,
                    "users":{"hanayohiyori":[],"sakihanehuya":[]},
                    "health":{k:{"status":"normal","checked_at":at,"last_success":at}
                              for k in ("hanayohiyori","sakihanehuya")}}))
            write_sources(stamp)
            self.assertTrue(record_local_reliability(root,stamp,bridge))
            self.assertFalse(record_local_reliability(root,stamp+60,bridge))
            write_sources(stamp+900)
            self.assertTrue(record_local_reliability(root,stamp+900,bridge))
            # Third observation is not a valid old source success.
            self.assertTrue(record_local_reliability(root,stamp+3600,bridge))
            history=read_local_reliability(root,stamp+4500)
            self.assertEqual(history["source"],"server_local")
            self.assertEqual(history["week"]["expected"],6)
            self.assertEqual(history["week"]["observed"],3)
            self.assertEqual(history["week"]["missing"],3)
            self.assertEqual(history["week"]["services"]["bridge"],{"normal":2,"failed":0,"unknown":1})
            self.assertEqual(history["week"]["services"]["cafe"],{"normal":2,"failed":0,"unknown":1})
            self.assertEqual(history["week"]["services"]["youtube"],{"normal":0,"failed":3,"unknown":0})

    def test_publication_preserves_previous_counts_without_merging_or_backfill(self):
        from recovery_manager import publication_reliability,reliability_history
        stamp=86400*100
        previous=reliability_history({"checked_at":stamp,"verified_normal":["bridge"]},now=stamp+1800)
        local=reliability_history({"checked_at":stamp+1800,"verified_normal":["cafe"]},now=stamp+1800)
        local["source"]="server_local"
        local["last_observed_at"]=stamp+1800
        data={"local_reliability":local,"diagnosis":{"checked_at":stamp+1800,"verified_normal":["bridge"]}}
        result=publication_reliability(data,{"reliability":previous},now=stamp+1800)
        self.assertEqual(result["week"]["observed"],1)
        self.assertEqual(result["week"]["services"]["bridge"]["normal"],0)
        self.assertEqual(data["reliability_before_local"],previous["week"])
        self.assertNotIn("local_reliability",data)
        next_data={"diagnosis":{"checked_at":stamp+2700,"verified_normal":["bridge"]}}
        result2=publication_reliability(next_data,{"reliability":result,"reliability_before_local":previous["week"]},now=stamp+2700)
        self.assertEqual(result2["week"]["observed"],1)
        self.assertEqual(result2["week"]["missing"],1)
        self.assertEqual(next_data["reliability_before_local"],previous["week"])

    def test_local_bridge_rejects_stale_success_or_invalid_snapshot(self):
        import json
        from pathlib import Path
        from recovery_manager import _local_bridge_status
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"bridge.json"
            stamp=86400*100
            raw={"version":1,"updated_at":stamp,"users":{"hanayohiyori":[],"sakihanehuya":[]},
                 "health":{k:{"status":"normal","checked_at":stamp,"last_success":stamp-241}
                           for k in ("hanayohiyori","sakihanehuya")}}
            path.write_text(json.dumps(raw))
            self.assertEqual(_local_bridge_status(stamp,path)["status"],"unverified")
            raw["health"]["hanayohiyori"].update(status="failed",reason="compatibility")
            path.write_text(json.dumps(raw))
            self.assertEqual(_local_bridge_status(stamp,path)["status"],"degraded")
            path.write_text("{")
            self.assertEqual(_local_bridge_status(stamp,path)["status"],"unverified")


class OperationalEvidenceTests(unittest.TestCase):
    def test_receipts_are_not_source_omission_rate(self):
        import json
        from datetime import datetime,timezone
        from recovery_manager import observe_cafe_expected,public_delivery_evidence
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); now=2000000000
            at=lambda n:datetime.fromtimestamp(n,timezone.utc).isoformat()
            observe_cafe_expected("431",[{"id":"1"},{"id":"2"},{"id":"3"}],root,now-1800)
            observe_cafe_expected("431",[{"id":"3"},{"id":"4"}],root,now-60)
            (root/"discord_event_delivery_ledger.json").write_text(json.dumps({
                "cafe:431:1":{"at":at(now-1700),"status":"sent"},
                "cafe:431:2":{"at":at(now-1700),"status":"uncertain"},
                "x-original:hiyori:abc":{"at":at(now-1600),"status":"pending"},
                "youtube:hiyori:old":{"at":at(now-8*86400),"status":"uncertain"}}))
            d=public_delivery_evidence(root,now)
            self.assertIsNone(d["source_omission_rate"])
            self.assertEqual(d["receipts"],{"sent":1,"pending":1,"uncertain":1,"unknown":0})
            self.assertEqual(d["outstanding_over_15min"],3)
            self.assertEqual(d["cafe_observed"]["discovered"],4)
            self.assertEqual(d["cafe_observed"]["matured"],3)
            self.assertEqual(d["cafe_observed"]["unconfirmed"],2)
            self.assertEqual(d["cafe_observed"]["unconfirmed_percent"],66.67)
            self.assertNotIn("cafe:431:1",str(d))
            (root/"discord_event_delivery_ledger.json").write_text("{")
            self.assertEqual(public_delivery_evidence(root,now)["status"],"unverified")

    def test_backup_evidence_never_claims_restore(self):
        from recovery_manager import public_backup_evidence
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            dest=root/"private_backups";dest.mkdir()
            (dest/"abyss_archive.sqlite3.latest").write_bytes(b"present")
            d=public_backup_evidence(root,{"last_success":900},1000)
            self.assertEqual(d["latest_present"],1)
            self.assertEqual(d["previous_present"],0)
            self.assertEqual(d["age_seconds"],100)
            self.assertFalse(d["restore_verified"])
            self.assertFalse(d["offsite_verified"])
            self.assertEqual(public_backup_evidence(root,{},1000)["status"],"unverified")

    def test_service_incident_separate_from_resource_protection(self):
        from recovery_manager import operational_indicators
        d=operational_indicators({"incident_history":{"active":{"memory":{}},
            "events":[{"at":100,"key":"bridge","kind":"detected"},
                      {"at":200,"key":"bridge","kind":"recovered","duration":100},
                      {"at":300,"key":"memory","kind":"detected"},
                      {"at":300,"key":"memory","kind":"changed"}]}},now=400)
        self.assertEqual(d["incidents"]["service"]["detected"],1)
        self.assertEqual(d["incidents"]["service"]["mean_observed_recovery_seconds"],100)
        self.assertEqual(d["incidents"]["resource"]["detected"],1)
        self.assertEqual(d["incidents"]["resource"]["active"],1)
        self.assertIsNone(d["incidents"]["resource"]["mean_observed_recovery_seconds"])

