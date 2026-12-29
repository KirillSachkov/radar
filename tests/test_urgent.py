"""News that cannot wait, settings from the chat and the trace of the owner's marks."""
import unittest

from radar import service
from radar.events import moment
from tests.test_desk import URL, Stand, at


class UrgentTests(Stand):
    alarms = 2
    story = dict(main=1, also=[2], score=10, title="Atlas отключает старые ключи", why="ключи перестанут работать вечером")

    def stages(self, name):
        return self.model.stages().count(name)

    def test_urgent_news_comes_once_with_sound_and_not_again_in_the_digest(self):
        self.model.urgent = self.story
        self.feed("feed:a", at("14:00"), "Atlas отзывает ключи", "Atlas revokes old keys")
        self.tick(at("14:10"))
        self.assertEqual(self.stages("urgent"), 0)
        self.tick(at("14:21"))
        message, = self.wire.sent()
        self.assertTrue(message["text"].startswith("Срочно\n<b>Atlas отключает старые ключи</b>"))
        self.assertFalse(message["disable_notification"])
        self.assertIn("ещё публикаций: 1", message["text"])
        self.model.urgent = None
        self.restart()
        for clock in ("14:22", "15:00", "18:01"):
            self.tick(at(clock))
        self.assertEqual((len(self.wire.sent()), self.stages("urgent")), (1, 1))

    def test_a_story_the_reader_knows_is_not_urgent_again(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("10:00"))
        self.assertEqual(len(self.wire.sent()), 1)
        known = self.stages("card")
        for hour, title, answer, told in (
                (14, "Другой Atlas снова", None, [1]),                  # named by the model
                (15, "Снова Atlas 2", dict(main=1), []),                # the address is the same
                (16, "Совсем новый Atlas", dict(main=1, score=6), [])):  # not pressing enough
            self.model.urgent, self.model.known = answer and {**self.story, "also": [], **answer}, told
            self.feed("feed:a", at(f"{hour}:00"), title)
            self.tick(at(f"{hour}:12"))
            self.tick(at(f"{hour}:24"))
        self.assertEqual((len(self.wire.sent()), self.stages("urgent"), self.stages("card")), (1, 3, known))
        asked = [user for stage, _, user in self.model.prompts if stage == "urgent"]
        self.assertIn("(та же ссылка, что p1)", asked[1])
        self.assertIn("p1. 2026-12-29 Вышел Atlas 2 — Стало", asked[0])
        self.assertNotIn("Другой Atlas", asked[1] + asked[2])           # does not hide other news

    def test_a_second_change_of_the_same_price_page_is_news(self):
        def page(when, price):
            self.archive.grant("news", "feed:prices")
            self.models.allow("news", "feed:prices", providers=[URL])
            self.archive.ingest(dict(schema=1, mode="live", source="feed:prices", run=when, adapter_revision="t:1", observed_at=when,
                                     items=[dict(external_id=f"p{price}", title="Цены", text="", published_at=when, source_url="https://a.example/pricing",
                                                 metadata=dict(prices={"Pro": price}, product="Atlas"))]))
        page(at("08:00", 28), "$20")
        page(at("08:00"), "$25")
        self.tick(at("10:00"))
        self.assertEqual(len(self.wire.sent()), 1)
        page(at("14:00"), "$100")
        self.model.urgent = {**self.story, "also": []}
        self.tick(at("14:12"))
        self.tick(at("14:24"))
        self.assertEqual(self.stages("urgent"), 1)
        self.assertFalse(self.wire.sent()[-1]["disable_notification"])
        self.assertNotIn("та же ссылка", self.model.prompts[-2][2])
        self.model.urgent = {**self.story, "also": []}      # an article that leads to the same page
        self.feed("feed:a", at("15:00"), "Atlas дорожает")
        self.archive.db.execute("UPDATE versions SET content=replace(content,'https://a.example/14','https://a.example/pricing')")
        self.tick(at("15:12"))
        self.tick(at("15:24"))
        self.assertEqual(sum(not m["disable_notification"] for m in self.wire.sent()), 2)

    def test_ordinary_news_waits_and_questions_are_limited(self):
        for hour in range(0, 24):
            self.feed("feed:a", at(f"{hour:02}:00"), f"Вышел Atlas {hour}")
            for minute in (10, 25, 45):
                self.tick(at(f"{hour:02}:{minute}"))
        self.assertEqual(self.stages("urgent"), 8)
        for prompt in (user for stage, _, user in self.model.prompts if stage == "urgent"):
            self.assertLessEqual(prompt.count("Вышел Atlas"), 20)
        self.assertTrue(all(message["disable_notification"] for message in self.wire.sent()))

    def test_no_urgent_messages_at_night_on_pause_near_a_digest_or_over_the_limit(self):
        self.model.urgent = dict(self.story, also=[])
        self.feed("feed:a", at("02:00"), "Atlas ночью")
        self.tick(at("02:30"))
        self.tick(at("09:30"))
        self.command("/pause", at("12:00"))
        self.feed("feed:a", at("12:00"), "Atlas на паузе")
        self.tick(at("12:30"))
        self.assertEqual(self.stages("urgent"), 0)
        self.command("/resume", at("13:00"))
        for number, hour in enumerate((14, 15, 16)):
            self.feed("feed:a", at(f"{hour}:00"), f"Atlas ломается снова, часть {'я' * number}")
            self.tick(at(f"{hour}:12"))
            self.tick(at(f"{hour}:24"))
        self.assertEqual(sum(not m["disable_notification"] for m in self.wire.sent()), 2)

    def test_a_silent_model_leaves_the_news_for_the_digest(self):
        self.feed("feed:a", at("14:00"), "Вышел Atlas 2")
        self.tick(at("14:10"))
        self.model.fail = "urgent"
        for minute in range(21, 59, 5):
            self.tick(at(f"14:{minute}"))
        self.assertEqual(self.stages("urgent"), 1)
        self.feed("feed:a", at("15:00"), "Вышел Atlas 3")
        self.feed("feed:a", at("16:00"), "Вышел Atlas 4")
        for clock in ("15:12", "15:30", "15:40", "16:12", "16:30", "16:59"):
            self.tick(at(clock))
        self.assertEqual(self.stages("urgent"), 2)
        self.model.fail = None
        self.tick(at("18:01"))
        self.assertIn("Atlas", self.wire.sent()[-1]["text"])

    def test_unanswered_cards_end_the_checks_of_the_day_too(self):
        self.command("/urgent 5", at("11:00"))
        self.model.urgent, self.model.fail = dict(self.story, also=[]), "card"
        for hour in (14, 15, 16):
            self.feed("feed:a", at(f"{hour}:00"), f"Atlas ломается, часть {'я' * hour}")
            for minute in (12, 24, 50):
                self.tick(at(f"{hour}:{minute}"))
        self.assertEqual(self.stages("urgent"), 2)

    def test_a_card_over_a_lowered_limit_comes_with_the_digest(self):
        self.model.urgent = dict(self.story, also=[])
        self.feed("feed:a", at("14:00"), "Atlas отзывает ключи")
        for clock in ("14:12", "14:24"):
            self.now = at(clock)
            service.desk_step(self.desk, self.bot, self.now, ideas=0)
        self.command("/urgent 0", at("14:25"))
        self.model.urgent = None
        self.bot.tick(at=at("14:26"))
        self.tick(at("18:01"))
        message, = [m for m in self.wire.sent() if "Atlas отключает" in m["text"]]
        self.assertTrue(message["disable_notification"])

    def test_an_outage_neither_exceeds_the_limit_nor_loses_the_news(self):
        self.model.urgent = dict(self.story, also=[])
        for hour in (14, 15, 16):
            self.feed("feed:a", at(f"{hour}:00"), f"Atlas ломается, часть {'я' * hour}")
            for minute in (12, 24):
                self.now = at(f"{hour}:{minute}")
                service.desk_step(self.desk, self.bot, self.now, ideas=0)
                with self.bot.db:       # The bot runs, Telegram does not answer
                    self.bot.db.execute("UPDATE bot_delivery SET urgent=0 WHERE queued<?", (moment(self.now).timestamp() - 1800,))
        self.assertEqual(self.stages("urgent"), 2)
        self.model.urgent = None
        self.bot.tick(at=at("17:00"))
        self.assertEqual(self.wire.sent(), [])
        self.tick(at("18:01"))
        texts = self.wire.sent()
        self.assertGreaterEqual(len(texts), 2)
        self.assertTrue(all(m["disable_notification"] and not m["text"].startswith("Срочно") for m in texts))


