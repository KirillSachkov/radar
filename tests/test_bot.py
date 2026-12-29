"""Private Telegram and Editor with fixed transport and controlled time."""
import json
import tempfile
import unittest
from pathlib import Path

from radar import Archive
from radar.bot import Bot
from radar.editor import Editor
from radar.editor_demo import fixture
from radar.models import Models, Route

PROJECT = "news"
USER = 123456
URL = "https://demo.invalid/v1"


def at(hm, day=28):
    return f"2026-12-{day}T{hm}:00+03:00"


class Wire:
    def __init__(self):
        self.sent = []

    def __call__(self, method, payload):
        if method == "sendMessage":
            self.sent.append(payload)
            return {"message_id": len(self.sent)}
        if method == "answerCallbackQuery":
            return True
        raise AssertionError(method)


class BotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "radar.db"
        self.wire = Wire()
        self.config = json.loads(Path("examples/editor.json").read_text())
        self.restart()

    def restart(self, **settings):
        if hasattr(self, "archive"):
            self.archive.db.close()
        self.archive = Archive(self.path)
        self.addCleanup(self.archive.db.close)
        self.bot = Bot(self.archive, PROJECT, USER, self.wire, **settings)
        self.models = Models(self.archive, text=[Route(URL, "fixture", "fixture", 1, 1)], transport=fixture)
        self.models.budgets(2_000_000, {PROJECT: 2_000_000})

    def post(self, source, text, when, *, primary=True, mode="live", url=None):
        self.archive.grant(PROJECT, source)
        self.models.allow(PROJECT, source, providers=[URL])
        item = dict(external_id=text, text=text, primary=primary, published_at=when,
                    source_url=url or f"https://example.org/{source}", links=["https://example.org/atlas"])
        self.archive.ingest(dict(schema=1, mode=mode, source=source, run=text, adapter_revision="demo:1",
                                 observed_at=when, items=[item]))

    def evaluate(self, when, **kwargs):
        return Editor(self.archive, self.models, self.config).run(
            PROJECT, at=when, on_saved=self.bot.on_saved, **kwargs)

    def test_split_link_survives_revocation_before_digest(self):
        self.config = {"profiles": {"tech-news": {"topic_dedup": False}}}
        for source, text in (("a", "Вышел Atlas"), ("b", "Вышел Beam")):
            self.post(source, text, at("09:00"), url="https://example.org/releases")
        first, second = self.evaluate(at("09:05"))["assessments"]
        self.archive.revoke(PROJECT, "a")
        self.restart()
        self.bot.tick(at=at("10:00"))
        self.evaluate(at("10:01"))
        self.bot.tick(at=at("10:02"))
        self.assertEqual(self.bot.status(at=at("10:02"))["delivery"], {"revoked": 1, "sent": 1})
        card, = self.wire.sent
        self.assertIn("Вышел Beam", card["text"])
        remaining, = self.bot.store.list(PROJECT, at=at("10:02"))
        self.assertEqual(remaining["assessment_id"], second["assessment_id"])
        self.assertNotIn(first["change_id"], str(remaining))
        trace, = remaining["horizon_groups"]
        self.assertEqual(trace["observation_ids"], [2])
        self.assertEqual(trace["change_ids"], [second["change_id"]])

    def test_reassessment_after_a_real_input_revocation_replaces_only_unsent_card(self):
        self.config = {"profiles": {"tech-news": {"topic_dedup": False}}}
        self.post("a", "Вышел Beam", at("09:00"))
        self.post("b", "Вышел Beam", at("09:01"))
        self.evaluate(at("09:05"))
        self.archive.revoke(PROJECT, "a")
        self.bot.tick(at=at("10:00"))
        self.assertFalse(self.wire.sent)
        self.evaluate(at("10:01"))
        self.bot.tick(at=at("10:02"))
        self.assertEqual(len(self.wire.sent), 1)
        self.assertIn("https://example.org/b", self.wire.sent[0]["text"])
        self.assertNotIn("https://example.org/a", self.wire.sent[0]["text"])
        self.post("c", "Вышел Beam", at("10:03"))
        self.archive.revoke(PROJECT, "b")
        self.evaluate(at("10:04"))
        self.bot.tick(at=at("18:00"))
        self.assertEqual(len(self.wire.sent), 1)

    def test_release_and_access_change_survive_restart_as_two_messages(self):
        for source in ("github", "rss", "tg1", "tg2", "tg3"):
            self.post(source, "Вышел Atlas 2.1", at("09:12"), primary=source == "github")
        self.evaluate(at("09:15"))
        self.bot.tick(at=at("09:59"))
        self.assertFalse(self.wire.sent)
        self.restart()
        self.bot.tick(at=at("10:00"))
        card, = self.wire.sent
        self.assertEqual(card["chat_id"], USER)
        self.assertTrue(card["disable_notification"])
        for phrase in ("2026-12-28", "https://example.org/github", "Загрузить две", "Ракурс"):
            self.assertIn(phrase, card["text"])
        self.post("translation", "Atlas v2.1 released", at("11:00"), primary=False)
        self.assertFalse(self.evaluate(at("11:01"))["editions"])
        self.post("dev", "Atlas 2.1 открыл доступ в ЕС", at("14:00"))
        self.evaluate(at("14:02"))
        self.bot.tick(at=at("14:02"))
        urgent = self.wire.sent[-1]
        self.assertFalse(urgent["disable_notification"])
        self.assertIn("открыл доступ", urgent["text"])
        self.restart()
        self.bot.tick(at=at("18:00"))
        self.assertEqual(len(self.wire.sent), 2)
        digest = self.command("/current", when=at("18:01"))
        self.assertEqual(digest["text"].count("Вышел Atlas 2.1"), 1)
        self.assertIn("Уже отправлено срочно", digest["text"])
        linked = self.command(self.buttons(digest)["1"], callback="urgent", when=at("18:02"))
        self.assertIn("открыл доступ", linked["text"])
        self.assertTrue(linked["disable_notification"])
        links = self.command(self.buttons(card)["Открыть источник"], callback="links", when=at("18:03"))
        for source in ("github", "tg1", "tg2", "tg3", "rss", "translation"):
            self.assertIn(f"https://example.org/{source}", links["text"])

    def queue(self, when, *texts, mode="live", ingest=True):
        """Supply selected snapshots through the editor's public store and on_saved."""
        from radar.assessments import Assessments
        from radar.events import Events
        from radar.archive import digest, utc
        if ingest:
            for text in texts:
                self.post("feed", text, when, mode=mode)
        changes = Events(self.archive).timeline(PROJECT, at=when)["changes"]
        store = Assessments(self.archive)
        with self.archive.db:
            jobs = []
            for change in changes:
                if change["summary"] not in texts:
                    continue
                key = digest([change["change_id"], when])
                job = dict(project=PROJECT, assessment_id=key, change=change, event_id=change["event_id"], at=utc(when), mode=mode,
                           source="feed", source_url="https://example.org/feed", profile="tech-news",
                           revision="fixture", change_id=change["change_id"], urgent=change["urgent"], calls=[])
                store.track(job)
                job.update(status="selected", stage="digest", score=8, reason="Практический пример",
                           cards={"ru": "Проверка"}, purpose="news")
                store.save(job)
                jobs.append(job)
            self.bot.on_saved(dict(project=PROJECT, at=when, mode=mode), jobs)
        return jobs

    def test_quiet_hours_with_expiry_and_quotas(self):
        self.queue(at("23:00"), "Сбой Atlas", "Сбой Nebula", "Сбой Orbit")
        self.bot.tick(at=at("23:05"))
        self.bot.tick(at=at("08:59", 29))
        self.assertFalse(self.wire.sent)
        self.bot.tick(at=at("09:00", 29))
        self.restart()
        self.bot.tick(at=at("09:01", 29))
        self.assertEqual(len(self.wire.sent), 2)
        self.assertEqual(self.bot.status(at=at("09:02", 29))["urgent_left"], 0)
        self.queue(at("09:15", 29), *(f"Вышел Product{i}" for i in range(7)))
        self.bot.tick(at=at("10:00", 29))
        self.restart()
        self.bot.tick(at=at("10:00", 29))
        self.bot.tick(at=at("18:00", 29))
        self.assertEqual(len(self.wire.sent), 7)
        self.queue(at("23:10", 29), "Сбой Other")
        self.bot.tick(at=at("11:30", 30))
        self.assertEqual(len(self.wire.sent), 7)
        self.assertEqual(self.bot.status(at=at("11:31", 30))["delivery"]["expired"], 1)

    def test_timeout_and_interrupted_send_require_explicit_reconciliation(self):
        class Lost(Wire):
            def __call__(self, method, payload):
                super().__call__(method, payload)
                if len(self.sent) == 1:
                    raise TimeoutError
                if len(self.sent) == 2:
                    raise KeyboardInterrupt
                return dict(message_id=3)
        self.wire = Lost()
        self.restart()
        self.queue(at("09:10"), "Сбой Atlas", "Сбой Orbit")
        with self.assertRaises(KeyboardInterrupt):
            self.bot.tick(at=at("09:11"))
        self.restart()
        self.bot.tick(at=at("09:15"))
        self.assertEqual(len(self.wire.sent), 2)
        first, second = self.bot.status(at=at("09:15"))["unknown"]
        self.bot.reconcile(first, received=True)
        self.bot.reconcile(second, received=False)
        self.bot.tick(at=at("09:16"))
        self.assertEqual(len(self.wire.sent), 3)
        self.assertEqual(self.bot.status(at=at("09:16"))["delivery"], {"sent": 2})
        with self.assertRaises(ValueError):
            self.bot.reconcile(second, received=False)

    def test_schedule_pause_archive_and_revoke(self):
        self.queue(at("09:00"), "Вышел Archive", mode="archive")
        self.queue(at("09:01"), "Вышел Before")
        self.bot.pause(True)
        self.queue(at("09:02"), "Сбой During")
        self.restart()
        self.bot.tick(at=at("10:00"))
        self.bot.pause(False)
        self.bot.configure(slots=["10:30"], quiet=["11:00", "12:00"], urgent_limit=1)
        self.queue(at("10:05"), "Вышел After")
        self.restart()
        self.assertEqual(self.bot.status(at=at("10:10"))["next_at"], at("10:30"))
        self.bot.tick(at=at("10:10"))
        self.assertFalse(self.wire.sent)
        self.bot.tick(at=at("10:30"))
        card, = self.wire.sent
        self.assertIn("After", card["text"])
        self.queue(at("11:00"), "Сбой Quiet")
        self.bot.tick(at=at("11:30"))
        self.archive.revoke(PROJECT, "feed")
        self.restart()
        self.bot.tick(at=at("12:00"))
        self.assertEqual(len(self.wire.sent), 1)
        self.assertEqual(self.bot.status(at=at("12:01"))["delivery"], {"paused": 2, "sent": 1, "revoked": 1})

    def command(self, data, sender=USER, *, callback=None, chat=USER, kind="private", when=at("16:00")):
        message = {"chat": {"type": kind, "id": chat}, "text": data, "from": {"id": sender}}
        if callback:
            update = {"callback_query": {"message": message, "from": {"id": sender}, "data": data, "id": callback}}
        else:
            update = {"message": message}
        self.bot.handle(update, at=when)
        return self.wire.sent[-1] if self.wire.sent else None

    def buttons(self, message):
        buttons = {b["text"]: b["callback_data"]
                   for row in message["reply_markup"]["inline_keyboard"] for b in row}
        self.assertTrue(all(len(data.encode()) <= 64 for data in buttons.values()))
        return buttons

    def test_menu_authorizes_every_action_and_hides_revoked_items(self):
        allowed = {USER}
        self.restart(authorized=lambda project, user: project == PROJECT and user in allowed)
        self.queue(at("09:00"), "Вышел Atlas")
        menu = self.buttons(self.command("/start"))
        self.assertEqual(set(menu), {"Подборка", "Срочное", "Инструменты", "Инфоповоды", "Архив",
                                     "Избранное", "Источники", "Настройки"})
        self.bot.tick(at=at("10:00"))
        card = self.buttons(self.wire.sent[-1])
        self.assertEqual(set(card), {"Открыть источник", "Почему здесь", "Похожие", "Сохранить",
                                     "Напишу пост", "Мимо", "Повтор", "Уже знал", "Старое", "Ошибка",
                                     "Интересно", "Меню"})
        count = len(self.wire.sent)
        for data in [*menu.values(), *card.values()]:
            self.command(data, USER+1, callback="forbidden")
            self.command(data, chat=USER+1, callback="foreign")
            self.command(data, kind="group", callback="group")
        allowed.clear()
        self.command("/start")
        self.command(card["Сохранить"], callback="blocked")
        self.assertEqual(len(self.wire.sent), count)
        allowed.add(USER)
        self.archive.erase("feed", "Вышел Atlas")
        self.restart()
        for data in (card[label] for label in card if label != "Меню"):
            answer = self.command(data, callback="deleted")
            self.assertIn("недоступ", answer["text"])
            self.assertNotIn("Atlas", answer["text"])

    def test_feedback_repeat_undo_favorites_and_learning(self):
        self.queue(at("09:00"), "Вышел Atlas")
        self.bot.tick(at=at("10:00"))
        card = self.buttons(self.wire.sent[-1])
        answer = self.command(card["Напишу пост"], callback="1")
        undo = self.buttons(answer)["Отменить"]
        self.command(card["Напишу пост"], callback="1")
        self.restart()
        self.assertIn("Atlas", self.command("/favorites")["text"])
        self.command(undo, callback="2")
        self.command(card["Напишу пост"], callback="1")
        self.assertNotIn("Atlas", self.command("/favorites")["text"])
        first = self.command(card["Сохранить"], callback="3")
        self.assertIn("Отменить", self.buttons(first))
        self.assertIn("Atlas", self.command("/favorites")["text"])
        miss = self.buttons(self.command(card["Мимо"], callback="4"))
        self.command(miss["Не моя тема"], callback="5")
        self.command(card["Уже знал"], callback="6")
        self.command(card["Ошибка"], callback="7")
        self.assertEqual({a["action"] for a in self.bot.feedback.list(PROJECT, str(USER), at=at("16:01"))},
                         {"save", "miss", "known", "error"})
        menu = self.buttons(self.command("/settings"))
        self.command(menu["Отключить обучение"], callback="8")
        self.assertIn("Включить обучение", self.buttons(self.command("/settings")))

    def test_schedule_via_bot_status_and_failed_collect(self):
        self.archive.grant(PROJECT, "rss")
        self.archive.ingest(dict(schema=1, mode="live", source="rss", run="1", adapter_revision="demo:1",
                                 observed_at=at("09:00"), items=[], status="failure"))
        self.assertIn("rss", self.command("/sources")["text"])
        self.assertIn("failure", self.command("/sources")["text"])
        self.assertIn("17:30", self.command("/schedule 10:15 17:30")["text"])
        status = self.command("/settings")
        for term in ("17:30", "2000000", "Очередь", "Срочных"):
            self.assertIn(term, status["text"])
        self.command(self.buttons(status)["Пауза"], callback="p")
        self.restart()
        self.assertTrue(self.bot.status(at=at("16:00"))["paused"])
        self.queue(at("16:01"), "Вышел Atlas")
        reply = self.command("/resume", when=at("16:10"))
        self.assertIn("Atlas", reply["text"])
        self.assertFalse(self.bot.status(at=at("16:10"))["paused"])

    def test_archive_filters_paging_rejected_and_decision_time(self):
        self.post("rss", "Вышел Rejected", at("10:05"))
        self.config["profiles"] = {"tech-news": {"threshold": 10}}
        self.config["digest"] = {}
        self.evaluate(at("10:06"))
        jobs = self.queue(at("09:00"), *(f"Вышел Product{i}" for i in range(7)))
        baseline = self.models.usage(PROJECT)
        selection = self.command("/archive from=2026-12-28 to=2026-12-28 topic=product source=feed profile=tech-news")
        self.assertIn("Product6", selection["text"])
        self.assertNotIn("Rejected", selection["text"])
        self.assertNotIn("Product0", selection["text"])
        second = self.command(self.buttons(selection)["Дальше"], callback="fwd")
        self.assertIn("Product0", second["text"])
        self.assertNotIn("Product6", second["text"])
        self.assertNotIn("Product0", self.command("/archive from=2026-12-29")["text"])
        rejected = self.command("/archive source=rss")
        self.assertIn("Rejected", rejected["text"])
        detail = self.command(self.buttons(rejected)["1"], callback="open")
        self.assertIn("threshold", detail["text"])
        snapshot = self.command("/assessment "+jobs[0]["assessment_id"])
        self.assertIn("Практический пример", snapshot["text"])
        self.assertIn("Product0", snapshot["text"])
        self.assertEqual(self.models.usage(PROJECT), baseline)

    def test_source_links_expand_while_similar_examples_respect_cutoff_and_revoke(self):
        from radar import channels, history
        self.post("github", "Вышел Atlas 2.1", at("09:12"))
        self.evaluate(at("09:15"))
        self.bot.tick(at=at("10:00"))
        card = self.buttons(self.wire.sent[-1])
        self.assertIn("Нет похожих", self.command(card["Похожие"], callback="a")["text"])
        channels.confirm(self.archive, PROJECT, dict(id=1, roles=["reference"], reason="Пример",
                         evidence="t.me/example1/1", collect=True, store=True, read=True, public=True, control=False))
        messages = [dict(id=i, type="message", text=f"#редактура пример {i}", date=at("08:00", 27),
                         views=1000, reactions=i, forwards=2) for i in range(1, 11)]
        history.Export(dict(id=1, type="public_channel", messages=messages),
                       "example1", at("08:00")).ingest(self.archive, PROJECT)
        self.post("translation", "Atlas v2.1 released", at("11:00"), primary=False)
        sources = self.command(card["Открыть источник"], callback="b")["text"]
        self.assertIn("https://example.org/translation", sources)
        explanation = self.command(card["Почему здесь"], callback="c")["text"]
        for phrase in ("8", "t.me/example1", "из 10", "1000", "Пример".lower()):
            self.assertIn(phrase, explanation)
        self.assertNotIn("translation", explanation)
        self.assertIn("Ракурс", self.command("/telegram")["text"])
        self.assertIn("Загрузить две", self.command("/tools")["text"])
        self.archive.revoke(PROJECT, "telegram:1")
        self.assertNotIn("t.me/example1", self.command(card["Похожие"], callback="d")["text"])

    def test_poll_restarts_with_next_update_and_answers_only_private_callbacks(self):
        class Updates(Wire):
            def __init__(self):
                super().__init__()
                self.offsets = []
                self.answers = []

            def __call__(self, method, payload):
                if method == "getUpdates":
                    self.offsets.append(payload["offset"])
                    message = {"chat": {"type": "private", "id": USER}, "text": "/menu", "from": {"id": USER}}
                    query = {"message": message, "from": {"id": USER}, "id": "ok", "data": "settings"}
                    return [dict(update_id=60, message=message), dict(update_id=61, callback_query=query),
                            dict(update_id=62, callback_query={**query, "from": {"id": USER+1}, "id": "blocked"})]
                if method == "answerCallbackQuery":
                    self.answers.append(payload["callback_query_id"])
                    return True
                return super().__call__(method, payload)

        self.wire = Updates()
        self.restart()
        self.bot.poll(at=at("13:00"))
        self.restart()
        self.bot.poll(at=at("13:01"))
        self.assertEqual(self.wire.offsets, [0, 63])
        self.assertEqual(self.wire.answers, ["ok"])
        self.assertEqual(len(self.wire.sent), 2)

    def test_api_transport_sends_json_and_does_not_log_secrets_or_retry_timeouts(self):
        from radar.bot import Telegram, Rejected

        class Connection:
            def __init__(self):
                self.calls = []
                self.status = 200
                self.content = b'{"ok":true,"result":{"message_id":32}}'

            def connect(self):
                if self.status is None:
                    raise ConnectionRefusedError

            def request(self, method, path, body, headers):
                self.calls.append((method, path, json.loads(body)))

            def getresponse(self):
                return self

            def read(self):
                if not self.content:
                    raise TimeoutError("secret-token")
                return self.content

            def close(self):
                pass

        conn = Connection()
        api = Telegram("123:secret-token", connection=lambda: conn)
        result = api("sendMessage", {"text": "пример"})
        self.assertEqual(result["message_id"], 32)
        self.assertEqual(conn.calls, [("POST", "/bot123:secret-token/sendMessage", {"text": "пример"})])
        conn.status = 403
        conn.content = b'{"ok":false,"error_code":403}'
        with self.assertRaises(Rejected):
            api("sendMessage", {})
        conn.content = None
        with self.assertRaises(OSError) as exc:
            api("sendMessage", {})
        self.assertNotIn("secret-token", str(exc.exception))
        self.assertEqual(len(conn.calls), 3)

    def test_demo_uses_editor_and_private_transport(self):
        import subprocess
        import sys
        run = subprocess.run([sys.executable, "-m", "radar.bot", "--demo"],
                             check=True, text=True, capture_output=True)
        result = json.loads(run.stdout)
        self.assertEqual(result["delivery"], {"sent": 1})
        self.assertIn("Ракурс", result["card"])
        self.assertNotIn("<a id=", result["card"])
        self.assertNotIn("**", result["card"])
        self.assertIn("Впервые замечено", result["card"])
        self.assertIn("Atlas", result["favorites"])
        self.assertIn("Нет похожих", result["why"])
        self.assertTrue(result["blocked"])

    def test_control_source_blocks_delivery_even_if_primary_remains_visible(self):
        from radar import channels
        self.post("github", "Вышел Atlas", at("09:00"))
        self.post("telegram:1", "Вышел Atlas", at("09:01"), primary=False)
        self.evaluate(at("09:03"))
        channels.confirm(self.archive, PROJECT, dict(id=1, roles=["reference"], reason="Контроль",
                         evidence="t.me/example1/1", collect=True, store=True, read=True, public=True, control=True))
        self.restart()
        self.bot.tick(at=at("10:00"))
        self.assertFalse(self.wire.sent)
        self.assertNotIn("Atlas", self.command("/archive")["text"])

    def test_explicit_rejection_retries_only_after_operator_confirmation(self):
        from radar.bot import Rejected

        def rejected(method, payload):
            raise Rejected

        self.wire = rejected
        self.restart()
        self.queue(at("09:00"), "Сбой Orbit")
        self.bot.tick(at=at("09:00"))
        self.wire = Wire()
        self.restart()
        self.bot.tick(at=at("09:02"))
        self.assertFalse(self.wire.sent)
        status = self.bot.status(at=at("09:02"))
        delivery, = status["failed"]
        self.assertEqual(status["review"][0]["status"], "failed")
        self.assertIn("Orbit", status["review"][0]["summary"])
        self.bot.reconcile(delivery, received=False)
        self.bot.tick(at=at("09:03"))
        self.assertEqual(len(self.wire.sent), 1)
        self.queue(at("09:04"), "Сбой Orbit", ingest=False)
        self.bot.tick(at=at("09:05"))
        self.assertEqual(len(self.wire.sent), 1)

    def test_source_pagination_and_delivery_state_visible_from_settings(self):
        for index in range(12):
            self.post(f"feed{index}", "Вышел Atlas", at("10:00"))
        report = self.command("/sources")
        self.assertIn("feed0", report["text"])
        second = self.command(self.buttons(report)["Дальше"], callback="sources")
        self.assertIn("feed11", second["text"])
        self.assertNotIn("feed0", second["text"])
        self.queue(at("15:00"), "Вышел Sample")
        settings = self.command("/settings")
        self.assertIn("Ожидают доставки – 1", settings["text"])
        self.assertIn("3600 с", settings["text"])
