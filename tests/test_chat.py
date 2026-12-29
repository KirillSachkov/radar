"""Settings from the chat and the trace of the owner's marks."""
import unittest

from tests.test_desk import Stand, at


class ChatTests(Stand):
    def test_the_quiet_hours_are_set_from_the_chat_and_a_wrong_value_is_explained(self):
        for command, words in (("/quiet 22:00 11:00", "с 22:00 до 11:00 всё без звука"), ("/quiet 25:00 08:00", "ЧЧ:ММ"),
                               ("/quiet", "например /quiet"), ("/schedule 12:00", "Подборок и потолка больше нет"),
                               ("/limit 5", "каждая новость приходит сразу"), ("/start", "Новость приходит сама и сразу")):
            with self.subTest(command):
                self.assertIn(words, self.command(command, at("12:00"))["text"])

    def test_a_decision_changed_by_a_mark_names_the_mark(self):
        self.assertIn("Отметок пока нет", self.command("/marks", at("08:00"))["text"])
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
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


if __name__ == "__main__":
    unittest.main()