class ChatTests(Stand):
    def test_everything_is_set_from_the_chat_and_a_wrong_value_is_explained(self):
        for command, words in (("/quiet 22:00 08:00", "Тишина: 22:00–08:00"), ("/limit 3", "до 3 новостей"),
                               ("/urgent 0", "Срочных: до 0 в день"), ("/schedule 20:00 09:30", "Расписание: 09:30, 20:00"),
                               ("/quiet 19:00 21:00", "20:00 попадает в тишину"), ("/quiet 25:00 08:00", "ЧЧ:ММ"),
                               ("/quiet", "например /quiet"), ("/limit 50", "от 1 до 10"), ("/limit много", "от 1 до 10"),
                               ("/urgent -1", "от 0 до 5"), ("/schedule", "Укажите время"), ("/schedule 12:00 12:00", "разных")):
            with self.subTest(command):
                self.assertIn(words, self.command(command, at("12:00"))["text"])
        self.assertIn("Расписание: 09:30, 20:00, до 3 новостей", self.command("/settings", at("12:00"))["text"])

    def test_a_decision_changed_by_a_mark_names_the_mark(self):
        self.assertIn("Отметок пока нет", self.command("/marks", at("08:00"))["text"])
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("10:00"))
        button = self.wire.sent()[-1]["reply_markup"]["inline_keyboard"][0][1]["callback_data"]
        self.command(button, at("10:05"), callback="1", message=dict(message_id=1))
        self.assertIn("ещё не изменили", self.command("/marks", at("10:06"))["text"])
        self.model.mark = dict(mark="m1")
        self.feed("feed:a", at("11:00"), "Рецепт пирога")
        self.tick(at("11:20"))
        self.assertIn("m1. мимо: Вышел Atlas 2", self.model.prompts[-1][1])
        text = self.command("/marks", at("11:21"))["text"]
        self.assertIn("повлияли на новостей: 1", text)
        self.assertIn("Повлияла отметка «мимо»: Вышел Atlas 2", text)
        self.model.mark = dict(mark="m99")
        self.feed("feed:a", at("12:00"), "Рецепт супа")
        self.tick(at("12:20"))
        self.assertIn("повлияли на новостей: 1", self.command("/marks", at("12:21"))["text"])

    def test_a_mark_that_held_news_back_is_not_shown_once_the_news_came(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("10:00"))
        button = self.wire.sent()[-1]["reply_markup"]["inline_keyboard"][0][1]["callback_data"]
        self.command(button, at("10:05"), callback="1", message=dict(message_id=1))
        self.feed("feed:a", at("11:00"), "Вышел Beam 3")
        self.feed("feed:a", at("17:00"), "Beam для команд")
        self.model.garbage["choice"] = '{"stories":[],"repeats":[],"left":[{"n":1,"why":"не сейчас","mark":"m1"}]}'
        self.tick(at("18:01"))
        self.assertIn("Повлияла отметка", self.command("/marks", at("18:02"))["text"])
        self.model.garbage.clear()
        self.tick(at("10:00", 30))
        self.assertIn("<b>Вышел Beam", self.wire.sent()[-1]["text"])
        self.assertNotIn("Повлияла отметка", self.command("/marks", at("10:05", 30))["text"])


if __name__ == "__main__":
    unittest.main()
