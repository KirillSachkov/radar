import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from radar import Archive


class MonitorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "monitor.db"

    def cli(self, *args):
        return [sys.executable, "-m", "radar.monitor", "--db", str(self.path), *args]

    def test_collection_and_offline_administration(self):
        def run(*args):
            return json.loads(subprocess.check_output(self.cli(*args), text=True))

        now = "2026-12-28T09:10:00Z"
        targets = run("once", "--config", "examples/monitor.json", "--at", now,
                      "--grant-project", "news")["targets"]
        self.assertEqual(len(targets), 2)
        self.assertEqual(targets[0]["accepted"], 2)
        self.assertEqual(run("status", "--at", now)["targets"], targets)
        run("pause", "rss:demo")
        self.assertTrue(run("status")["targets"][0]["paused"])
        run("resume", "rss:demo")
        self.assertFalse(run("status")["targets"][0]["paused"])
        with Archive(self.path) as archive:
            self.assertEqual(len(archive.observations("news")), 3)

    def test_continuous_collection_stops_and_restart_retains_pause(self):
        import selectors

        config = self.path.with_suffix(".json")
        config.write_text(json.dumps([{"source": "a", "interval": 1, "attempts": 2,
                                       "feed": "secret-file.xml"}]))
        proc = subprocess.Popen(self.cli("run", "--config", str(config)), text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=10))
                warning = json.loads(proc.stdout.readline())
            subprocess.check_output(self.cli("pause", "a"))
        finally:
            proc.terminate()
            out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("secret-file", out + err)
        self.assertEqual(warning["event"], "lagging")
        state = json.loads(subprocess.check_output(self.cli("once", "--config", str(config)), text=True))
        self.assertTrue(state["targets"][0]["paused"])

    def test_history_keeps_import_time_and_runs_only_configured_targets(self):
        config = self.path.with_suffix(".json")
        config.write_text(json.dumps([{
            "source": "rss:demo", "mode": "archive", "interval": 600,
            "start": "2026-12-28T09:00:00Z", "until": "2026-12-28T09:10:00Z",
            "feed": str(Path("examples/feed-1.xml").resolve())
        }]))
        subprocess.check_output(self.cli("once", "--config", "examples/monitor.json",
                                         "--at", "2026-12-28T09:10:00Z"))
        now = "2026-12-30T00:00:00Z"
        subprocess.check_output(self.cli("once", "--config", str(config), "--at", now,
                                         "--grant-project", "news"))
        with Archive(self.path) as archive:
            live, history = archive.reports("news")
            self.assertEqual((live["mode"], history["mode"]), ("live", "archive"))
            self.assertEqual(history["observed_at"], now)
