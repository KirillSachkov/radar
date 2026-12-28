"""Public edition outputs, with isolated protocol receivers."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from radar import Archive
from radar.editor import Editor
from radar.editor_demo import prepare
from radar.outputs import Outputs


AT = "2026-12-28T10:00:00Z"
SOURCE = "demo:video"
CONFIG = json.loads((Path(__file__).parents[1] / "examples/editor.json").read_text())


class OutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = Archive(":memory:")
        cls.addClassCleanup(cls.base.db.close)
        models = prepare(cls.base, "news", AT)
        config = dict(CONFIG, languages=["ru", "en"])
        cls.edition, = Editor(cls.base, models, config).run("news", at=AT)["editions"]
        cls.key = cls.edition["edition_id"]

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "radar.sqlite"
        self.archive = Archive(self.database)
        self.addCleanup(self.archive.db.close)
        self.base.db.backup(self.archive.db)
        self.received = []

    def receiver(self, request):
        self.received.append(request)
        return {"status": 200, "body": '{"ok": true}'}

    def hook(self, platform="generic", **settings):
        from radar.outputs import Destination
        route = Destination(platform, f"https://{platform}.example/webhook/send?key=hidden",
                            [SOURCE], settings)
        return Outputs(self.archive, "news", destination=route, receiver=self.receiver)

    def test_local_files_and_bilingual_site_follow_access(self):
        private = Outputs(self.archive, "news")
        folder = private.save(self.key)
        self.assertEqual(next(folder.rglob("horizon-2026-12-28-ru.md")).read_text(),
                         self.edition["markdown"]["ru"])
        self.assertFalse((folder / "site").exists())
        with self.assertRaises(PermissionError):
            private.save(self.key, site=True)
        with self.assertRaises(PermissionError):
            Outputs(self.archive, "other", public_sources=[SOURCE]).save(self.key, site=True)
        public = Outputs(self.archive, "news", public_sources=[SOURCE])
        public.save(self.key, site=True)
        site = folder / "site"
        for lang in ("ru", "en"):
            page, = (site / "_posts").glob(f"2026-12-28-*-{lang}.md")
            self.assertIn("{% raw %}", page.read_text())
            self.assertIn("Atlas", page.read_text())
            self.assertIn(page.stem + ".html", (site / "index.html").read_text())
            self.assertTrue((site / (page.stem + ".html")).exists())
        with Archive(self.database) as other:
            other.revoke("news", SOURCE)
        self.assertFalse(list(folder.rglob("*.md")))
        self.assertNotIn("2026-12-28", (site / "index.html").read_text())
        with self.assertRaises(PermissionError):
            public.save(self.key)

    def test_site_links_each_section_to_its_sources_and_other_languages(self):
        public = Outputs(self.archive, "news", public_sources=[SOURCE])
        site = public.save(self.key, site=True) / "site"
        for lang, other in (("ru", "en"), ("en", "ru")):
            article = (site / f"2026-12-28-{self.key}-{lang}.html").read_text()
            self.assertIn('name="viewport"', article)
            self.assertIn('href="index.html"', article)
            self.assertIn(f'href="2026-12-28-{self.key}-{other}.html"', article)
            self.assertNotIn("<pre", article)
            self.assertNotIn("&lt;a id=", article)
            self.assertNotIn("###", article)
            for profile in ("tech-news", "tools", "telegram"):
                self.assertIn(f'href="#item-{profile}-1"', article)
                self.assertIn(f'id="item-{profile}-1"', article)
            self.assertEqual(article.count('href="https://video.example.org/1"'), 3)
            self.assertIn('href="https://example.org/atlas"', article)

    def test_site_treats_model_markup_and_malformed_tool_links_as_text(self):
        from radar.editor_demo import fixture

        def malicious(route, body):
            data = fixture(route, body)
            message = data["choices"][0]["message"]
            answer = json.loads(message["content"])
            if "blocks" in answer:
                answer["title"] = '<img src=x onerror="alert(1)">'
                answer["blocks"][0]["content"] = '<script>alert(1)</script> [link](javascript:alert(1))'
                message["content"] = json.dumps(answer)
            return data

        with Archive(self.database.parent / "unsafe.sqlite") as db:
            models = prepare(db, "news", AT)
            models.transport = malicious
            item = dict(external_id="second", source_url="https://example.org/doc?a=1&b=2", primary=True,
                        text="Вышел Beam", published_at=AT, links=["https://example.org:bad/tool"])
            db.ingest(dict(schema=1, mode="live", source=SOURCE, run="more", adapter_revision="demo:1",
                           observed_at=AT, items=[item]))
            config = {"profiles": {"tools": dict(CONFIG["profiles"]["tools"], topic_dedup=False)}}
            edition, = Editor(db, models, config).run("news", at=AT)["editions"]
            site = Outputs(db, "news", public_sources=[SOURCE]).save(edition["edition_id"], site=True) / "site"
            html = next(site.glob("*-ru.html")).read_text()
            self.assertIn("&lt;img", html)
            self.assertIn("&lt;script&gt;", html)
            self.assertIn('href="https://example.org/doc?a=1&amp;b=2"', html)
            for unsafe in ("<script", "<img", 'href="javascript:', 'href="https://example.org:bad/tool"'):
                self.assertNotIn(unsafe, html)

    def test_one_authorized_webhook_on_replay_and_no_implicit_network(self):
        from radar.outputs import Destination
        route = Destination("generic", "https://example.org/hook", [SOURCE])
        with self.assertRaises(PermissionError):
            Outputs(self.archive, "news", destination=route).deliver(self.key, "ru")
        with self.assertRaises(PermissionError):
            Outputs(self.archive, "news", receiver=self.receiver).deliver(self.key, "ru")
        denied = Destination("generic", "https://example.org/hook", ["other"])
        with self.assertRaises(PermissionError):
            Outputs(self.archive, "news", destination=denied, receiver=self.receiver).deliver(self.key, "ru")
        outlet = self.hook(request_body={"text": "#{summary}", "lang": "#{language}"})
        result = outlet.deliver(self.key, "ru")
        self.assertEqual(result["status"], "sent")
        self.assertEqual(self.hook().deliver(self.key, "ru")["status"], "duplicate")
        sent, = self.received
        self.assertEqual(sent["method"], "POST")
        payload = json.loads(sent["body"])
        self.assertEqual(payload["lang"], "ru")
        self.assertIn("Atlas", payload["text"])
        log, = outlet.journal()
        self.assertEqual((log["status"], log["access"]), ("sent", "fixture"))
        self.assertNotIn("hidden", str(log))
        self.assertNotIn("Atlas", str(log))
        self.archive.erase(SOURCE, "demo")
        with self.assertRaises(PermissionError):
            outlet.deliver(self.key, "en")

    def test_webhook_formats_fallback_order_and_failure(self):
        for kind in ("feishu", "lark"):
            self.hook(kind, layout="collapsible").deliver(self.key, "ru")
            card = json.loads(self.received[-1]["body"])["card"]
            self.assertEqual(card["schema"], "2.0")
            panels = [e for e in card["body"]["elements"] if e["tag"] == "collapsible_panel"]
            self.assertEqual(len(panels), 3)
        self.hook("dingtalk").deliver(self.key, "ru")
        self.assertIn("Atlas", json.loads(self.received[-1]["body"])["markdown"]["text"])
        self.hook("discord", layout="collapsible").deliver(self.key, "ru")
        payloads = [json.loads(r["body"])["content"] for r in self.received[3:]]
        self.assertTrue(all(0 < len(c) <= 2000 for c in payloads))
        self.assertIn("Atlas", "".join(payloads))
        slack = self.hook("slack", delivery="summary_and_items", overview_position="last",
                          request_body={"text": "#{summary}", "kind": "#{message_kind}", "idx": "#{item_index}"})
        slack.deliver(self.key, "en")
        messages = [json.loads(r["body"]) for r in self.received[-4:]]
        self.assertEqual([m["idx"] for m in messages[:3]], ["3", "2", "1"])
        self.assertEqual(messages[-1]["kind"], "overview")
        slack.deliver(self.key, "en", failure=True)
        self.assertEqual(json.loads(self.received[-1]["body"])["kind"], "failure")

    def test_webhook_filter_get_and_rate_limit(self):
        outlet = self.hook(languages=["en"])
        self.assertEqual(outlet.deliver(self.key, "ru")["status"], "skipped")
        self.assertFalse(self.received)
        outlet.deliver(self.key, "en")
        self.assertEqual(self.received[0]["method"], "GET")

        def limited(request):
            self.received.append(request)
            return {"status": 429, "headers": {"retry-after": "120"}}

        outlet = self.hook("slack", delivery="summary_and_items", request_body={"text": "#{summary}"})
        outlet.receiver = limited
        result = outlet.deliver(self.key, "ru")
        self.assertEqual(result["messages"], ["http_failure", "skipped", "skipped", "skipped"])
        self.assertEqual(len(self.received), 2)
        outlet.receiver = lambda request: {"status": 200, "body": '{"ok":false}'}
        self.assertEqual(outlet.deliver(self.key, "en")["status"], "failed")

    def test_wecom_attachment_and_link_over_4096_bytes(self):
        def robot(request):
            self.received.append(request)
            return {"status": 200, "body": '{"errcode":0,"media_id":"test-file"}'}

        template = dict(msgtype="markdown", markdown={"content": "я" * 2049 + "#{summary}"})
        outlet = self.hook("wecom", request_body=template)
        outlet.receiver = robot
        self.assertEqual(outlet.deliver(self.key, "ru")["status"], "sent")
        upload, card = self.received
        self.assertIn("/webhook/upload_media", upload["url"])
        self.assertIn("Horizon-2026-12-28-ru.md", upload["body"])
        self.assertIn("test-file", card["body"])
        outlet = self.hook("wecom", request_body=template, published_url="https://example.org/#{date}/#{language}")
        outlet.deliver(self.key, "en")
        self.assertEqual(len(self.received), 3)
        card = json.loads(self.received[-1]["body"])["template_card"]
        self.assertEqual(card["card_action"]["url"], "https://example.org/2026-12-28/en")

    def test_mail_commands_only_change_selected_reader(self):
        from radar.outputs import Destination
        from email import message_from_string
        from email.policy import default

        reader = "reader@example.org"
        route = Destination("email", reader, [SOURCE],
                            dict(email_address="editor@example.org", imap_server="imap.example.org",
                                 smtp_server="smtp.example.org"))
        inbox = []

        def mail(request):
            if request["method"] == "IMAP":
                return {"messages": [f"From: {sender}\r\nSubject: {subject}\r\n\r\n"
                                     for sender, subject in inbox]}
            self.received.append(message_from_string(request["body"], policy=default))
            return {"status": "sent"}

        outlet = Outputs(self.archive, "news", destination=route, receiver=mail)
        self.assertEqual(outlet.deliver(self.key, "ru")["status"], "skipped")
        inbox[:] = [("other@example.org", "SUBSCRIBE"), (reader.upper(), "SUBSCRIBE")]
        self.assertTrue(outlet.subscriptions())
        inbox.clear()
        self.assertEqual(outlet.deliver(self.key, "ru")["status"], "sent")
        digest, = self.received
        self.assertEqual(digest["To"].lower(), reader)
        self.assertIn("Atlas", digest.get_body(("plain",)).get_content())
        self.assertIn("UNSUBSCRIBE", digest.get_body(("html",)).get_content())
        inbox[:] = [(reader, "UNSUBSCRIBE")]
        self.assertFalse(outlet.subscriptions())
        reopened = Outputs(self.archive, "news", destination=route, receiver=mail)
        self.assertEqual(reopened.deliver(self.key, "en")["status"], "skipped")
        self.assertEqual(len(self.received), 1)
        self.assertNotIn(reader, str(reopened.journal()))

        def offline(request):
            raise TimeoutError

        reopened.receiver = offline
        self.assertEqual(reopened.deliver(self.key, "en")["status"], "failed")
        self.assertEqual(reopened.journal()[-1]["reason"], "imap")

    def test_ilink_requires_login_and_matching_context_and_enforces_budget(self):
        from radar.outputs import Destination
        session = self.database.parent / "session.json"
        route = Destination("wechat", "reader", [SOURCE], dict(session=str(session)))
        updates = [{"from_user_id": "other", "context_token": "unknown"}]

        def wechat(request):
            self.received.append(request)
            if request["url"].endswith("/getupdates"):
                return dict(status=200, body=json.dumps(dict(msgs=updates)))
            return dict(status=200, body='{"ret":0}')

        outlet = Outputs(self.archive, "news", destination=route, receiver=wechat)
        self.assertEqual(outlet.deliver(self.key, "ru")["reason"], "login")
        self.assertFalse(self.received)
        session.write_text('{"bot_token":"private-key"}')
        self.assertEqual(outlet.deliver(self.key, "ru")["reason"], "first_message")
        updates.append({"from_user_id": "reader", "context_token": "context"})
        self.assertEqual(outlet.deliver(self.key, "ru")["status"], "sent")
        message = json.loads(self.received[-1]["body"])["msg"]
        self.assertEqual(message["to_user_id"], "reader")
        self.assertIn("Atlas", message["item_list"][0]["text_item"]["text"])
        self.assertEqual(json.loads(session.read_text())["context_sends"], 1)
        session.write_text(json.dumps(dict(json.loads(session.read_text()), context_sends=10)))
        self.assertEqual(outlet.deliver(self.key, "en")["reason"], "budget")
        self.assertEqual(sum(r["url"].endswith("/sendmessage") for r in self.received), 1)
        self.assertNotIn("private-key", str(outlet.journal()))

    def test_explicit_private_visibility_blocks_site_and_webhook(self):
        folder = Outputs(self.archive, "news", public_sources=[SOURCE]).save(self.key, site=True)
        item = self.archive.observations("news")[0]
        self.archive.ingest(dict(schema=1, mode="live", source=SOURCE, run="private", adapter_revision="demo:1",
                                 observed_at=AT, items=[dict(item, visibility="private")]))
        self.assertFalse(list((folder / "site/_posts").glob("*.md")))
        with self.assertRaises(PermissionError):
            Outputs(self.archive, "news", public_sources=[SOURCE]).save(self.key, site=True)
        with self.assertRaises(PermissionError):
            self.hook().deliver(self.key, "ru")
        self.assertFalse(self.received)

    def test_revoke_between_cards_and_timeout_do_not_replay(self):
        def timeout(request):
            self.received.append(request)
            raise TimeoutError

        outlet = self.hook()
        outlet.receiver = timeout
        self.assertEqual(outlet.deliver(self.key, "ru")["status"], "unknown")
        self.assertEqual(self.hook().deliver(self.key, "ru")["status"], "duplicate")
        self.assertEqual(len(self.received), 1)

        def revoke(request):
            self.archive.revoke("news", SOURCE)
            return self.receiver(request)

        outlet = self.hook("slack", delivery="summary_and_items")
        outlet.receiver = revoke
        self.assertEqual(outlet.deliver(self.key, "ru")["sent"], 1)
        self.assertEqual(len(self.received), 2)

    def test_cli_outputs_uses_only_prepared_demo_edition(self):
        import subprocess
        import sys
        cmd = [sys.executable, "-m", "radar.outputs", "--demo", "--db", str(self.database), "--project", "news"]
        result = json.loads(subprocess.check_output(cmd))
        self.assertTrue(Path(result["index"]).is_file())
        self.assertEqual(result["delivery"]["status"], "sent")
        self.assertEqual(result["edition_id"], self.key)
        self.assertEqual(result["access"], "fixture")
        self.assertEqual(json.loads(subprocess.check_output(cmd))["delivery"]["status"], "duplicate")
