import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from radar import Archive
from radar.bot import Bot
from radar.horizon import ROOT

AT = "2026-12-28T09:10:00Z"


class Operations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "pilot.sqlite"

    def run_cli(self, command, *args):
        return subprocess.run([sys.executable, "-m", "radar.service", "--db", self.db, command,
                               *args], cwd=ROOT, capture_output=True, text=True, timeout=90)

    def cli(self, command, *args):
        run = self.run_cli(command, *args)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_apply_replaces_recipient_for_running_bot_and_revokes_backlog(self):
        options = ["--config", "examples/service.json"]
        self.cli("init", *options)
        self.cli("once", *options, "--at", AT)
        config = json.loads((ROOT / "examples/service.json").read_text())
        config["projects"]["news"]["recipient"] = 102
        config["monitor"] = str(ROOT / "examples/atlas-monitor.json")
        for project in config["projects"].values():
            project["editor"] = str(ROOT / "examples/editor.json")
        path = self.root / "settings.json"
        path.write_text(json.dumps(config))
        sent = []

        def command(bot):
            bot.handle({"message": {"chat": {"type": "private", "id": bot.user_id},
                                    "from": {"id": bot.user_id}, "text": "/archive"}}, at=AT)

        with Archive(self.db) as archive:
            old = Bot(archive, "news", 101, lambda *args: sent.append(args), slots=["12:10"])
            self.cli("apply", "--config", path)
            command(old)
            old.tick(at=AT)
            self.assertFalse(sent)
            self.assertEqual(self.cli("status")["projects"]["news"]["delivery"], {"revoked": 1})
            current = Bot(archive, "news", 102, lambda *args: sent.append(args))
            command(current)
            self.assertIn("Atlas", sent.pop()[1]["text"])
            del config["projects"]["news"]["recipient"]
            path.write_text(json.dumps(config))
            self.assertNotEqual(self.run_cli("once", "--config", path, "--at", AT).returncode, 0)
            self.cli("apply", "--config", path)
            command(current)
            self.assertFalse(sent)

    def test_editor_precedes_vectors_and_bounded_archive_work_resumes_on_restart(self):
        from radar.models import Models, Route
        from radar.editor_demo import fixture
        from radar.service import edit

        calls = []
        url = "https://demo.invalid/v1"

        def provider(route, body):
            if route.dimensions:
                calls.append(body["input"])
                return dict(data=[dict(embedding=[1, 0])], usage=dict(prompt_tokens=2, total_tokens=2))
            calls.append("editor")
            return fixture(route, body)

        def cycle(archive):
            models = Models(archive, text=[Route(url, "text", "fixture", 1, 1)],
                            vectors=[Route(url, "vectors", "fixture", 1, dimensions=2)], transport=provider)
            models.allow("news", "demo", providers=[url], index=True)
            models.budgets(100000, {"news": 100000})
            return edit(archive, "news", models, {"profiles": {"tech-news": {}}}, AT, similarity=True)

        with Archive(self.db) as archive:
            archive.grant("news", "demo")
            for mode, texts in (("archive", [f"old {i}" for i in range(100)]), ("live", ["Вышел Beam"])):
                archive.ingest(dict(schema=1, mode=mode, source="demo", run=mode, observed_at=AT,
                                    adapter_revision="demo:1", items=[dict(external_id=text, text=text,
                                    source_url="https://example.org/news") for text in texts]))
            result = cycle(archive)
            self.assertTrue(result["editions"])
            self.assertEqual(calls[0], "editor")
            indexed = [v for v in calls if v != "editor"]
            self.assertEqual(indexed[0], "Вышел Beam")
            self.assertGreater(len(indexed), 1)
            self.assertLess(len(indexed), 101)
            self.assertEqual({row["mode"] for row in result["usage"]["stages"]}, {"archive", "live"})
        calls.clear()
        with Archive(self.db) as archive:
            self.assertFalse(cycle(archive)["editions"])
            self.assertTrue(calls)
            self.assertTrue(all(v.startswith("old ") and v not in indexed for v in calls))

    def test_slow_vector_provider_does_not_block_the_next_editor_run(self):
        import os
        from threading import Event, Thread
        from unittest.mock import patch
        from radar.models import Models
        from radar.service import consumer
        from radar.editor_demo import fixture

        url = "https://demo.invalid/v1"
        route = dict(url=url, model="fixture", key_env="DEMO_KEY", input_price=1)
        options = dict(editor="editor.json", only=["tech-news"], interval=1, similarity=True,
                       routes=[dict(route, output_price=1)], vectors=[dict(route, dimensions=2)])
        pending, analyzed, stop = Event(), Event(), Event()

        def provider(route, body):
            if route.dimensions:
                pending.set()
                stop.wait(10)
                return dict(data=[dict(embedding=[1, 0])], usage=dict(prompt_tokens=2, total_tokens=2))
            analyzed.set()
            return fixture(route, body)

        def ingest(mode):
            with Archive(self.db) as archive:
                archive.grant("news", "demo")
                models = Models(archive)
                models.allow("news", "demo", providers=[url], index=True)
                models.budgets(100000, {"news": 100000})
                archive.ingest(dict(schema=1, mode=mode, source="demo", run=mode,
                                    observed_at="2024-01-01T00:00:00Z",
                                    adapter_revision="demo:1", items=[dict(external_id=mode,
                                    text="Вышел Beam" if mode == "live" else "old",
                                    source_url="https://example.org/news")]))

        ingest("archive")
        run = consumer(self.db, "news", options, ROOT / "examples", False)
        with patch.dict(os.environ, DEMO_KEY="fixture"), patch("radar.models.post", provider):
            worker = Thread(target=run, args=(stop,))
            worker.start()
            try:
                self.assertTrue(pending.wait(5))
                ingest("live")
                self.assertTrue(analyzed.wait(6))
            finally:
                stop.set()
                worker.join()

    def test_one_collection_independent_editions_and_handoff(self):
        options = ["--config", "examples/service.json"]
        self.cli("init", *options)
        result = self.cli("once", *options, "--at", AT)
        self.assertIn("Atlas", result["news"]["editions"][0]["markdown"]["ru"])
        self.assertEqual(len(result["news"]["editions"][0]["assessment_ids"]), 3)
        self.assertEqual(len(result["tools"]["editions"][0]["assessment_ids"]), 1)
        self.assertFalse(self.cli("once", *options, "--at", AT)["news"]["editions"])
        with Archive(self.db) as archive:
            self.assertEqual(len(archive.reports("news")), 1)
            self.assertEqual(archive.observations("news"), archive.observations("tools"))
            self.assertEqual(Bot(archive, "news", 101, None).status(at=AT)["delivery"], {"pending": 1})
            with self.assertRaises(PermissionError):
                Bot(archive, "tools", 101, None).status(at=AT)
            self.assertEqual(self.cli("status")["projects"]["tools"]["delivery"], {})

    def test_daily_comparison_after_restart_and_diagnostics(self):
        options = ["--config", "examples/service.json"]
        self.cli("init", *options)
        self.cli("once", *options, "--at", AT)
        tomorrow = [*options, "--at", "2026-12-29T00:01:00Z"]
        result = self.cli("once", *tomorrow)["news"]["daily"]["telegram"]
        orders = result["days"][0]["orders"]
        self.assertEqual(len(orders["baseline"]), 1)
        self.assertEqual(orders["references"], orders["baseline"])
        self.assertEqual(self.cli("once", *tomorrow)["news"]["daily"], {})
        status = self.cli("status")
        self.assertEqual(status["projects"]["news"]["assessments"], {"selected": 3})
        self.assertEqual(status["projects"]["news"]["delivery"], {"pending": 1})
        self.assertEqual(len(status["targets"]), 1)
        self.assertNotIn("Поиск повторов", json.dumps(status, ensure_ascii=False))

    def test_run_uses_project_lanes_without_regranting(self):
        import time

        options = ["--config", "examples/service.json"]
        self.cli("init", *options)
        with Archive(self.db) as archive:
            archive.revoke("tools", "github:atlas")
            archive.ingest(dict(schema=1, mode="live", source="github:atlas", run="seed",
                                observed_at="2025-01-01T00:00:00Z", adapter_revision="seed",
                                items=[dict(external_id="a", source_url="https://example.org/a",
                                            text="Вышел Atlas", primary=True)]))
        worker = subprocess.Popen([sys.executable, "-m", "radar.service", "--db", self.db, "run",
                                   *options], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            end = time.monotonic() + 30
            while worker.poll() is None and time.monotonic() < end:
                status = self.cli("status")
                if status["projects"]["news"]["delivery"] and status["targets"][0]["last_end"]:
                    break
                time.sleep(.2)
        finally:
            if worker.poll() is None:
                worker.terminate()
            output, error = worker.communicate(timeout=30)
        self.assertEqual(worker.returncode, 0, error)
        self.assertIn('"event": "editor"', output)
        self.assertNotIn("Вышел Atlas", output)
        self.assertNotIn("tools", self.cli("status")["projects"])
        self.assertEqual(self.cli("status")["projects"]["news"]["delivery"], {"pending": 1})

    def test_restore_separate_database_replays_later_erasure_revoke_and_delivery(self):
        from radar.api import API
        from radar.models import Models

        options = ["--config", "examples/service.json"]
        self.cli("init", *options)
        self.cli("once", *options, "--at", AT)
        snapshot = self.root / "snapshot.db"
        journal = self.root / "latest.db"
        restored = self.root / "restored.db"
        with Archive(self.db) as archive:
            token = API(archive).issue("news", "reader")
            archive.grant("news", "local")
            archive.ingest(dict(schema=1, mode="archive", source="local", run="seed",
                                observed_at=AT, adapter_revision="seed",
                                items=[dict(external_id="a", text="Отозвано")]))
        self.cli("backup", "--to", snapshot)
        with Archive(self.db) as archive:
            archive.revoke("tools", "github:atlas")
            archive.erase("local", "a")
            with archive.db:
                archive.db.execute("INSERT INTO bot_outages VALUES ('news',101,'github:atlas',?)", (AT,))
                call = archive.db.execute("INSERT INTO model_calls(project,stage,mode,request,provider,amount,cost) "
                                          "VALUES ('news','card','live','r','https://m.example',9,7)").lastrowid
                archive.db.execute("INSERT INTO model_days VALUES (?,'2026-12-28')", (call,))
                archive.db.execute("INSERT INTO model_usage VALUES (?,'m',100,60,5)", (call,))
            bot = Bot(archive, "news", 101, lambda *args: {"message_id": 45}, slots=["12:10"])
            bot.tick(at=AT)
            self.assertEqual(bot.status(at=AT)["delivery"], {"sent": 1})
        self.cli("backup", "--to", journal)
        self.db = snapshot
        self.cli("restore", "--to", restored, "--journal", journal)
        self.assertNotEqual(self.run_cli("restore", "--to", restored, "--journal", journal).returncode, 0)
        with Archive(restored) as archive:
            self.assertEqual(len(archive.observations("news")), 1)
            self.assertEqual(archive.observations("tools"), [])
            self.assertEqual(archive.deletions(), [("local", "a")])
            self.assertEqual([(row["model"], row["cost"], row["cached"]) for row in Models(archive).breakdown("2026-12-28")], [("m", 7, .6)])
            self.assertEqual(archive.db.execute("SELECT gap FROM bot_outages WHERE project='news'").fetchone()[0], AT)
            with self.assertRaises(PermissionError):
                API(archive).call(token, "search_events", {"project": "news"})
            bot = Bot(archive, "news", 101, None)
            with self.assertRaises(PermissionError):
                bot.pause(False)
            with self.assertRaises(PermissionError):
                bot.status(at=AT)
            self.db = restored
            self.cli("apply", *options)
            self.assertEqual(bot.status(at=AT)["delivery"], {"sent": 1})
            self.assertTrue(bot.status(at=AT)["paused"])

    def test_owner_policy_change_requires_apply_and_revokes_removed_project(self):
        options = ["--config", "examples/service.json"]
        self.cli("init", *options)
        config = json.loads((ROOT / "examples/service.json").read_text())
        config["projects"].pop("tools")
        config["projects"]["news"]["budget"] = 0
        config["monitor"] = str(ROOT / "examples/atlas-monitor.json")
        config["projects"]["news"]["editor"] = str(ROOT / "examples/editor.json")
        path = self.root / "settings.json"
        path.write_text(json.dumps(config))
        result = self.run_cli("once", "--config", path, "--at", AT)
        self.assertNotEqual(result.returncode, 0)
        self.cli("apply", "--config", path)
        self.assertEqual(self.cli("once", "--config", path, "--at", AT)["news"]["editions"], [])
        self.assertNotIn("tools", self.cli("status")["projects"])

    def test_new_external_installation_and_fixture_send_require_opt_in(self):
        config = self.root / "external.json"
        config.write_text('{"fixture": false}')
        self.assertNotEqual(self.run_cli("init", "--config", config).returncode, 0)
        self.assertFalse(self.db.exists())
        self.cli("init", "--config", "examples/service.json")
        run = subprocess.run([sys.executable, "-m", "radar.bot", "--db", self.db, "--project", "news",
                              "--user", "101", "--serve"], env={}, text=True, capture_output=True)
        self.assertIn("Доставка из демонстрации", run.stderr)

    def test_refuse_foreign_journal_and_restamping_a_stale_snapshot(self):
        first = self.root / "first.db"
        options = ["--config", "examples/service.json"]
        self.cli("init", *options)
        self.cli("backup", "--to", first)
        self.db = self.root / "pilot2.db"
        second = self.root / "second.db"
        self.cli("init", *options)
        self.cli("backup", "--to", second)
        self.db = first
        output = self.root / "restored.db"
        self.assertNotEqual(self.run_cli("restore", "--to", output, "--journal", second).returncode, 0)
        self.assertFalse(output.exists())
        self.assertNotEqual(self.run_cli("backup", "--to", output).returncode, 0)
        self.assertFalse(output.exists())
