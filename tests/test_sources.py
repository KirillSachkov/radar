"""One independent target per window. No credentials or external I/O."""
import json
import unittest

from radar.archive import Archive
from radar.horizon import ROOT
from radar.sources import collect
from radar.models import Models

EXAMPLES = json.loads((ROOT / "examples/sources.json").read_text())
START = "2026-12-27T00:00:00Z"
END = "2026-12-28T00:00:00Z"


def replay(name, start=START, end=END, **overrides):
    options = {**EXAMPLES[name], **overrides}
    return collect(source=name, run=end, start=start, end=end, **options)


class Sources(unittest.TestCase):
    def test_operator_confirms_feed_and_release_body_for_urgent_delivery(self):
        from radar.events import Events
        from radar.editor_demo import fixture
        from radar.models import Route
        from radar.service import edit
        from radar.bot import Bot

        at = "2026-12-27T12:05:00Z"
        release = EXAMPLES["releases"]["fixtures"][0]["json"][0]
        feeds = {"rss": [{"text": EXAMPLES["rss"]["fixtures"][0]["text"].replace(
            "Анонс", "Atlas outage").replace("</item>", "<primary>true</primary></item>")}],
                 "releases": [{"json": [dict(release, body="Opened access", primary=True)]}]}
        with Archive(":memory:") as archive:
            route = Route("https://demo.invalid/v1", "fixture", "fixture", 1, 1)
            models = Models(archive, text=[route], transport=fixture)
            models.budgets(1000000, {"news": 1000000})
            for name, responses in feeds.items():
                for trusted in (False, True):
                    source = f"{name}-{trusted}"
                    archive.grant(source, source)
                    config = dict(EXAMPLES[name]["config"], trusted_primary=trusted)
                    packet = collect(source=source, run=at, start=START, end=at, config=config, fixtures=responses)
                    archive.ingest(packet)
                    change, = [c for c in Events(archive).pending(source, at=at, assessed=set())
                               if c["action"] in ("outage", "access")]
                    self.assertEqual(change["confirmed"], trusted)
                    self.assertEqual(change["urgent"], trusted)
                    if trusted:
                        self.assertEqual(change["event_at"], "2026-12-27T12:00:00Z")
                        archive.grant("news", source)
                        models.allow("news", source, providers=[route.url])
            edit(archive, "news", models, {"profiles": {"tech-news": {"purpose": "urgent", "topic_dedup": False}}}, at, 1)
            sent = []
            Bot(archive, "news", 1, lambda _, payload: sent.append(payload)).tick(at=at)
            self.assertEqual([p["disable_notification"] for p in sent], [False, False])

    def test_release_dates_are_distinct_from_daily_chart_observations(self):
        with Archive(":memory:") as archive:
            for name in ("trending", "releases"):
                archive.grant("owner", name)
                self.assertEqual(archive.ingest(replay(name))["status"], "success")
            archive.ingest(replay("trending", END, "2026-12-29T00:00:00Z"))
            charts = archive.observations("owner", source="trending")
            self.assertEqual(len(charts), 2)
            self.assertEqual(charts[0]["publication_id"], charts[1]["publication_id"])
            self.assertTrue(all(c["time_kind"] == "chart" and c["published_at"] is None for c in charts))
            releases = archive.observations("owner", source="releases")
            self.assertEqual([r["external_id"] for r in releases], ["42", "41"])
            self.assertEqual(releases[0]["published_at"], "2026-12-27T12:00:00Z")
            self.assertEqual(releases[0]["metadata"]["tag"], "v2")

    def test_only_authorized_public_https_within_limits(self):
        cfg = EXAMPLES["releases"]["config"]
        for options, fixtures, error in [
            ({"allow_collect": False}, [], "allow_collect"),
            ({"allow_store": False}, [], "allow_store"),
            ({}, None, "allow_network"),
            ({"max_bytes": 4}, [{"text": "12345"}], "size_limit"),
            ({"timeout": 1}, [{"elapsed": 2}], "timeout"),
            ({}, [{"status_code": 302, "headers": {"location": "https://127.0.0.1/"}}], "unsafe_url"),
            ({}, [{"status_code": 302, "headers": {"location": "file:///etc/hosts"}}], "unsafe_url"),
            ({}, [{"addresses": ["93.184.216.34", "10.0.0.1"]}], "unsafe_url"),
            ({}, [{"status_code": 429, "headers": {"retry-after": "23"}}], "http_429"),
        ]:
            with self.subTest(error=error):
                packet = replay("releases", config={**cfg, **options}, fixtures=fixtures)
                self.assertIn(packet["status"], ("blocked", "failure"))
                self.assertEqual(packet["limitation"], error)
                if error == "http_429":
                    self.assertEqual(packet["retry_after"], "23")

    def test_signature_is_a_link_and_never_replaces_telegram_identity(self):
        with Archive(":memory:") as archive:
            archive.grant("owner", "telegram")
            report = archive.ingest(replay("telegram"))
            rows = archive.observations("owner")
            self.assertEqual(report["accepted"], 3)
            self.assertEqual([r["external_id"] for r in rows], ["31", "32", "33"])
            self.assertEqual(rows[1]["source_url"], "https://t.me/demochannel/32")
            self.assertEqual(rows[1]["links"], ["https://example.org/sign", "https://example.org/32"])
            self.assertEqual(rows[1]["preview"], {"first": "31", "last": "33"})
        self.assertEqual(replay("telegram", fixtures=[{"text": "<html></html>"}])["status"], "empty")

    def test_discussion_and_original_remain_linked_with_limited_comments(self):
        for name, count in (("subreddit", 1), ("reddit-user", 1), ("hn", 5)):
            with self.subTest(name=name):
                packet = replay(name)
                self.assertEqual(packet["status"], "success", packet)
                item, = packet["items"]
                self.assertEqual(item["original_url"], "https://example.org/article")
                self.assertIn(item["discussion_url"], item["links"])
                self.assertEqual(len(item["comments"]), count)
                if name != "hn":
                    self.assertEqual(item["comments"][0]["text"], "Ответ 2")

    def test_charts_filtered_by_language_and_account_event(self):
        for period in ("weekly", "monthly"):
            item, = replay(period)["items"]
            self.assertEqual(item["metadata"]["trending_period"], period)
            self.assertEqual(item["metadata"]["stars_period"], 75)
        event, = replay("events")["items"]
        self.assertEqual(event["metadata"]["event_type"], "PushEvent")
        self.assertEqual(event["metadata"]["repo_id"], 77)
        self.assertEqual(event["metadata"]["head"], "123")

    def test_bluesky_independent_target_filters_and_origins(self):
        feed, = replay("bsky-user")["items"]
        search, = replay("bsky-search")["items"]
        self.assertEqual(feed["external_id"], search["external_id"])
        self.assertEqual(feed["metadata"]["likes"], 5)
        self.assertEqual(feed["matched_by"], "demo.example")
        self.assertEqual(search["matched_by"], "demo")

    def test_search_distinguishes_indexing_aggregator_and_publisher(self):
        article, = replay("gdelt")["items"]
        self.assertEqual(article["metadata"]["domain"], "example.org")
        self.assertEqual(article["time_kind"], "indexed")
        self.assertIsNone(article["published_at"])
        self.assertEqual(article["indexed_at"], "2026-12-27T11:00:00Z")
        story, = replay("google-news")["items"]
        self.assertEqual(story["metadata"]["source_name"], "Газета")
        self.assertEqual(story["source_url"], "https://news.google.com/rss/articles/42")
        self.assertEqual(story["original_url"], "https://example.org/article")
        cfg = EXAMPLES["google-news"]["config"]
        unresolved, = replay("google-news", config={**cfg, "resolve_original": False})["items"]
        self.assertIsNone(unresolved["original_url"])

    def test_feed_full_text_and_extraction_failures(self):
        atom, = replay("atom")["items"]
        self.assertEqual(atom["text"], "Весь материал")
        summary, = replay("rss")["items"]
        self.assertTrue(summary["incomplete"])
        self.assertEqual(summary["external_id"], "article")
        for mode in ("trafilatura", "firecrawl", "outcrawl", "specstream"):
            with self.subTest(mode=mode):
                row, = replay(mode)["items"]
                self.assertIn("Полный текст", row["text"])
                self.assertFalse(row["incomplete"])
                feed = EXAMPLES[mode]["fixtures"][0]
                incomplete, = replay(mode, fixtures=[feed, {"status_code": 503}])["items"]
                self.assertTrue(incomplete["incomplete"])
                self.assertEqual(incomplete["text"], "Анонс")

    def test_x_profile_search_and_apify_replies(self):
        for mode in ("x-user", "x-search"):
            with self.subTest(mode=mode):
                packet = replay(mode)
                self.assertEqual(packet["status"], "success", packet)
                story, = packet["items"]
                self.assertEqual(story["external_id"], "37")
                reply, = story["comments"]
                self.assertEqual(reply["text"], "Ответ")
                self.assertEqual(reply["score"], 3)

    def test_paid_requests_never_fall_back_or_expand_without_budget(self):
        with Archive(":memory:") as archive:
            archive.grant("demo", "x-user")
            ledger = Models(archive)
            ledger.allow("demo", "x-user", providers=["https://api.apify.com"])
            ledger.budgets(7, {"demo": 7})
            cfg = {**EXAMPLES["x-user"]["config"], "project": "demo", "price": 7}
            packet = replay("x-user", config=cfg, models=ledger)
            self.assertEqual(ledger.usage("demo")["remaining"], 0)
            self.assertEqual(ledger.usage("demo")["held"], 0)
            report = archive.ingest(packet)
            self.assertEqual(report["limitation"], "budget")
            self.assertEqual(report["access"], "fixture")
        self.assertEqual(packet["limitation"], "budget")
        self.assertEqual(packet["items"][0]["comments"], [])
        self.assertEqual(packet["status"], "partial_failure")
        disabled = {**cfg, "allow_processor": False}
        self.assertEqual(replay("x-user", config=disabled)["limitation"], "allow_processor")
        keyless = {**cfg, "allow_network": True, "allow_hosts": ["api.apify.com"],
                   "key_env": "RADAR_EXAMPLE_MISSING"}
        self.assertEqual(replay("x-user", config=keyless, fixtures=None)["limitation"], "missing_key")

    def test_isolated_browser_and_optional_financial_provider(self):
        story, = replay("x-browser")["items"]
        self.assertEqual(story["source_url"], "https://x.com/demo/status/37")
        row, = replay("openbb-news")["items"]
        self.assertEqual(row["metadata"]["symbols"], ["DEMO"])
        self.assertEqual(row["metadata"]["provider"], "yfinance")
        news, filing = replay("openbb-filings")["items"]
        self.assertEqual(filing["metadata"]["provider"], "sec")
        self.assertEqual(filing["precision"], "day")
        self.assertEqual(news["precision"], "second")
        for mode, reason in (("x-browser", "missing_session"), ("openbb-news", "missing_openbb")):
            config = dict(EXAMPLES[mode]["config"], allow_network=True, allow_hosts=["gateway.invalid"])
            del config["gateway"]
            self.assertEqual(replay(mode, config=config, fixtures=None)["limitation"], reason)
        wrong = dict(EXAMPLES["x-browser"]["config"], settings={"keywords": ["demo"], "mode": "playwright"})
        self.assertEqual(replay("x-browser", config=wrong)["limitation"], "requires_apify")

    def test_denial_per_mode_keeps_cursor_and_does_not_log_provider_content(self):
        for name in EXAMPLES:
            with self.subTest(name=name), Archive(":memory:") as archive:
                archive.grant("owner", name)
                failed = replay(name, fixtures=[{"status_code": 403, "text": "PRIVATE"}] * 5)
                self.assertEqual(failed["status"], "blocked", failed)
                self.assertNotIn("PRIVATE", str(failed))
                self.assertEqual(archive.ingest(failed)["received"], 0)
                self.assertIsNone(archive.cursor(name))

    def test_unknown_disabled_and_retired_targets_do_not_start_another_source(self):
        for kind, settings, reason in [
            ("github", {"type": "trending", "enabled": False}, "one_target_required"),
            ("ossinsight", {}, "retired_ossinsight"),
            ("unknown_service", {}, "invalid_source"),
            ("telegram", {"channels": [{"channel": "one"}, {"channel": "two"}]}, "one_target_required"),
        ]:
            with self.subTest(kind=kind):
                cfg = dict(EXAMPLES["events"]["config"], kind=kind, settings=settings)
                self.assertEqual(replay("events", config=cfg)["limitation"], reason)

    def test_gateway_requires_operator_token_and_allowed_target(self):
        import io
        from radar.source_gateway import Gateway

        rule = {"method": "news.company", "symbol": "DEMO", "provider": "yfinance", "limit": 5}
        calls = []

        def provider(method, params):
            calls.append(method)
            return [{"title": "Article"}]

        app = Gateway("fixture", [rule], provider)
        for token, symbol, expected in (("", "DEMO", "403"), ("fixture", "OTHER", "403"),
                                        ("fixture", "DEMO", "200")):
            body = json.dumps({"method": "news.company", "params": {
                "symbol": symbol, "provider": "yfinance", "limit": 3}}).encode()
            status = []
            result = app({"HTTP_AUTHORIZATION": "Bearer " + token, "REQUEST_METHOD": "POST",
                          "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body)},
                         lambda code, headers: status.append(code))
            self.assertTrue(status[0].startswith(expected))
            if expected == "200":
                self.assertEqual(json.loads(b"".join(result)), [{"title": "Article"}])
        self.assertEqual(calls, ["news.company"])

    def test_allowed_https_redirect_is_rechecked_before_connect_and_keyless_feed_survives(self):
        from unittest.mock import patch
        feed = EXAMPLES["firecrawl"]
        config = dict(feed["config"], allow_network=True,
                      allow_hosts=["demo.invalid", "api.firecrawl.dev", "example.org", "denied.invalid"],
                      key_env="RADAR_EXAMPLE_MISSING")
        public = [(2, 1, 6, "", ("93.184.216.34", 443))]
        private = [(2, 1, 6, "", ("127.0.0.1", 443))]
        with (patch("socket.getaddrinfo", return_value=public) as dns,
              patch("http.client.HTTPSConnection.connect") as connect,
              patch("http.client.HTTPSConnection.request") as send,
              patch("http.client.HTTPSConnection.getresponse") as response):
            response.return_value.status = 200
            response.return_value.getheader.side_effect = lambda name, default=None: default
            response.return_value.read.return_value = feed["fixtures"][0]["text"].encode()
            packet = replay("firecrawl", config=config, fixtures=None)
            self.assertEqual(send.call_count, 1)
            self.assertTrue(packet["items"][0]["incomplete"])
            self.assertEqual(packet["limitation"], "missing_key")
            response.return_value.status = 302
            response.return_value.getheader.side_effect = lambda name, default=None: (
                "https://denied.invalid/" if name == "location" else default)
            dns.side_effect = [public, private]
            denied = replay("firecrawl", config=config, fixtures=None)
            self.assertEqual(denied["limitation"], "unsafe_url")
            self.assertEqual(send.call_count, 2)
            connect.assert_not_called()

    def test_chart_native_id_uses_the_replay_day(self):
        chart, = replay("trending")["items"]
        self.assertIn("2026-12-28:", chart["horizon_id"])
        next_day, = replay("trending", END, "2026-12-29T00:00:00Z")["items"]
        self.assertIn("2026-12-29:", next_day["horizon_id"])

    def test_denied_article_destination_and_provider_uncertainty(self):
        external = EXAMPLES["firecrawl"]
        feed, article = external["fixtures"]
        unsafe = {"text": feed["text"].replace("example.org", "127.0.0.1")}
        with Archive(":memory:") as archive:
            archive.grant("demo", "firecrawl")
            models = Models(archive)
            models.allow("demo", "firecrawl", providers=["https://api.firecrawl.dev/v2/scrape"])
            models.budgets(30, {"demo": 30})
            cfg = dict(external["config"], project="demo", price=10)
            blocked = replay("firecrawl", config=cfg, models=models, fixtures=[unsafe, article])
            self.assertEqual(blocked["limitation"], "unsafe_url")
            self.assertEqual(models.usage("demo")["remaining"], 30)
            failed = replay("firecrawl", config=cfg, models=models, fixtures=[feed, {"status_code": 503}])
            self.assertEqual(failed["status"], "partial_failure")
            self.assertEqual(models.usage("demo")["held"], 10)
            retry = replay("firecrawl", config=cfg, models=models, end="2026-12-28T00:10:00Z")
            self.assertEqual(retry["limitation"], "unknown")
            self.assertTrue(retry["items"][0]["incomplete"])
            self.assertEqual(models.usage("demo")["remaining"], 20)

    def test_apify_feed_respects_lower_configured_limit(self):
        mode = EXAMPLES["x-user"]
        fixtures = json.loads(json.dumps(mode["fixtures"]))
        fixtures[2]["json"].append(dict(fixtures[2]["json"][0], id="tweet-100"))
        settings = dict(mode["config"]["settings"], fetch_limit=1, fetch_reply_text=False)
        packet = replay("x-user", fixtures=fixtures, config=dict(mode["config"], settings=settings))
        self.assertEqual(len(packet["items"]), 1)
