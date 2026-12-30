"""The live chat and the read-only agent view."""
from datetime import datetime

from radar.scheduler import Scheduler
from tests.test_desk import PROJECT, Stand, at


class ChatTests(Stand):
    def test_only_cards_have_buttons(self):
        for command in ("/start", "/menu", "/settings", "/archive", "/marks", "/sources", "/current", "/limit 5"):
            reply = self.command(command, at("08:00"))
            self.assertEqual(reply["text"], "Новости приходят сюда автоматически.")
            self.assertNotIn("Меню", str(reply))
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        key = self.wire.cards()[0]["reply_markup"]["inline_keyboard"][1][1]["callback_data"]
        reply = self.command(key, at("08:03"), callback="why")
        self.assertIn("касается работы", reply["text"])
        self.assertNotIn("Меню", str(reply))

    def test_outage_is_reported_once_even_after_restart(self):
        scheduler = Scheduler(self.archive, clock=lambda: datetime.fromisoformat(at("08:00")).timestamp())
        self.archive.grant(PROJECT, "feed:public")
        for source in ("feed:public", "feed:other"):
            scheduler.schedule(source, interval=90)
        self.tick(at("08:05"))
        self.assertFalse(self.wire.sent())
        self.tick(at("08:31"))
        self.restart()
        self.tick(at("08:35"))
        notice, = self.wire.sent()
        self.assertIn("public", notice["text"])
        self.assertNotIn("other", notice["text"])
        self.assertTrue(notice["disable_notification"])
