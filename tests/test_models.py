import tempfile
import unittest
from pathlib import Path

from radar import Archive
from radar.models import Models, Route
from tests.test_archive import packet


URL = "https://texts.example/v1"
ALT = "https://backup.example/v1"
AT = "2026-12-28T11:00:00Z"


def reply():
    return {"choices": [{"message": {"content": "новость"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


def route(url=URL, **options):
    return Route(url, "editor-v1", "fixture", **{
        "input_price": 1, "output_price": 2, "max_tokens": 10, **options})


class ModelsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "radar.db"
        self.archive = Archive(self.path)
        self.addCleanup(self.archive.db.close)
        self.archive.grant("A", "rss:demo")
        self.archive.ingest(packet())
        self.calls = []
        self.models = Models(self.archive, text=[route(), route(ALT)], transport=self.transport)
        self.models.budgets(10000, {"A": 8000})

    def transport(self, config, body):
        self.calls.append((config, body))
        return reply()

    def ask(self, client=None, version=1, **overrides):
        return (client or self.models).complete("A", [version], **{
            "instruction": "Кратко", "stage": "summary", "at": AT, **overrides})

    def test_explicit_processor_permission_before_send_and_cache(self):
        self.assertEqual(self.ask()["status"], "denied")
        self.assertFalse(self.calls)
        self.models.allow("A", "rss:demo", providers=[ALT])
        self.assertEqual(self.ask()["value"], "новость")
        self.assertTrue(self.ask()["cached"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0].url, ALT)
        self.assertIn("first", self.calls[0][1]["messages"][1]["content"])
        self.models.allow("A", "rss:demo")
        self.assertEqual(self.ask()["status"], "denied")
        self.models.allow("A", "rss:demo", providers=[ALT])
        self.assertFalse(self.ask()["cached"])
        self.archive.revoke("A", "rss:demo")
        self.assertEqual(self.ask()["status"], "denied")
        self.assertEqual(len(self.calls), 2)

    def test_project_and_shared_caps_are_atomic_across_workers(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        self.models.allow("A", "rss:demo", providers=[URL])
        self.models.budgets(10000, {"A": 1})
        self.assertEqual(self.ask()["status"], "budget")
        self.models.budgets(1, {"A": 10000})
        self.assertEqual(self.ask()["status"], "budget")
        self.models.budgets(10000, {"A": 10000})
        unknown = Models(self.archive, text=[route(input_price=None)], transport=self.transport)
        self.assertEqual(self.ask(unknown)["status"], "unpriced")
        self.assertFalse(self.calls)
        started, finish = Event(), Event()

        def pause(config, body):
            started.set()
            finish.wait(3)
            return self.transport(config, body)

        def worker():
            with Archive(self.path) as archive:
                return self.ask(Models(archive, text=[route()], transport=pause))

        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(worker)
            try:
                self.assertTrue(started.wait(2))
                held = self.models.usage("A")["held"]
                self.assertGreater(held, 10)
                self.models.budgets(held, {"A": held})
                self.assertEqual(self.ask(version=2)["status"], "budget")
            finally:
                finish.set()
            self.assertEqual(result.result()["status"], "ok")
        self.assertEqual(len(self.calls), 1)
        usage = self.models.usage("A")
        self.assertEqual(usage["remaining"], held-7)
        self.assertEqual(usage["shared_remaining"], held-7)
        self.assertEqual(usage["stages"], [{"stage": "summary", "mode": "live",
                                            "tokens": 5, "cost": 7, "held": 0}])

    def test_timeout_remains_reserved_across_restart_and_fallback_until_settled(self):
        def timeout(config, body):
            self.calls.append(config.url)
            raise TimeoutError

        self.models.allow("A", "rss:demo", providers=[URL, ALT])
        self.models.transport = timeout
        result = self.ask()
        self.assertEqual(result["status"], "unknown")
        with Archive(self.path) as archive:
            client = Models(archive, text=[route(ALT)], transport=self.transport)
            self.assertEqual(self.ask(client), result)
            self.assertEqual(self.calls, [URL])
            self.assertGreater(client.usage("A")["held"], 0)
            client.settle(result["id"], cost=0)
            with self.assertRaises(ValueError):
                client.settle(result["id"], cost=0)
            self.assertEqual(self.ask(client)["status"], "ok")

    def test_fixed_price_source_calls_require_grants_price_and_both_limits(self):
        m = Models(self.archive)
        def reserve(amount):
            return m.reserve("A", "rss:demo", provider=URL, stage="extract",
                             mode="archive", amount=amount, request_id="job-1")
        self.assertEqual(reserve(8)["status"], "denied")
        m.allow("A", "rss:demo", providers=[URL])
        self.assertEqual(reserve(None)["status"], "unpriced")
        self.assertEqual(reserve(9000)["status"], "budget")
        result = reserve(8)
        self.assertEqual(result["status"], "reserved")
        self.assertEqual(reserve(8)["status"], "unknown")
        m.settle(result["id"], cost=5)
        self.assertEqual(m.usage("A")["remaining"], 7995)

    def test_paid_truncation_checks_fallback_rights_and_remaining_budget(self):
        def truncated(config, body):
            data = self.transport(config, body)
            if config.url == URL:
                data["choices"][0]["finish_reason"] = "length"
            return data

        self.models.transport = truncated
        self.models.allow("A", "rss:demo", providers=[URL])
        self.assertEqual(self.ask()["status"], "invalid")
        self.assertEqual(len(self.calls), 1)
        self.models.allow("A", "rss:demo", providers=[URL, ALT])
        self.assertEqual(self.ask()["provider"], ALT)
        self.assertEqual(self.models.usage("A")["remaining"], 7979)
        self.assertEqual(self.models.usage("A")["held"], 0)
        self.models.transport = lambda config, body: {"usage": {"prompt_tokens": -1}}
        self.assertEqual(self.ask(version=2)["status"], "unknown")

    def test_real_transport_request_and_rate_limit_without_network(self):
        from unittest.mock import patch
        import json
        with self.assertRaises(ValueError):
            route("http://insecure.example/")
        with self.assertRaises(ValueError):
            route(timeout=0)
        self.models.allow("A", "rss:demo", providers=[URL])
        config = route(timeout=8, temperature=0.1)
        self.assertNotIn("fixture", repr(config))
        with patch("radar.models.HTTPSConnection") as https:
            connection = https.return_value
            response = connection.getresponse.return_value
            response.status = 429
            response.getheader.return_value = "100"
            client = Models(self.archive, text=[config])
            self.assertEqual(self.ask(client)["status"], "retry")
            self.assertEqual(self.ask(client)["status"], "retry")
            https.assert_called_once_with("texts.example", timeout=8)
            request = connection.request.call_args
            self.assertEqual(request.args[:2], ("POST", "/v1/chat/completions"))
            self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer fixture")
            self.assertEqual(json.loads(request.kwargs["body"])["temperature"], 0.1)
            response.status = 200
            response.read.return_value = json.dumps(reply()).encode()
            self.models.allow("A", "rss:demo", providers=[ALT])
            client = Models(self.archive, text=[route(ALT)])
            self.assertEqual(self.ask(client)["value"], "новость")

    def test_embedding_space_dimension_and_permissions_are_independent(self):
        from unittest.mock import patch
        import json
        config = Route(ALT, "vectors-v1", "fixture", dimensions=2, input_price=1)
        with self.assertRaises(ValueError):
            Models(self.archive, vectors=[route()])
        self.models.allow("A", "rss:demo", providers=[ALT])
        with patch("radar.models.HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.status = 200
            data = {"data": [{"embedding": [0.2]}], "usage": {"prompt_tokens": 2, "total_tokens": 2}}
            response.read.return_value = json.dumps(data).encode()
            client = Models(self.archive, text=[route()], vectors=[config])
            self.assertEqual(client.embed("A", 1, at=AT)["status"], "denied")
            https.assert_not_called()
            self.models.allow("A", "rss:demo", index=True, providers=[ALT])
            self.assertEqual(client.embed("A", 1, at=AT)["status"], "invalid")
            data["data"][0]["embedding"] = [0.2, 0.8]
            response.read.return_value = json.dumps(data).encode()
            self.assertEqual(client.embed("A", 1, at=AT)["value"], [0.2, 0.8])
            self.assertEqual(https.return_value.request.call_args.args[1], "/v1/embeddings")
            self.assertEqual(self.ask(client)["status"], "denied")
            self.assertEqual(client.usage("A")["remaining"], 7996)

    def test_paid_fallback_is_cached_without_buying_primary_again(self):
        def truncated(config, body):
            data = self.transport(config, body)
            if config.url == URL:
                data["choices"][0]["finish_reason"] = "length"
            return data
        self.models.transport = truncated
        self.models.allow("A", "rss:demo", providers=[URL, ALT])
        self.assertEqual(self.ask()["provider"], ALT)
        self.assertTrue(self.ask()["cached"])
        self.assertEqual(len(self.calls), 2)
        self.models.budgets(None, {"A": 8000})
        self.assertEqual(self.ask(version=2)["status"], "budget")
        self.assertEqual(len(self.calls), 2)

    def test_reply_after_revocation_is_charged_but_discarded(self):
        def revoke(config, body):
            self.archive.revoke("A", "rss:demo")
            return reply()
        self.models.transport = revoke
        self.models.allow("A", "rss:demo", providers=[URL])
        self.assertEqual(self.ask()["status"], "denied")
        self.assertEqual(self.models.usage("A")["remaining"], 7993)
