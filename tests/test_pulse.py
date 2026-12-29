"""What works in channels and the ideas for posts. The model and the pages are recorded."""
import unittest

from radar import pages, pulse
from tests.test_desk import PROJECT, URL, Stand, at


def post(number, text, day, views, reactions):
    return (f'<div class="tgme_widget_message" data-post="c/{number}"><div class="js-message_text">{text}</div>'
            f'<span class="tgme_reaction"><b>🔥</b>{reactions}</span><span class="tgme_reaction"><tg-emoji></tg-emoji>1</span>'
            f'<span class="tgme_widget_message_views">{views}</span><time datetime="2026-12-{day:02}T09:00:00+00:00"></time></div>')


def channel(*posts, name="Канал"):
    return f'<div class="tgme_channel_info_header_title"><span>{name}</span></div>' + "".join(posts)


class PulseTests(Stand):
    ideas = 2

    def channel(self, source, body, when, **entry):
        """Read a page the way the collector does."""
        self.archive.grant(PROJECT, source)
        self.models.allow(PROJECT, source, providers=[URL])
        packet = pages.collect(dict(name="x", type="telegram_web", channel="c", **entry), source=source, run=when,
                               start=when, end=when, fixtures=[{"text": body}])
        packet.update(observed_at=when, compact=True)
        self.archive.ingest(packet)
        pulse.save(self.archive, packet)

    def history(self):
        quiet = [post(n, f"Взлом номер {n} и что делать", 20 + n, "1K", 9) for n in range(5)]
        for source in "abc":
            self.channel(f"feed:{source}", channel(*quiet, post(9, "Новый инструмент для голоса", 26, "3K", 29),
                                                   name="Канал " + source), at("08:00"))

    def test_topics_are_compared_with_the_usual_response_of_the_channel(self):
        self.history()
        # A big channel with the same posts must not outweigh the others.
        self.channel("feed:big", channel(*[post(n, f"Взлом дня {n}", 20 + n, "2.5M", 900) for n in range(6)]), at("08:00"))
        self.tick(at("15:00"))
        text = self.command("/channels", at("15:01"))["text"]
        self.assertIn("Постов: 24, каналов: 4", text)
        self.assertRegex(text, r"Темы</b>\n×1,0 происшествия и безопасность – постов 21, каналов 4")
        self.assertRegex(text, r"Мало данных</b>\n×3,0 инструменты и сервисы – постов 3, каналов 3")
        self.assertIn("Новый инструмент для голоса</a> · Канал a, 3 000 просмотров, ×3,0 к обычному", text)
        self.assertEqual(self.model.stages(), ["topics"])
        self.tick(at("16:00"))
        self.assertEqual(self.model.stages(), ["topics"])

    def test_old_posts_are_no_news_and_counters_stop_after_two_days(self):
        self.history()
        self.assertEqual(self.desk.fresh(at("08:00")), [])
        self.channel("feed:a", channel(post(9, "Новый инструмент для голоса", 26, "9K", 90), post(10, "Свежий пост о чём-то", 29, "1K", 1)),
                     at("12:30"))
        self.channel("feed:a", channel(post(10, "Свежий пост о чём-то", 29, "2K", 5)), at("18:00", 30))
        rows = dict(self.archive.db.execute("SELECT post,views FROM channel_posts WHERE source='feed:a'").fetchall())
        self.assertEqual((rows["9"], rows["10"]), (3000, 2000))

    def test_ideas_come_once_a_day_with_the_fact_the_angle_and_examples(self):
        self.history()
        self.channel("feed:own", channel(post(1, "Я уже писал про Beam", 27, "5K", 50)), at("08:00"), role="own")
        self.feed("feed:n", at("08:00"), "Вышел Atlas 2")
        self.model.ideas = [dict(n=1, score=8, title="Atlas 2 подешевел", fact="Цена упала <вдвое>", angle="Сравни со своим счётом",
                                 similar=["k1", "k99"]), dict(n=77, title="Нет такой", fact="x", angle="y")]
        self.tick(at("10:00"))
        self.tick(at("10:01"))
        idea = self.wire.sent()[-1]["text"]
        self.assertTrue(idea.startswith("Идея поста\n<b>Atlas 2 подешевел</b>\n\nК новости, которая уже приходила: «Вышел Atlas 2»"))
        self.assertNotIn("вдвое", idea)             # the fact is in the card above
        with self.archive.db:
            self.archive.db.execute("UPDATE bot_delivery SET status='failed' WHERE id=1")
        job, = [j for j in self.bot.jobs(at("10:02"), 1, "selected") if j["profile"] == "ideas"]
        self.assertIn("упала &lt;вдвое&gt;", self.bot.card(job))
        with self.archive.db:
            self.archive.db.execute("UPDATE bot_delivery SET status='sent' WHERE id=1")
        for words in ("<b>Ракурс:</b> Сравни", "×3,0 к обычному", 'href="https://n.example'):
            self.assertIn(words, idea)
        prompt = next(user for stage, _, user in self.model.prompts if stage == "ideas")
        self.assertIn("(уже пришла карточкой)", prompt)
        self.assertIn("Автор уже написал:\n– Я уже писал про Beam", prompt)
        self.assertEqual(len(self.wire.sent()), 2)
        self.restart()
        self.tick(at("10:30"))
        self.tick(at("18:00"))
        self.assertEqual((len(self.wire.sent()), self.model.stages().count("ideas")), (2, 1))
        self.assertIn("Atlas 2 подешевел", self.command("/ideas", at("18:01"))["text"])
        self.assertNotIn("подешевел", self.command("/current", at("18:01"))["text"])
        self.feed("feed:n", at("08:00", 30), "Beam для голоса")
        self.tick(at("10:00", 30))
        prompt = [user for stage, _, user in self.model.prompts if stage == "ideas"][-1]
        self.assertIn("Уже предлагалось:\n– Atlas 2 подешевел", prompt)

    def test_a_silent_model_does_not_hold_the_digest(self):
        self.feed("feed:n", at("08:00"), "Вышел Atlas 2")
        self.tick(at("09:00"))
        self.model.fail = "ideas"
        for minute in range(0, 60, 2):
            self.tick(at(f"10:{minute:02}"))
        self.assertEqual(len(self.wire.sent()), 1)
        self.assertEqual(self.model.stages().count("ideas"), 1)

    def test_topics_that_fail_neither_hold_the_ideas_nor_burn_money(self):
        self.history()
        self.feed("feed:n", at("08:00"), "Вышел Atlas 2")
        self.model.ideas = [dict(n=1, score=8, title="Идея", fact="Факт", angle="Ракурс")]
        self.model.garbage = {"topics": "{}"}
        for hour in range(15, 22):
            for minute in range(0, 60, 10):
                self.tick(at(f"{hour}:{minute:02}"))
        self.assertEqual(self.model.stages().count("topics"), 4)
        self.assertIn("Идея поста", self.wire.sent()[-1]["text"])

    def test_an_idea_from_a_retelling_leads_to_the_original(self):
        self.pages["https://github.com/a/b"] = dict(url="https://github.com/a/b", text="Репозиторий", links=[])
        self.feed("feed:n", at("08:00"), "Beam для голоса")
        self.channel("feed:a", channel(post(50, 'Atlas, вот код и пример <a href="https://github.com/a/b">тут</a>', 29, "1K", 3)), at("12:30"))
        self.tick(at("12:40"))
        event = next(j for j in self.desk.since(at("12:41")) if "Atlas" in j["item"]["title"])
        idea = dict(title="Идея", fact="Факт", angle="Ракурс", similar=[], score=8, event=event["assessment_id"], link="https://github.com/a/b")
        with self.archive.db:
            self.archive.db.execute("INSERT INTO desk_slots VALUES (?,?,?,'open',0,0,'{}')", (PROJECT, "ideas:x", at("12:41")))
        job, = pulse.Pulse(self.desk)._publish("ideas:x", at("12:41"), dict(calls=[], ideas=[idea]), None)
        self.assertEqual(job["card"]["url"], "https://github.com/a/b")

    def test_an_active_channel_does_not_speak_for_a_topic_and_erased_posts_are_skipped(self):
        row = lambda source, value: dict(source=source, topic="другое", times=value)
        topic, = pulse.Pulse(self.desk).topics([row("a", 2.5)] * 20 + [row("b", .9), row("c", .8)])
        self.assertEqual((topic["times"], topic["posts"], topic["channels"]), (.9, 22, 3))
        self.history()
        self.archive.erase("feed:a", "9")
        self.assertIn("Что заходит", self.command("/channels", at("15:01"))["text"])


if __name__ == "__main__":
    unittest.main()
