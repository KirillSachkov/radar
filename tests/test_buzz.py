"""How loud a story is in the channels, and what the card and the editor get from it."""
import unittest

from radar import buzz
from radar.delivery import Later
from tests import test_pulse
from tests.test_desk import PROJECT, at
from tests.test_pulse import channel, post


class BuzzTests(test_pulse.PulseTests):
    """The recorded channels of the pulse tests, with posts about one story."""
    def say(self, name, text, when, views="1K", reactions=9):
        self.channel(f"feed:{name}", channel(post(50, text, 29, views, reactions), post(51, "Совсем о другом событии", 29, "1K", 9),
                                             name="Канал " + name), when)

    def test_a_sent_card_tells_later_why_the_story_is_loud(self):
        self.history()
        self.tick(at("12:01"))
        self.model.events = {"Atlas": dict(e="vendor-atlas-2-release"), "атлас": dict(e="Vendor Atlas 2: release!", s=3),
                             "другом": dict(e="other-beam-tool-price", s=3)}
        self.model.page = dict(stir="Цена упала <вдвое>, а качество выросло.")
        self.feed("feed:site", at("12:10"), "Вышел Atlas 2")
        self.tick(at("12:12"))
        card = self.wire.cards()[-1]
        came = len(self.wire.cards())
        self.assertNotIn("Почему шумят", card["text"])
        number = max(self.wire.chat)
        key = card["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.command(key, at("12:13"), callback="1", message=dict(message_id=number))
        for minute, name in ((20, "a"), (30, "b")):
            self.say(name, "Это атлас, и он подешевел", at(f"12:{minute}"))
            self.tick(at(f"12:{minute+2}"))
        self.assertNotIn("editMessageText", [method for method, _ in self.wire.calls])       # two calm voices are not loud
        self.say("c", "Про атлас пишут все", at("12:40"), views="3K", reactions=29)
        wire, self.bot.transport = self.bot.transport, lambda method, payload: (_ for _ in ()).throw(Later())
        self.tick(at("12:42"))
        self.bot.transport = wire
        for minute in (44, 46, 48):
            self.tick(at(f"12:{minute}"))
        edits = [payload for method, payload in self.wire.calls if method == "editMessageText"]
        self.assertEqual([edit["message_id"] for edit in edits], [number])
        self.assertIn("<b>Почему шумят:</b> Цена упала &lt;вдвое&gt;, а качество выросло. Об этом пишут 3 канала: "
                      "Канал a, Канал b, Канал c. Отклик у «Канал c» – ×3,0 к обычному.", edits[0]["text"])
        self.assertIn("✓ 👍", str(edits[0]["reply_markup"]))
        self.assertNotIn("disable_notification", edits[0])
        self.assertEqual(len(self.wire.cards()), came)

    def test_a_story_that_stayed_out_is_weighed_again_when_it_is_loud(self):
        for known in (False, True):
            with self.subTest(known=known):
                self.setUp()
                self.model.events = {"Atlas": dict(e="vendor-atlas-2-release", s=9 if known else 5), "Атлас": dict(e="vendor-atlas-2-release", s=3), "Скидка": dict(e="vendor-atlas-2-release", s=2)}
                self.feed("feed:site", at("12:00"), "Вышел Atlas 2")
                self.tick(at("12:02"))
                self.assertEqual(len(self.wire.cards()), int(known))
                asked = self.model.stages().count("choice")
                for minute, name in ((5, "ads"), (10, "a"), (20, "b"), (30, "c")):
                    self.say(name, "Скидка на всё до завтра" if name == "ads" else "Атлас обсуждают во всех чатах", at(f"12:{minute}"))
                    self.tick(at(f"12:{minute+2}"))
                    self.tick(at(f"12:{minute+4}"))
                self.assertEqual(len(self.wire.cards()), 1)
                self.assertEqual(self.model.stages().count("choice"), asked if known else 1)     # once, and not when it has come
                if not known:
                    self.assertIn("(пишут каналы: 3", next(user for stage, _, user in self.model.prompts if stage == "choice"))
                    self.assertIn("Об этом пишут 3 канала", self.wire.cards()[0]["text"])

    def test_a_loud_story_the_editor_refuses_is_not_paid_for_with_every_post(self):
        self.model.events = {"Atlas": dict(e="vendor-atlas-2-release", s=5)}
        self.model.story = dict(score=3)
        for n, name in enumerate("abcdefgh"):
            self.say(name, "Atlas со скидкой только сегодня", at(f"12:{n}0") if n < 6 else at(f"13:{n-6}0"))
            for minute in (2, 4):
                self.tick(at(f"12:{n}{minute}") if n < 6 else at(f"13:{n-6}{minute}"))
        self.assertEqual(self.model.stages().count("choice"), 2)        # three channels, then six
        self.assertEqual(self.wire.cards(), [])

    def test_a_withdrawn_channel_is_not_named(self):
        self.model.events, self.model.page = {"Atlas": dict(e="vendor-atlas-2-release")}, dict(stir="Разве это честно?")
        self.feed("feed:site", at("12:00"), "Вышел Atlas 2")
        self.tick(at("12:02"))
        for name in "abcd":
            self.say(name, "Atlas вышел у всех", at("12:10"))
        self.tick(at("12:12"))
        self.tick(at("12:14"))
        self.assertIn("Разве это честно? Об этом пишут 4 канала: Канал a, Канал b, Канал c и ещё 1.", self.wire.calls[-1][1]["text"])
        self.archive.revoke(PROJECT, "feed:b")
        job, = self.desk.since(at("12:15"), status="selected")
        self.assertIn("Об этом пишут 3 канала: Канал a, Канал c, Канал d.", self.bot.card(job))

        self.archive.erase("feed:c", "50")
        self.assertNotIn("Почему шумят", self.bot.card(job))

    def test_below_threshold_does_not_trigger_a_card(self):
        self.history()
        self.model.events = {"Atlas": dict(e="atlas-release", s=4), "другом": dict(e="other-event", s=3)}
        self.say("a", "Atlas вышел у всех", at("12:05"))
        self.say("b", "Atlas вышел у всех", at("12:05"), "1.42K", 14)
        self.tick(at("12:07"))
        self.tick(at("12:09"))
        self.assertFalse(self.wire.cards())

    def test_forbidden_own_title_stays_private(self):
        self.desk.own = {"feed:videos"}
        self.feed("feed:videos", at("07:00"), "Ролик: сравнил Atlas и Beam")
        self.models.allow(PROJECT, "feed:videos", providers=[])
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        self.assertEqual(len(self.wire.cards()), 1)
        for _, _, user in self.model.prompts:
            self.assertNotIn("сравнил Atlas", user)

    def test_a_story_and_its_continuation_count_their_own_channels(self):
        self.model.events = {"Atlas": dict(e="vendor-atlas-2-release"), "Атлас": dict(e="vendor-atlas-2-release", s=3)}
        def say(names, clock, first):
            for name in names:
                body = post(first, "Атлас обсуждают все", 29, "1K", 9).replace("T09:00:00", f"T{int(clock[:2]) - 3:02}{clock[2:]}:00")
                self.channel(f"feed:{name}", channel(body, name="Канал " + name), at(clock))
            self.tick(at(clock[:-1] + "2"))
        self.feed("feed:site", at("12:00"), "Вышел Atlas 2")
        self.tick(at("12:02"))
        say("abc", "12:20", 1)
        self.model.story = dict(sent="p1", fresh="Atlas закрыли", score=9, title="Atlas закрыли")
        self.feed("feed:site", at("13:00"), "Atlas закрывают для всех")
        self.tick(at("13:02"))
        self.assertIn("Продолжение", self.wire.cards()[-1]["text"])
        self.assertNotIn("Почему шумят", self.wire.cards()[-1]["text"])
        say("defg", "13:20", 2)
        edits = [(edit["message_id"], edit["text"]) for method, edit in self.wire.calls if method == "editMessageText"]
        self.assertEqual([number for number, _ in edits], [1, 2])
        self.assertIn("пишут 3 канала", edits[0][1])
        self.assertIn("пишут 4 канала", edits[1][1])

    def test_every_part_of_a_chain_has_its_own_posts(self):
        def card(key, clock, before=None, whole_day=False):
            seen = dict(published_at=at("00:00"), whole_day=True) if whole_day else dict(published_at=at(clock))
            return dict(assessment_id=key, card=dict(before=before) if before else {}, change=dict(event_at=at(clock), evidence=[seen]))
        bounds = buzz.parts([card("one", "12:00"), card("two", "13:00", "one", True), card("three", "14:00", "one")])
        view = object.__new__(buzz.View)
        view.alike = lambda one, other: one == other
        view.posts = [dict(assessment_id=name, source=name, channel=name, event="atlas-2", story=story, at=at(clock), times=1)
                      for name, clock, story in (("a", "12:20", None), ("b", "13:00", None), ("late", "13:30", "one"),
                                                 ("early", "12:30", "two"), ("c", "14:10", None))]
        self.assertEqual({key: sorted(view.about(["atlas-2"], {key}, **bound)["channels"]) for key, bound in bounds.items()},
                         dict(one=["a", "late"], two=["b", "early"], three=["c"]))
        self.assertEqual(buzz.parts([card("two", "13:00", "gone")])["two"]["others"], {"gone"})

    def test_a_card_offers_a_post_or_a_video_only_when_there_is_an_occasion(self):
        for page, line in ((dict(angle={"for": "video", "text": "Собрать одно <приложение> в обеих"}), "<b>Для видео:</b> Собрать одно &lt;приложение&gt; в обеих"),
                           (dict(angle={"for": "post", "text": "Стоит ли переходить сегодня?"}), "<b>Для поста:</b> Стоит ли переходить сегодня?"),
                           ({}, None), (dict(angle=None, stir=None), None), (dict(angle="видео", stir="null"), None),
                           (dict(angle={"for": "post", "text": "нет"}), None), (dict(angle={"for": "книга", "text": "Глава об Atlas"}), None)):
            with self.subTest(page=page):
                self.setUp()
                self.model.page = page
                self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
                self.tick(at("08:02"))
                text = self.wire.cards()[0]["text"]
                self.assertIn(line, text) if line else self.assertNotRegex(text, "Для видео|Для поста")
                self.assertNotIn("Почему шумят", text)

    def test_what_the_reader_published_reaches_the_editor_and_is_no_news(self):
        self.desk.own = {"feed:videos"}
        self.feed("feed:videos", at("07:00"), "Ролик: сравнил Atlas и Beam")
        self.channel("feed:own", channel(post(1, "Почему я перешёл на Beam насовсем", 28, "1K", 9), post(2, "Всем доброе утро, друзья", 28, "1K", 9)),
                     at("07:00"), role="own")
        self.desk.own.add("feed:own")
        self.archive.db.execute("UPDATE channel_posts SET topic='личное и анонсы' WHERE post='2'")
        self.archive.db.commit()
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        self.assertEqual(len(self.wire.cards()), 1)
        for stage, _, user in self.model.prompts:
            if stage in ("choice", "card"):
                self.assertIn("Читатель сам публиковал:\n2026-12-28 Почему я перешёл на Beam насовсем\n2026-12-29 Ролик: сравнил Atlas и Beam", user)
                self.assertNotIn("доброе утро", user)

    def test_names_of_one_event_are_alike_and_of_neighbours_are_not(self):
        view = buzz.Buzz(self.archive.db, PROJECT).look(at("08:00"))
        view.total = 700
        view.often.update(dict(openai=150, google=60, gemini=40, claude=70, anthropic=90, agent=30, desktop=6))
        for one, other, same in (("google-gemini-code-stolen", "google-gemini-4-code-stolen", True),
                                 ("anthropic-claude-desktop-hidden-check", "claude-desktop-hidden-check", True),
                                 ("google-gemini-titanium", "google-gemini-helium", False),
                                 ("openai-skydive", "openai-gpt-ada", False)):
            self.assertEqual(view.alike(one, other), same, (one, other))
        self.assertIsNone(buzz.key("null"))
        self.assertEqual([buzz.count(n) for n in (1, 2, 5, 11, 21, 22)],
                         ["1 канал", "2 канала", "5 каналов", "11 каналов", "21 канал", "22 канала"])


for name in dir(test_pulse.PulseTests):     # they run in their own file
    if name.startswith("test_"):
        setattr(BuzzTests, name, None)

if __name__ == "__main__":
    unittest.main()
