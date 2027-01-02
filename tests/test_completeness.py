from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

from event_radar import completeness as health, db, pipeline, source_network

NOW = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
EVENT = {"title": "private fixture", "performances": [{"start_time": "2027-01-02", "end_time": "2027-01-10"}]}


class CompletenessTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        for key, val in (("DATA_DIR", path), ("DB_PATH", path / "events.db")):
            obj = patch.object(db, key, val)
            obj.start()
            self.addCleanup(obj.stop)

    def record(self, events, hours=0):
        source_network.record_result("fixture", events, now=NOW + timedelta(hours=hours))
        return health.report(NOW + timedelta(hours=hours))["warnings"]

    def test_missing_and_persistent_loss_then_recovery(self):
        self.assertEqual(health.report(NOW)["warnings"][0]["kind"], "uninitialized")
        self.assertFalse(self.record([EVENT] * 12))
        self.assertEqual(self.record([EVENT] * 5, 1)[0]["kind"], "drop")
        self.assertEqual(self.record([], 2)[0]["expected"], 12)
        self.assertEqual(self.record([], 25)[0]["kind"], "empty")
        self.assertFalse(self.record([EVENT] * 12, 26))
        self.assertNotIn(EVENT["title"], json.dumps(health.report(NOW)))

    def test_normal_empty_expiry_and_cached_build(self):
        self.assertFalse(self.record([]))
        self.assertFalse(self.record([EVENT]))
        self.assertFalse(self.record([], 24 * 9))
        later = health.report(NOW + timedelta(days=12))
        self.assertEqual(later["warnings"][0]["kind"], "stale")
        self.assertEqual(later, health.report(NOW + timedelta(days=12)))

    def test_failure_does_not_hide_behind_last_good_rows(self):
        self.record([EVENT])
        self.assertEqual(self.record(None, 1)[0]["kind"], "error")
        self.assertEqual(self.record([], 2)[0]["kind"], "empty")

    def test_collector_exception_is_distinct_from_zero(self):
        def failed():
            raise ValueError("fixture")
        with patch.object(pipeline, "COLLECTORS", {"broken": failed, "empty": lambda: []}):
            pipeline.run()
        report = health.report()
        self.assertEqual(report["checked"], 2)
        self.assertEqual([f["source"] for f in report["warnings"]], ["broken"])
        self.assertNotIn("fixture", json.dumps(report))
