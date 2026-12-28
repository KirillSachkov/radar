from http.client import HTTPConnection
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

from radar import Archive
from radar.api import API


START = "2026-03-01T00:00:00Z"
FIRST = "2026-03-01T01:00:00Z"
AT = "2026-03-01T02:00:00Z"
LATER = "2026-03-01T03:00:00Z"


class ClientTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "pilot.db"
        self.archive = Archive(self.path)
        self.addCleanup(self.archive.db.close)
        self.api = API(self.archive, clock=lambda: AT)
        self.reader = self.api.issue("news", "guest")
        self.writer = self.api.issue("news", "reader", write=True)
        self.second = self.api.issue("desk", "reader", write=True)

    def publish(self, source, *titles, at=FIRST, **options):
        items = [dict(external_id=str(i), source_url=f"https://example.org/{source}/{i}",
                      primary=True, text=title, published_at=at, links=["https://example.org/release"])
                 for i, title in enumerate(titles)]
        self.archive.ingest(dict(schema=1, mode="live", source=source, run=at, observed_at=at,
                                 adapter_revision="fixture:1", items=items, **options))

    def test_source_health_reports_stopped_adapter_without_a_batch_at_cutoff(self):
        from radar.events import moment
        from radar.scheduler import Scheduler

        self.archive.grant("news", "rss")
        self.archive.grant("desk", "private")
        now = FIRST
        queue = Scheduler(self.archive, clock=lambda: moment(now).timestamp())

        def fail(job):
            raise OSError("secret")

        for source in ("rss", "private"):
            queue.schedule(source, attempts=1)
            queue.step(fail)
        args = dict(project="news", at=FIRST)
        row, = self.api.call(self.reader, "source_health", args)["items"]
        target, = row["targets"]
        self.assertEqual((target["last_attempt"], target["status"], target["stopped"]),
                         (FIRST, "adapter_error", True))
        self.assertTrue(row["incomplete"])
        self.assertNotIn("secret", str(row))
        self.assertFalse(self.api.call(self.reader, "source_health", dict(args, at=START))["items"][0]["targets"])
        now = AT
        queue.retry("rss")
        self.assertEqual(self.api.call(self.reader, "source_health", args)["items"], [row])
        current, = self.api.call(self.reader, "source_health", dict(args, at=AT))["items"]
        self.assertFalse(current["targets"][0]["stopped"])

    def test_project_and_time_checked_before_search(self):
        self.archive.grant("news", "rss")
        self.archive.grant("desk", "private")
        self.publish("rss", "Вышел Atlas", "Сбой Beam", start=START, end=FIRST)
        self.publish("rss", at=AT, start=FIRST, end=AT)
        self.publish("private", "Вышел Secret")
        self.publish("rss", "Вышел Future", at=LATER)
        args = dict(project="news", topic="ATLAS", source="rss", start=START)
        result = self.api.call(self.reader, "search_events", args)
        self.assertEqual((result["schema"], result["at"], result["incomplete"]), (1, AT, False))
        event, = result["items"]
        self.assertEqual((event["action"], event["event_at"]), ("release", FIRST))
        evidence, = event["evidence"]
        self.assertEqual(evidence["links"], ["https://example.org/release"])
        self.assertTrue(evidence["version_id"])
        self.assertEqual(result, self.api.call(self.reader, "search_events", dict(args, at=AT)))
        for key in ("", "unknown", self.second):
            with self.assertRaises(PermissionError):
                self.api.call(key, "search_events", args)
        plain = self.api.call(self.reader, "search_events", {"project": "news"})
        self.assertEqual({e["subject"] for e in plain["items"]}, {"atlas", "beam"})
        for extra in (dict(file="/tmp/a"), dict(limit=True), dict(limit=101), dict(at=LATER)):
            with self.assertRaises(ValueError):
                self.api.call(self.reader, "search_events", dict(args, **extra))

    def test_cursor_pins_scope_and_snapshot_but_never_grants_access(self):
        for project in ("desk", "news"):
            self.archive.grant(project, "rss")
        self.publish("rss", "Вышел Atlas", "Вышел Beam")
        args = dict(project="news", limit=1)
        first = self.api.call(self.reader, "search_events", args)
        cursor = first["next_cursor"]
        self.assertTrue(cursor)
        self.publish("rss", "Вышел Coda", at=LATER)
        api = API(self.archive, clock=lambda: LATER)
        page = dict(args, cursor=cursor)
        last = api.call(self.reader, "search_events", page)
        self.assertEqual(last["at"], AT)
        self.assertIsNone(last["next_cursor"])
        self.assertEqual({first["items"][0]["subject"], last["items"][0]["subject"]}, {"atlas", "beam"})
        for token, changes in [(self.writer, {}), (self.second, {"project": "desk"}),
                               (self.reader, {"limit": 2}), (self.reader, {"topic": "Beam"}),
                               (self.reader, {"at": LATER}), (self.reader, {"cursor": cursor + "a"})]:
            with self.assertRaises(ValueError):
                api.call(token, "search_events", dict(page, **changes))
        self.archive.revoke("news", "rss")
        with self.assertRaises(ValueError):
            api.call(self.reader, "search_events", page)
        self.archive.grant("news", "rss")
        with self.assertRaises(ValueError):
            api.call(self.reader, "search_events", page)
        page.update(cursor=api.call(self.reader, "search_events", args)["next_cursor"])
        self.archive.erase("rss", "1")
        with self.assertRaises(ValueError):
            api.call(self.reader, "search_events", page)
        api.revoke("news", "guest")
        with self.assertRaises(PermissionError):
            api.call(self.reader, "search_events", page)

    def evaluate(self, on_saved=None):
        from radar.editor import Editor
        from radar.editor_demo import prepare

        models = prepare(self.archive, "news", FIRST)
        config = json.loads(Path("examples/editor.json").read_text())
        config["profiles"]["tech-news"]["threshold"] = 10
        result = Editor(self.archive, models, config).run("news", at=FIRST, on_saved=on_saved)
        return next(a for a in result["assessments"] if a.get("purpose") == "telegram")

    def test_decisions_original_links_disagreement_and_ideas(self):
        from radar.delivery import Delivery

        delivery = Delivery(self.archive, "news", 42, None)
        item = self.evaluate(delivery.on_saved)
        delivery.pause(True)
        self.archive.grant("news", "rss")
        self.publish("rss", "Atlas не вышел", at=AT)
        args = dict(project="news", topic="редактура", profile="telegram")
        event, = self.api.call(self.reader, "search_events", args)["items"]
        self.assertEqual(event["event_id"], item["event_id"])
        self.assertFalse(self.api.call(self.reader, "search_events", dict(args, profile="other"))["items"])
        idea, = self.api.call(self.reader, "list_ideas", args)["items"]
        self.assertEqual(idea["revision"], item["revision"])
        self.assertIn("Ракурс", idea["cards"]["ru"])
        self.assertEqual(idea["audience"]["examples"], [])
        self.assertIn("Нет похожих", idea["audience"]["reason"])
        edition, = self.api.call(self.reader, "list_editions", args)["items"]
        self.assertEqual([j["assessment_id"] for j in edition["assessments"]], [item["assessment_id"]])
        explain = dict(project="news", event_id=item["event_id"])
        view = self.api.call(self.reader, "explain_event", explain)
        release, denial = view["items"]
        self.assertEqual(denial["action"], "denial")
        self.assertTrue(denial["disagreement"])
        self.assertEqual(denial["previous_change_id"], release["change_id"])
        self.assertEqual(len(release["assessments"]), 3)
        refusal, = [j for j in release["assessments"] if j["status"] == "rejected"]
        self.assertEqual(refusal["stage"], "threshold")
        snapshot, = self.api.call(self.reader, "explain_event", dict(
            project="news", assessment_id=item["assessment_id"]))["items"]
        self.assertEqual(snapshot["assessments"], [idea])
        self.assertIsNone(idea["delivery"])
        owner = self.api.issue("news", "42")
        owned, = self.api.call(owner, "list_ideas", args)["items"]
        self.assertEqual(owned["delivery"]["status"], "paused")
        self.assertNotIn("demo.invalid", json.dumps(view))
        self.assertFalse(self.api.call(self.second, "explain_event", dict(explain, project="desk"))["items"])
        from radar.events import Events

        Events(self.archive).merge("news", release["evidence"][0]["fact_id"], denial["evidence"][0]["fact_id"],
                                   at=AT, reason="Пример корректировки")
        merged, = self.api.call(self.reader, "explain_event", dict(
            project="news", assessment_id=item["assessment_id"]))["items"]
        self.assertEqual(merged["assessments"][0]["change"]["change_id"], release["change_id"])
        self.assertEqual(merged["history"][0]["reason"], "Пример корректировки")
        self.archive.revoke("news", "demo:video")
        self.assertFalse(self.api.call(self.reader, "list_ideas", args)["items"])
        self.assertNotIn("video.example.org", json.dumps(self.api.call(self.reader, "explain_event", explain)))

    def test_comparison_and_coverage_include_empty_and_failed_intervals(self):
        for source in ("rss", "git", "unknown"):
            self.archive.grant("news", source)
        self.publish("rss", "Вышел Beam", "Вышел Atlas", start=START, end=FIRST)
        self.publish("rss", at=AT, status="failure", limitation="budget", next_cursor="PRIVATE",
                     start=FIRST, end=AT)
        self.publish("git", "Вышел Atlas", at=AT, start=FIRST, end=AT)
        args = dict(project="news", source="rss", start=START)
        result = self.api.call(self.reader, "source_health", args)
        health, = result["items"]
        self.assertTrue(result["incomplete"])
        self.assertEqual(health["last_success"], FIRST)
        self.assertEqual(health["lag_seconds"], 3600)
        self.assertEqual(health["unknown"], [[FIRST, AT]])
        self.assertEqual(health["attempts"][-1]["limitation"], "budget")
        self.assertNotIn("PRIVATE", json.dumps(result))
        other, = self.api.call(self.reader, "source_health", dict(args, source="unknown"))["items"]
        self.assertEqual(other["unknown"], [[START, AT]])
        self.assertTrue(self.api.call(self.reader, "search_events", args)["incomplete"])
        comparison, = self.api.call(self.reader, "compare_sources", args)["items"]
        self.assertEqual((comparison["changes"], comparison["unique"], comparison["overlap"]), (2, 1, 1))
        self.assertEqual(comparison["coverage"], 1)
        self.assertIsNone(comparison["median_lead_seconds"])
        self.assertEqual(comparison["examples"][1]["lead_seconds"], 3600)
        self.assertIn("https://example.org/rss/", comparison["examples"][0]["url"])
        before, = self.api.call(self.reader, "compare_sources", dict(args, at=FIRST, topic="Atlas"))["items"]
        self.assertEqual((before["changes"], before["unique"]), (1, 1))

    def test_feedback_requires_write_permission_and_survives_retries_per_project(self):
        item = self.evaluate()
        self.archive.grant("desk", "demo:video")
        mark = dict(project="news", key="click1", assessment_id=item["assessment_id"], action="save")
        with self.assertRaises(PermissionError):
            self.api.call(self.reader, "feedback", mark)
        with self.assertRaises(PermissionError):
            self.api.call(self.second, "feedback", dict(mark, project="desk"))
        with self.assertRaises(ValueError):
            self.api.call(self.writer, "feedback", dict(mark, at=FIRST))
        self.assertTrue(self.api.call(self.writer, "feedback", mark)["applied"])
        self.assertFalse(self.api.call(self.writer, "feedback", mark)["applied"])
        with self.assertRaises(ValueError):
            self.api.call(self.writer, "feedback", dict(mark, action="late"))
        self.api.call(self.writer, "set_learning", dict(project="news", key="off", enabled=False))
        result = self.api.call(self.writer, "list_feedback", {"project": "news"})
        self.assertFalse(result["learning"])
        save, = result["items"]
        self.assertEqual((save["action"], save["at"], save["assessment_id"]), ("save", AT, item["assessment_id"]))
        for token, project in ((self.reader, "news"), (self.second, "desk")):
            other = self.api.call(token, "list_feedback", {"project": project})
            self.assertTrue(other["learning"])
            self.assertFalse(other["items"])
        self.api.call(self.writer, "feedback", dict(mark, key="undo", undo=True))
        self.assertFalse(self.api.call(self.writer, "feedback", mark)["applied"])
        self.assertFalse(self.api.call(self.writer, "list_feedback", {"project": "news"})["items"])
        self.archive.erase("demo:video", "demo")
        with self.assertRaises(PermissionError):
            self.api.call(self.writer, "feedback", mark)

    def server(self):
        cmd = [sys.executable, "-m", "radar.api", "--db", str(self.path), "serve", "--port", "0"]
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, 5)
        self.addCleanup(process.terminate)
        return int(process.stdout.readline())

    def request(self, port, token, operation, args):
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            connection.request("POST", f"/v1/{operation}", json.dumps(args), headers)
            response = connection.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_http_and_operator_commands(self):
        self.publish("rss", "Вышел Atlas")
        self.archive.grant("desk", "rss")
        cmd = [sys.executable, "-m", "radar.api", "--db", str(self.path)]
        token = subprocess.check_output(cmd + ["issue", "desk", "client"], text=True).strip()
        port = self.server()
        args = dict(project="desk", at=AT)
        status, data = self.request(port, token, "search_events", args)
        self.assertEqual(status, 200)
        self.assertEqual(data["items"][0]["subject"], "atlas")
        self.assertEqual(self.request(port, token, "search_events", dict(args, project="news"))[0], 403)
        self.assertEqual(self.request(port, token, "search_events", dict(args, url="https://example.org"))[0], 400)
        self.assertEqual(self.request(port, token, "set_learning", dict(project="desk", enabled=False, key="1"))[0], 403)
        subprocess.check_call(cmd + ["revoke", "desk", "client"])
        self.assertEqual(self.request(port, token, "search_events", args)[0], 403)

    def mcp(self, port, *requests):
        def rpc(index, method, **params):
            data = dict(jsonrpc="2.0", method=method, params=params)
            if index:
                data["id"] = index
            return json.dumps(data) + "\n"

        messages = (rpc(1, "initialize", protocolVersion="2025-06-18", capabilities={},
                        clientInfo={"name": "desk", "version": "1"}) + rpc(None, "notifications/initialized")
                    + "".join(rpc(i, method, **params) for i, (method, params) in enumerate(requests, 2)))
        env = dict(os.environ, RADAR_TOKEN=self.writer)
        cmd = [sys.executable, "-m", "radar.mcp", "--port", str(port)]
        return subprocess.check_output(cmd, env=env, input=messages, text=True, timeout=10)

    def test_video_angle_is_excluded_before_bot_api_and_mcp(self):
        from radar.bot import Bot
        from radar.editor import Editor
        from radar.editor_demo import fixture, prepare

        models = prepare(self.archive, "news", FIRST)
        config = json.loads(Path("examples/editor.json").read_text())
        pitches = iter(["Сделайте видео про новый инструмент", "Стоит записать обзор для YouTube"])

        def suggest(route, body):
            data = fixture(route, body)
            message = data["choices"][0]["message"]
            answer = json.loads(message["content"])
            for block in answer.get("blocks", []):
                if block["id"] == "angle":
                    block["content"] = next(pitches)
            message["content"] = json.dumps(answer)
            return data

        models.transport = suggest
        sent = []
        bot = Bot(self.archive, "news", 101, lambda method, payload: sent.append(payload) or {"message_id": 1})
        profiles = {name: config["profiles"]["telegram"] for name in ("telegram", "second")}
        result = Editor(self.archive, models, {"profiles": profiles}).run("news", at=FIRST, on_saved=bot.on_saved)
        self.assertEqual([a["reason"] for a in result["assessments"]], ["outside_scope"] * 2)
        self.assertFalse(result["editions"])
        self.assertFalse(bot.status(at=AT)["delivery"])
        bot.tick(at="2026-03-01T07:00:00Z")
        self.assertFalse(sent)
        args = dict(project="news", at=AT)
        self.assertFalse(self.api.call(self.reader, "list_ideas", args)["items"])
        raw = self.mcp(self.server(), ("tools/call", dict(name="list_ideas", arguments=args)))
        self.assertFalse(json.loads(raw.splitlines()[-1])["result"]["structuredContent"]["items"])

    def test_stdio_mcp_uses_http_credentials_for_every_call(self):
        item = self.evaluate()
        port = self.server()
        args = dict(project="news", at=AT)
        mark = dict(project="news", action="save", key="1", assessment_id=item["assessment_id"])
        self.assertEqual(self.request(port, self.writer, "feedback", mark)[0], 200)

        raw = self.mcp(port, ("tools/list", {}), ("tools/call", dict(name="list_ideas", arguments=args)),
                       ("tools/call", dict(name="feedback", arguments=mark)),
                       ("tools/call", dict(name="feedback", arguments=dict(mark, key="2", undo=True))),
                       ("tools/call", dict(name="search_events", arguments=dict(project="desk"))),
                       ("tools/call", dict(name="research", arguments=dict(project="news"))))
        init, catalog, ideas, repeat, undo, denied, unknown = map(json.loads, raw.splitlines())
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({tool["name"] for tool in catalog["result"]["tools"]}, {
            "search_events", "explain_event", "list_editions", "list_ideas", "compare_sources",
            "source_health", "list_feedback", "feedback", "set_learning"})
        self.assertEqual(ideas["result"]["structuredContent"], self.request(port, self.writer, "list_ideas", args)[1])
        self.assertFalse(repeat["result"]["structuredContent"]["applied"])
        self.assertTrue(undo["result"]["structuredContent"]["applied"])
        self.assertTrue(denied["result"]["isError"])
        self.assertEqual(unknown["error"]["code"], -32602)
        self.assertFalse(self.request(port, self.writer, "list_feedback", dict(project="news"))[1]["items"])
        self.assertNotIn(self.writer, raw)

    def test_second_project_example_one_source_independent_profiles_and_marks(self):
        path = self.path.with_name("demo.db")
        cmd = [sys.executable, "-m", "radar.api_demo", str(path)]
        subprocess.check_call(cmd)
        with Archive(path) as archive:
            api = API(archive, clock=lambda: AT)
            news = api.issue("news", "reader", write=True)
            desk = api.issue("desk", "reader", write=True)
            self.assertEqual(len(archive.observations("desk")), 1)
            self.assertEqual(archive.observations("desk"), archive.observations("news"))
            first, = api.call(news, "list_editions", {"project": "news"})["items"]
            second, = api.call(desk, "list_editions", {"project": "desk"})["items"]
            self.assertEqual([j["profile"] for j in first["assessments"]], ["tech-news"])
            self.assertEqual([j["profile"] for j in second["assessments"]], ["tools"])
            for token, project, edition, action in ((desk, "desk", second, "save"), (news, "news", first, "write")):
                job, = edition["assessments"]
                self.assertFalse(any(c.get("cached") for c in job["calls"]))
                api.call(token, "feedback", dict(project=project, key="1", action=action,
                                                 assessment_id=job["assessment_id"]))
            self.assertEqual(api.call(desk, "list_feedback", {"project": "desk"})["items"][0]["action"], "save")
