"""Offline validation of bounded, body-free Discord transport metrics."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import delivery_latency as metrics
from archive_store import _quality_queue, connect
from contextlib import contextmanager, closing


@contextmanager
def quality_test_directory():
    with tempfile.TemporaryDirectory() as directory:
        try:
            yield directory
        finally:
            # The archive writer owns queued work until task_done, including SQLite WAL close.
            _quality_queue.join()


class DeliveryLatencyTests(unittest.TestCase):
    def test_bounded_aggregates_and_private_fields_never_saved(self):
        with quality_test_directory() as directory, patch.object(
                metrics, "STATE", Path(directory) / "latency.json"):
            for index in range(120):
                metrics.record_transport(16 if index % 2 else 2, 3)
            report = metrics.summary()
            disk = json.loads(metrics.STATE.read_text())
            self.assertEqual(report["recent_success_count"], 100)
            self.assertEqual(len(disk["recent_seconds"]), 100)
            self.assertEqual(report["slow_count"], 50)
            self.assertEqual(report["average_seconds"], 9.0)
            self.assertEqual(disk["last_attachment_count"], 3)
            self.assertEqual(set(disk), {
                "recent_seconds", "recent_success_count", "average_seconds",
                "max_seconds", "last_seconds", "last_attachment_count", "slow_count"})
            self.assertNotIn("webhook", metrics.STATE.read_text())
            _quality_queue.join()
            with closing(connect(Path(directory))) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM quality_samples WHERE metric='transport'").fetchone()[0],120)

    def test_source_to_discord_latency_is_bounded_and_private(self):
        from datetime import datetime, timezone
        moment = datetime(2026, 11, 11, 0, 0, tzinfo=timezone.utc)
        with quality_test_directory() as directory, patch.object(
                metrics, "SOURCE_STATE", Path(directory) / "source.json"):
            measured = metrics.record_source_lag(
                "youtube", "Tue, 10 Nov 2026 23:58:00 GMT", moment)
            self.assertEqual(measured, 120)
            self.assertIsNone(metrics.record_source_lag(
                "x-repost", "2026-10-01T00:00:00Z", moment))
            self.assertIsNone(metrics.record_source_lag(
                "unknown", "2026-11-10T23:58:00Z", moment))
            summary = metrics.source_lag_summary()
            self.assertEqual(summary["youtube"]["p50_seconds"], 120)
            self.assertEqual(summary["youtube"]["samples"], 1)
            self.assertEqual(set(json.loads(metrics.SOURCE_STATE.read_text())),
                             {"youtube"})
            self.assertNotIn("tweet", metrics.SOURCE_STATE.read_text())
            _quality_queue.join()
            with closing(connect(Path(directory))) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM quality_samples WHERE metric='source_lag'").fetchone()[0],1)

    def test_invalid_timestamps_do_not_invent_latency(self):
        self.assertIsNone(metrics.parse_source_time("no date"))
        self.assertIsNone(metrics.parse_source_time("2026-11-10 20:00"))
        self.assertIsNone(metrics.parse_source_time(""))

    def test_cafe_epoch_seconds_and_milliseconds_are_measured(self):
        from datetime import datetime, timezone
        moment = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
        published = int(datetime(2026, 11, 12, 11, 59, tzinfo=timezone.utc).timestamp())
        with quality_test_directory() as directory, patch.object(
                metrics, "SOURCE_STATE", Path(directory) / "source.json"):
            self.assertEqual(metrics.record_source_lag("cafe", published * 1000, moment), 60)
            self.assertEqual(metrics.record_source_lag("cafe", str(published * 1000), moment), 60)
            self.assertEqual(metrics.record_source_lag("cafe", published, moment), 60)
            self.assertEqual(metrics.source_lag_summary()["cafe"]["samples"], 3)
            self.assertIsNone(metrics.parse_source_time(True))
            self.assertIsNone(metrics.parse_source_time("1234"))
            self.assertIsNone(metrics.parse_source_time("202611121159"))
            self.assertIsNone(metrics.parse_source_time(1.5))

    def test_not_yet_collected_is_unverified_not_healthy(self):
        with quality_test_directory() as directory, patch.object(
                metrics, "STATE", Path(directory) / "absent.json"):
            self.assertEqual(metrics.summary(), {"status": "unverified"})

    def test_corrupt_metrics_are_rebuilt_without_touching_delivery(self):
        with quality_test_directory() as directory, patch.object(
                metrics, "STATE", Path(directory) / "latency.json"):
            metrics.STATE.write_text("{not-valid", encoding="utf-8")
            report = metrics.record_transport(1.234, 0)
            self.assertEqual(report["recent_success_count"], 1)
            self.assertEqual(report["last_seconds"], 1.234)


    def test_chzzk_local_timestamp_only_for_chzzk(self):
        from datetime import datetime, timezone
        moment = datetime(2026, 12, 9, 12, 1, tzinfo=timezone.utc)
        with quality_test_directory() as directory, patch.object(
                metrics, "SOURCE_STATE", Path(directory) / "source.json"):
            for platform in ("chzzk-live", "chzzk-replay"):
                self.assertEqual(metrics.record_source_lag(platform, "2026-12-09 21:00:00", moment), 60)
            self.assertIsNone(metrics.record_source_lag("youtube", "2026-12-09 21:00:00", moment))
            self.assertIsNone(metrics.record_source_lag("chzzk-live", "2026-12-09", moment))
class StageTimingTests(unittest.TestCase):
    def test_stage_metrics_only_observed_values(self):
        with tempfile.TemporaryDirectory() as d, patch.object(metrics,"STAGE_STATE",Path(d)/"stages.json"):
            metrics.record_stages("x-original", "2026-12-23T00:00:00Z", 1797984005,1797984008,1797984010)
            result=json.loads(metrics.STAGE_STATE.read_text())["x-original"]
            self.assertEqual(result["processing_to_post"],[3])
            self.assertEqual(result["post_to_ack"],[2])
            metrics.record_stages("x-original",None,None,1,2)
            self.assertEqual(json.loads(metrics.STAGE_STATE.read_text())["x-original"],result)


if __name__ == "__main__":
    unittest.main()
