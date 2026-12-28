import unittest

from radar import Archive, channels
from radar.source_value import source_value


START = "2026-03-01T00:00:00Z"
FIRST = "2026-03-01T01:00:00Z"
SECOND = "2026-03-01T02:00:00Z"
END = "2026-03-02T00:00:00Z"


class ValueTests(unittest.TestCase):
    def setUp(self):
        self.archive = Archive(":memory:")
        self.addCleanup(self.archive.db.close)

    def publish(self, channel, at, names, *, control=False):
        source = channels.confirm(self.archive, "pilot", dict(
            id=channel, evidence=f"t.me/example{channel}/1", roles=["news"], reason="Проба",
            public=True, collect=True, store=True, read=True, control=control))
        self.archive.ingest(dict(schema=1, mode="live", source=source, run=at, observed_at=at,
                                 adapter_revision="demo:1", items=[dict(
            external_id=name, text=f"Вышел {name}", published_at=at, source_url=f"https://example.org/{name}"
        ) for name in names]))

    def test_control_is_only_used_to_measure_recall(self):
        self.publish(1, FIRST, ["Beam", "Atlas"])
        self.publish(2, FIRST, ["Coda"])
        self.publish(2, SECOND, ["Atlas"])
        self.publish(1, SECOND, ["Coda"])
        self.publish(3, FIRST, ["Beam", "Delta"], control=True)
        args = dict(source="telegram:1", start=START, at=END)
        report = source_value(self.archive, "pilot", "reader", **args)
        self.assertEqual((report["changes"], report["unique"], report["repeat_fraction"]), (3, 1, 1/3))
        self.assertEqual(report["days"], 1)
        self.assertEqual(report["without"]["lost"][0]["summary"], "Вышел Beam")
        later, = report["without"]["later"]
        self.assertEqual((later["summary"], later["delay_seconds"]), ("Вышел Atlas", 3600))
        self.assertEqual(report["control"]["found"], 1)
        self.assertEqual(report["control"]["total"], 2)
        self.assertEqual(report["control"]["found_without"], 0)
        self.assertIsNone(report["median_lead_seconds"])
        self.assertIsNone(report["cost"])
        self.archive.revoke("pilot", "telegram:3")
        self.assertEqual(source_value(self.archive, "pilot", "reader", **args)["control"]["total"], 0)
        with self.assertRaises(PermissionError):
            source_value(self.archive, "other", "reader", **args)

    def test_configured_cost_per_window_and_unavailable_source(self):
        self.publish(1, FIRST, ["Beam"])
        self.publish(1, SECOND, ["Atlas"])
        self.archive.ingest(dict(schema=1, mode="live", source="telegram:1", run=END, observed_at=END,
                                 adapter_revision="demo:1", status="failure", items=[]))
        report = source_value(self.archive, "pilot", "reader", source="telegram:1",
                              start=START, at=END, cost_per_run=7)
        self.assertEqual((report["runs"], report["cost"], report["errors"]), (3, 21, 1))
        self.assertEqual(report["without"]["approved_lost"], 0)

    def test_command_on_an_existing_archive(self):
        import json
        from pathlib import Path
        import subprocess
        import sys
        import tempfile

        self.publish(1, FIRST, ["Beam"])
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "pilot.db"
            with Archive(path) as copy:
                self.archive.db.backup(copy.db)
            cmd = [sys.executable, "-m", "radar.audience", "--db", str(path), "--project", "pilot",
                   "--user", "reader", "--at", END]
            result = json.loads(subprocess.check_output(cmd + ["source", "telegram:1", "--start", START]))
            self.assertEqual(result["unique"], 1)
            comparison = json.loads(subprocess.check_output(cmd + ["compare", "--profile", "telegram",
                                                                    "--start", START]))
            self.assertEqual(comparison["choice"], "baseline")
