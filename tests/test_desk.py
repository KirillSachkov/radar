"""The stream from feeds to the owner's chat. The model, the pages and Telegram are recorded."""
import json
import re
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from radar import Archive, article, service
from radar.delivery import Later, Rejected
from radar.desk import Desk
from radar.models import Models, Route
from radar.reader import Reader

USER, PROJECT, URL = 123456, "news", "https://models.example/v1"
MSK = timezone(timedelta(hours=3))


def at(clock, day=29):
    hour, minute = map(int, clock.split(":"))
    return datetime(2026, 12, day, hour, minute, tzinfo=MSK).isoformat()


class Model:
    """Scores by a word of the headline. The editor joins headlines about Atlas and knows an Atlas that was sent."""
    def __init__(self):
        self.prompts, self.fail, self.garbage, self.mark, self.routes = [], None, {}, {}, []
        self.poison = {}                        # a word that makes every answer of a stage useless
        self.story, self.page = {}, {}          # what the editor adds to a story and the writer to a card

    def stages(self):
        return [stage for stage, _, _ in self.prompts]

    def __call__(self, route, body):
        system, user = (m["content"] for m in body["messages"])
        stage = "triage" if "поток новостей" in system else "choice" if "редактор личной" in system else (
            "topics" if "размечаешь посты" in system else "card")
        self.prompts.append((stage, system, user))
        self.routes.append((stage, route.model))
        if stage in self.garbage:
            return dict(choices=[dict(message=dict(content=self.garbage[stage]), finish_reason="stop")],
                        usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))
        if self.fail == stage:
            raise TimeoutError
        if self.poison.get(stage, "–") in user.partition("\n\nУже приходило")[0]:
            return dict(choices=[dict(message=dict(content="Не могу помочь"), finish_reason="stop")],
                        usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))
        lines = re.findall(r"^(\d+)\. \[.*?\] (.*)$", user.partition("\n\nУже приходило")[0], re.M)
        if stage == "triage":
            answer = dict(items=[dict(n=int(n), s=9 if "Atlas" in t else 7 if "Beam" in t else 2,
                                      why="не его тема" if "Рецепт" in t else "по теме", **self.mark) for n, t in lines])
        elif stage == "topics":
            answer = dict(items=[dict(n=int(n), topic="инструменты и сервисы" if "инструмент" in t else "происшествия и безопасность",
                                      form="новость") for n, t in re.findall(r"^(\d+)\. (.*)$", user, re.M)])
        elif stage == "choice":
            atlas = [int(n) for n, t in lines if "Atlas" in t]
            beam = [int(n) for n, t in lines if "Beam" in t]
            past = re.findall(r"^(p\d+)\. \S+ (.*)$", user, re.M)
            known = next((p for p, title in past if "Atlas" in title), None)
            stories = [dict(main=n, also=[], kind="tool", score=7, title="Вышел Beam", why="пригодится") for n in beam]
            if atlas and (not known or self.story):
                stories.insert(0, dict(dict(main=atlas[0], also=atlas[1:], kind="news", score=9,
                                            title="Вышел Atlas 2", why="касается работы"), **self.story))
            answer = dict(stories=stories, repeats=[dict(n=n, sent=known) for n in atlas] if known and not self.story else [], left=[])
        else:
            title = re.search(r"(?:Событие|Инструмент): (.*)", user)[1]
            answer = dict(title=title, what="Стало <вдвое> дешевле.", why="Можно попробовать сегодня.", links=[1], **{"try": "Запусти пример."})
            answer.update(self.page)
        return dict(choices=[dict(message=dict(content=json.dumps(answer, ensure_ascii=False)), finish_reason="stop")],
                    usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))


class Wire:
    """A chat. `lost` is what happens to the next cards: they arrive without an answer, or never leave."""
    def __init__(self):
        self.calls, self.chat, self.lost = [], {}, None

    def __call__(self, method, payload):
        self.calls.append((method, payload))
        if method == "sendMessage":
            lost = self.lost.pop(0) if isinstance(self.lost, list) and self.lost else self.lost
            if lost != "never":
                self.chat[max(self.chat, default=0) + 1] = payload
            if lost:
                raise OSError
            return dict(message_id=max(self.chat))
        if method == "editMessageReplyMarkup":
            if payload["message_id"] not in self.chat:
                raise Rejected("Bad Request: message to edit not found")
            if self.chat[payload["message_id"]].get("reply_markup") == payload["reply_markup"]:
                raise Rejected("Bad Request: message is not modified")
            message = self.chat[payload["message_id"]] = dict(self.chat[payload["message_id"]], reply_markup=payload["reply_markup"])
            return dict(message_id=payload["message_id"], text=article.unescape(re.sub(r"<[^>]+>", "", message["text"])))
        return True

    def sent(self):
        return [payload for method, payload in self.calls if method == "sendMessage"]

    def cards(self):
        return [payload for payload in self.sent() if "miss " in str(payload["reply_markup"])]


class Stand(unittest.TestCase):
    """An archive, a recorded model and a recorded chat."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "radar.db"
        self.model, self.wire, self.now = Model(), Wire(), None
        self.pages = {}
        self.restart()

    def restart(self):
        if hasattr(self, "archive"):
            self.archive.db.close()
        self.archive = Archive(self.path)
        self.addCleanup(self.archive.db.close)
        self.bot = Reader(self.archive, PROJECT, USER, self.wire)
        clock = lambda: datetime.fromisoformat(self.now).timestamp()
        self.models = Models(self.archive, text=[Route(URL, "m", "k", 1, 1)], transport=self.model, clock=clock)
        self.bot.models = self.models
        if not self.archive.db.execute("SELECT 1 FROM model_limits").fetchone():
            self.models.budgets(10**12, {PROJECT: 10**12}, daily=100_000_000)
            Desk(self.archive, PROJECT, USER, reader=None, editor=None, interests="").begin(at("00:00", 27))
        self.desk = Desk(self.archive, PROJECT, USER, reader=self.models, editor=self.models, interests="Любит Atlas",
                         read=lambda url: self.pages.get(url, dict(url=url, text="Текст страницы", links=[])))

    def feed(self, source, when, *titles):
        self.archive.grant(PROJECT, source)
        self.models.allow(PROJECT, source, providers=[URL])
        self.archive.ingest(dict(schema=1, mode="live", source=source, run=when, adapter_revision="t:1", observed_at=when,
                                 compact=True, items=[dict(external_id=t, title=t, text="", published_at=when,
                                                           source_url=f"https://{source.partition(':')[2]}.example/{len(t)}")
                                                      for t in titles]))

    def tick(self, when):
        self.now = when
        report = service.desk_step(self.desk, self.bot, when)
        self.bot.tick(at=when)
        return report

    def command(self, text, when, *, callback=None, sender=USER, message=None):
        self.now = when
        message = dict(message or {}, chat=dict(id=USER, type="private"), text=text)
        message["from"] = {"id": sender}
        update = dict(message=message)
        if callback:
            update = dict(callback_query={"id": callback, "data": text, "from": {"id": sender}, "message": message})
        self.bot.handle(update, at=when)
        return self.wire.calls[-1][1]


class StreamTests(Stand):
    def test_news_comes_within_minutes_once_and_repeats_are_joined(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Рецепт пирога")
        self.feed("feed:b", at("08:00"), "Atlas 2 is out")
        self.tick(at("08:00"))
        self.assertEqual(self.model.stages(), [])           # a minute of company for the headline
        self.tick(at("08:01"))
        card, = self.wire.cards()
        self.assertTrue(card["disable_notification"])
        self.assertIn("<b>Вышел Atlas 2</b>", card["text"])
        self.assertIn("&lt;вдвое&gt;", card["text"])
        self.assertIn('href="https://a.example/13">a.example</a> · 29 декабря, 08:00 · ещё публикаций: 1', card["text"])
        self.assertEqual(self.model.stages(), ["triage", "choice", "card"])
        self.restart()
        self.tick(at("08:02"))
        # The same event from another source, also weeks later, is recognised by what was sent.
        self.feed("feed:c", at("08:10"), "Atlas 2 released, says vendor")
        self.tick(at("08:12"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertEqual(self.model.stages().count("card"), 1)
        self.assertIn("Уже приходило: «Вышел Atlas 2»", self.command("/archive says vendor", at("08:15"))["text"])
        self.assertIn("От находки до чата обычно 1 мин", self.command("/settings", at("08:16"))["text"])

    def test_every_story_comes_at_any_hour_and_only_urgent_news_rings_by_day(self):
        self.feed("feed:a", at("10:00"), *[f"Beam номер {'я' * n}" for n in range(1, 31)])
        for minute in range(1, 6):
            self.tick(at(f"10:0{minute}"))
        self.assertEqual(len(self.wire.cards()), 30)
        self.assertIn("пришло: 30", self.command("/settings", at("10:10"))["text"])
        self.model.story = dict(level="urgent")
        for clock, silent in (("12:00", False), ("23:30", True), ("03:00", True)):
            day = 30 if clock == "03:00" else 29
            self.feed("feed:" + "bcd"[day - 28 + (clock > "20")], at(clock, day), f"Atlas ломается в {clock}")
            self.tick(at(clock[:3] + str(int(clock[3:]) + 2).zfill(2), day))
            message = self.wire.cards()[-1]
            self.assertTrue(message["text"].startswith("🚨 Срочно\n<b>Вышел Atlas 2"), message["text"])
            self.assertEqual(message["disable_notification"], silent)

    def test_a_new_fact_answers_the_first_message_and_a_detail_does_not_come(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        for hour, story, came in ((9, dict(sent="p1", fresh="", score=9), 1), (10, dict(sent="p1", fresh="Atlas открыли всем", score=7), 1),
                                  (11, dict(sent="p1", fresh="Atlas открыли всем", score=8, title="Atlas открыли всем"), 2),
                                  (12, dict(sent="p2", fresh="Atlas закрыли", score=9, title="Atlas закрыли"), 3)):
            self.model.story = story
            self.feed("feed:b", at(f"{hour}:00"), f"Atlas, новость часа {'я' * hour}")
            self.tick(at(f"{hour}:02"))
            self.assertEqual(len(self.wire.cards()), came, story)
        for message in self.wire.cards()[1:]:
            self.assertTrue(message["text"].startswith("📰 Новость · Продолжение\n<b>Atlas "))
            self.assertEqual(message["reply_parameters"]["message_id"], 1)

    def test_pages_reveal_a_repeat_and_an_old_event_the_headline_hid(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        self.model.story = dict(score=9)
        for hour, page, reason in ((9, dict(known="p1"), "Уже приходило: «Вышел Atlas 2»"),
                                   (10, dict(event="2026-12-21"), "Старое: событие было 2026-12-21")):
            self.model.page = page
            self.feed("feed:b", at(f"{hour}:00"), f"Atlas, рассказ {'я' * hour}")
            self.tick(at(f"{hour}:02"))
            self.assertEqual(len(self.wire.cards()), 1)
            self.assertIn(reason, self.command("/archive рассказ " + "я" * hour, at(f"{hour}:03"))["text"])
        self.model.page = dict(event="2026-12-28")
        self.feed("feed:b", at("11:00"), "Atlas, свежий рассказ")
        self.tick(at("11:02"))
        self.assertEqual(len(self.wire.cards()), 2)

    def test_the_story_is_remembered_for_a_month(self):
        self.feed("feed:a", at("08:00", 1), "Вышел Atlas 2")
        self.archive.db.execute("UPDATE desk_slots SET at='2026-11-01T00:00:00Z'")
        self.tick(at("08:02", 1))
        self.feed("feed:b", at("08:00", 30), "Atlas 2 is out")
        self.tick(at("08:02", 30))
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertIn("p1. 2026-12-01 Вышел Atlas 2 — Стало", self.model.prompts[-1][2])

    def test_the_first_start_does_not_pour_out_the_day(self):
        self.feed("feed:a", at("08:00"), "Beam утром")
        self.tick(at("08:02"))
        with self.archive.db:           # as the digests left it: judged, waiting for the evening
            self.archive.db.execute("DELETE FROM desk_slots")
            self.archive.db.execute("""UPDATE assessments SET status='pending',snapshot=json_set(snapshot,'$.status','pending','$.stage','triage')""")
        self.feed("feed:a", at("09:00"), "Beam до запуска")
        self.feed("feed:a", at("14:30"), "Beam перед запуском")
        self.tick(at("15:00"))
        self.assertEqual(len(self.wire.cards()), 2)
        self.assertIn("лента началась позже", self.command(
            self.command("/archive утром", at("15:01"))["reply_markup"]["inline_keyboard"][0][0]["callback_data"], at("15:01"), callback="1")["text"])
        # A source added later does not bring its history either.
        self.archive.grant(PROJECT, "feed:new")
        self.models.allow(PROJECT, "feed:new", providers=[URL])
        self.archive.ingest(dict(schema=1, mode="live", source="feed:new", run="x", adapter_revision="t:1", observed_at=at("20:00"), compact=True,
                                 items=[dict(external_id=c, title=f"Beam в {c}", text="", published_at=at(c), source_url=f"https://n.example/{c}")
                                        for c in ("10:00", "19:00")]))
        self.tick(at("20:02"))
        self.assertEqual(len(self.wire.cards()), 3)

    def test_a_break_anywhere_neither_pays_nor_sends_twice_nor_loses(self):
        for stage in ("choose", "_decide", "write", "_publish"):
            with self.subTest(stage):
                self.setUp()
                self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Beam для голоса")
                original, seen = getattr(self.desk, stage), []

                def dies(*args, original=original, seen=seen):
                    seen.append(args)
                    answer = original(*args)
                    if len(seen) == 1:
                        raise KeyboardInterrupt
                    return answer

                setattr(self.desk, stage, dies)
                with self.assertRaises(KeyboardInterrupt):
                    self.tick(at("08:02"))
                self.restart()
                self.tick(at("08:04"))
                self.tick(at("08:06"))
                self.assertEqual(self.model.stages(), ["triage", "choice", "card", "card"])
                self.assertEqual(len(self.wire.cards()), 2)

    def test_a_round_that_always_breaks_does_not_stop_the_stream(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.desk.choose = lambda *args: (_ for _ in ()).throw(TypeError())
        for minute in range(1, 12):
            try:
                self.tick(at(f"08:{minute:02}"))
            except TypeError:
                pass
        del self.desk.choose
        self.feed("feed:a", at("08:20"), "Beam для голоса")
        self.tick(at("08:22"))
        self.assertEqual(len(self.wire.cards()), 1)

    def test_a_silent_provider_delays_the_news_and_is_asked_ever_more_rarely(self):
        self.model.fail = "choice"
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        for minute in range(1, 40):
            self.tick(at(f"08:{minute:02}"))
        self.assertLessEqual(self.model.stages().count("choice"), 5)
        self.model.fail = None
        self.tick(at("09:10"))
        self.assertIn("Atlas", self.wire.cards()[0]["text"])

    def test_cards_without_a_writer_come_in_the_words_of_the_editor(self):
        self.model.fail = "card"
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        for minute in range(1, 59):
            self.tick(at(f"08:{minute:02}"))
        self.assertIn("касается работы", self.wire.cards()[0]["text"])
        self.assertEqual(self.model.stages().count("card"), 4)

    def test_the_cheap_model_takes_over_before_the_money_ends(self):
        def models(*names):
            return Models(self.archive, text=[Route(URL, name, "k", 1, 1, keep=keep) for name, keep in names], transport=self.model,
                          clock=lambda: datetime.fromisoformat(self.now).timestamp())
        self.models.budgets(10**12, {PROJECT: 10**12}, daily=10_000_000)
        self.desk.editor = models(("strong", 5_000_000), ("cheap", 0))
        for hour in (8, 9):
            self.feed("feed:a", at(f"{hour:02}:00"), f"Beam {'я' * hour}")
            self.tick(at(f"{hour:02}:02"))
        self.assertEqual([model for stage, model in self.model.routes if stage == "card"], ["strong", "cheap"])
        self.assertEqual(len(self.wire.cards()), 2)
        self.feed("feed:b", at("10:00"), "Вышел Atlas 2")
        self.models.budgets(10**12, {PROJECT: 10**12}, daily=1)
        self.assertEqual(self.tick(at("10:02"))["stopped"], "budget")
        self.assertIn("лимит почти исчерпан", self.command("/settings", at("10:03"))["text"])
        self.tick(at("00:20", 30))
        self.models.budgets(10**12, {PROJECT: 10**12}, daily=10_000_000)
        self.tick(at("01:00", 30))
        self.assertEqual(len(self.wire.cards()), 3)

    def test_a_pause_costs_nothing_and_loses_nothing(self):
        self.command("/pause", at("08:00"))
        self.feed("feed:a", at("08:01"), "Вышел Atlas 2")
        self.tick(at("08:03"))
        self.assertEqual(self.model.stages(), ["triage"])
        self.command("/resume", at("09:00"))
        self.tick(at("09:01"))
        self.assertIn("Atlas", self.wire.cards()[-1]["text"])
        # A card already in the queue waits as well.
        self.feed("feed:a", at("10:00"), "Beam для голоса")
        self.now = at("10:02")
        service.desk_step(self.desk, self.bot, at("10:02"))
        self.command("/pause", at("10:02"))
        self.bot.tick(at=at("10:03"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.command("/resume", at("11:00"))
        self.tick(at("11:01"))
        self.assertIn("Beam", self.wire.cards()[-1]["text"])

    def test_an_outage_of_telegram_delays_the_news_without_the_sound(self):
        self.model.story = dict(level="urgent")
        self.feed("feed:a", at("12:00"), "Вышел Atlas 2")
        self.bot.transport = lambda method, payload: (_ for _ in ()).throw(Later())
        self.tick(at("12:02"))
        self.bot.transport = self.wire
        self.tick(at("12:40"))
        card, = self.wire.cards()
        self.assertTrue(card["disable_notification"])
        self.assertTrue(card["text"].startswith("🚨 Срочно\n"))        # late, but still that kind of news

    def test_the_first_line_tells_what_kind_of_news_it_is(self):
        for level, kind, page, line, silent in (
                ("urgent", "news", dict(doubt="Google молчит, пишет один канал"), "🚨 Срочно · ⚠️ Не подтверждено", False),
                ("strong", "news", {}, "🔥 Важное", True), ("news", "news", dict(doubt=None), "📰 Новость", True), ("news", "news", dict(doubt="null"), "📰 Новость", True),
                ("loud", "news", {}, "📰 Новость", True), (None, "news", {}, "📰 Новость", True),
                ("news", "tool", {}, "🛠 Инструмент", True), ("strong", "tool", {}, "🔥 Важное · Инструмент", True),
                ("urgent", "tool", {}, "🚨 Срочно · Инструмент", False)):
            with self.subTest(line=line, level=level):
                self.setUp()
                self.model.story, self.model.page = dict(level=level, kind=kind), page
                self.feed("feed:a", at("12:00"), "Вышел Atlas 2")
                self.wire.lost = "answer"           # the search in the chat must know the card by its new first line
                self.tick(at("12:02"))
                self.wire.lost = None
                self.tick(at("12:04"))
                card, = self.wire.cards()
                self.assertEqual(card["text"].split("\n")[:2], [line, "<b>Вышел Atlas 2</b>"])
                self.assertEqual(card["disable_notification"], silent)
                self.assertEqual(self.bot.status(at=at("12:05"))["delivery"], {"sent": 1})

    def press(self, mark, when, callback):
        card = self.wire.cards()[-1]
        button = next(b for row in card["reply_markup"]["inline_keyboard"] for b in row if mark in b["callback_data"])
        before = len(self.wire.sent())
        self.command(button["callback_data"], when, callback=callback, message=dict(message_id=1))
        return self.wire.sent()[before:]

    def test_the_button_gives_an_agent_all_it_needs_for_a_post(self):
        page = "https://news.example/atlas"
        self.pages["https://a.example/13"] = dict(url=page, text="Подробности", links=["https://vendor.example/atlas"])
        self.model.page = dict(event="2026-12-28", doubt="Цену назвал <один> канал", links=[3], facts=[
            dict(n=1, text="Цена & срок: 5 < 6"), dict(n=3, text="со страницы, которую Radar не читал"), dict(n="x", text="мусор"), "мусор"])
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.feed("feed:b", at("08:00"), "Atlas 2 is out")
        self.tick(at("08:02"))
        message, = self.press("write", at("08:05"), "1")
        self.assertEqual(message["reply_parameters"]["message_id"], 1)
        text = article.unescape(re.fullmatch(r".*?\n<pre>(.*)</pre>", message["text"], re.S)[1])
        for words in ("Заголовок: Вышел Atlas 2", "Что произошло: Стало <вдвое> дешевле.", "Чем полезно: Можно", "Дата события: 28 декабря 2026",
                      "Не подтверждено: Цену назвал <один> канал", "1. https://vendor.example/atlas\n", page, "https://b.example/14"):
            self.assertIn(words, text)
        self.assertNotIn("https://a.example/13", text)      # the aggregator's address behind which the article is
        self.assertNotIn("не читал", text)
        cited = re.search(r"^– Цена & срок: 5 < 6 \[(\d)\]$", text, re.M)[1]
        self.assertRegex(text, rf"(?m)^{cited}\. https://b\.example/14$|^{cited}\. {page}$")
        self.assertIn("✓ Напишу пост", str(self.wire.calls[-1][1]))
        self.assertEqual([m["action"] for m in self.bot.feedback.list(PROJECT, str(USER), at=at("08:06"))], ["write"])
        self.assertEqual(self.press("write", at("08:06"), "1"), [])         # the same press delivered twice
        undo = self.wire.cards()[0]["reply_markup"]["inline_keyboard"][2][0]["callback_data"]
        self.command("undo-" + undo, at("08:07"), callback="2", message=dict(message_id=1))
        self.assertEqual(len(self.wire.sent()), 2)

    def test_the_material_fits_into_a_message_without_a_broken_address(self):
        long = "https://a.example/" + "п" * 250
        links = [f"{long}{n}" for n in range(30)]
        self.model.page = dict(title="🚀" * 200, what="🚀" * 900, why="ы" * 900, doubt="ы" * 900,
                               facts=[dict(n=1, text=f"{n}🚀" * 200) for n in range(2)])
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        with self.archive.db:
            key, snapshot = self.archive.db.execute("SELECT assessment_id,snapshot FROM assessments").fetchone()
            job = json.loads(snapshot)
            job["change"]["evidence"] += [dict(job["change"]["evidence"][0], source_url=link) for link in links]
            self.archive.db.execute("UPDATE assessments SET snapshot=? WHERE assessment_id=?", (json.dumps(job), key))
        message, = self.press("write", at("08:05"), "1")
        shown = article.unescape(re.sub(r"<[^>]+>", "", message["text"]))
        self.assertLessEqual(len(shown.encode("utf-16-le")) // 2, 4096)
        kept = re.findall(r"^\d+\. (https://a\.example/п.*)$", shown, re.M)
        self.assertTrue(kept and set(kept) <= set(links))
        self.assertRegex(shown, r"Не поместилось ссылок: \d+$")

    def test_a_card_from_before_the_levels_answers_the_button_too(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        with self.archive.db:
            key, snapshot = self.archive.db.execute("SELECT assessment_id,snapshot FROM assessments").fetchone()
            job = json.loads(snapshot)
            job.pop("level")
            job["card"] = {name: job["card"][name] for name in ("title", "what", "why", "url")}
            self.archive.db.execute("UPDATE assessments SET snapshot=? WHERE assessment_id=?", (json.dumps(job), key))
        message, = self.press("write", at("08:05"), "1")
        for words in ("Первая публикация: 29 декабря 2026, 08:00", "Radar это не проверял", "не сохранены: открой источники", "1. https://a.example/13"):
            self.assertIn(words, message["text"])

    def test_a_material_that_did_not_leave_is_named_and_the_mark_stays(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        self.wire.lost = "never"
        self.press("write", at("08:05"), "1")
        self.assertIn("материал не отправился", str([p for m, p in self.wire.calls if m == "answerCallbackQuery"][-1]))
        self.assertIn("✓ Напишу пост", str(self.wire.calls[-1][1]))

    def test_a_card_without_an_answer_is_looked_for_in_the_chat(self):
        for lost, copies in (("answer", 1), ("never", 1)):
            with self.subTest(lost):
                self.setUp()
                self.command("/settings", at("07:00"))
                self.wire.lost = lost
                self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
                self.tick(at("08:02"))
                self.wire.lost = None
                self.command("/settings", at("08:03"))          # a reply must not be taken for the card
                for clock in ("08:04", "08:05", "08:06"):
                    self.tick(at(clock))
                self.assertEqual(sum("Atlas" in m["text"] for m in self.wire.chat.values()), copies)
                self.assertEqual(self.bot.status(at=at("08:07"))["delivery"], {"sent": 1})
                self.assertNotIn("Мимо", str(self.wire.chat[2 if lost == "never" else 3]["reply_markup"]))

    def test_two_cards_without_an_answer_both_come_once(self):
        for lost in (["answer", None], ["never", "answer"], ["answer", "never"], ["never", None], ["answer", "answer"]):
            for menu in (False, True):
                with self.subTest(lost=lost, menu=menu):
                    self.setUp()
                    if menu:                                    # a message the previous version did not write down
                        self.wire.chat[1] = dict(text="Личная лента Radar", reply_markup={})
                    self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Beam для голоса")
                    self.wire.lost = list(lost)
                    for minute in range(2, 12):
                        self.tick(at(f"08:{minute:02}"))
                    self.assertEqual(sorted(re.findall("Atlas|Beam|Radar", " ".join(m["text"] for m in self.wire.chat.values()))),
                                     ["Atlas", "Beam", *["Radar"] * menu])
                    self.assertEqual(self.bot.status(at=at("08:12"))["delivery"], {"sent": 2})

    def test_one_news_the_model_refuses_does_not_stop_the_others(self):
        for stage in ("triage", "choice"):
            with self.subTest(stage):
                self.setUp()
                self.model.poison = {stage: "Яд"}
                self.feed("feed:a", at("08:00"), "Beam и Яд", "Вышел Atlas 2", "Рецепт пирога")
                for minute in range(2, 12):
                    self.tick(at(f"08:{minute:02}"))
                self.assertIn("Atlas", self.wire.cards()[0]["text"])
                self.feed("feed:b", at("09:00"), "Beam для голоса")
                self.tick(at("09:01"))
                self.assertEqual(len(self.wire.cards()), 2)
                for hour in range(10, 20):
                    self.feed("feed:b", at(f"{hour}:00"), f"Beam часа {hour}")
                    for minute in range(1, 10):
                        self.tick(at(f"{hour}:{minute:02}"))
                    self.assertEqual(len(self.wire.cards()), hour - 7)
                self.assertEqual(self.archive.db.execute("SELECT count(*) FROM assessments WHERE status='pending'").fetchone()[0], 0)
                self.assertLess(self.model.stages().count(stage), 30)

    def test_a_headline_alone_that_the_model_refuses_does_not_rest_the_stream(self):
        self.model.poison = {"triage": "Яд"}
        self.feed("feed:a", at("08:00"), "Яд")
        for minute in range(1, 60):
            self.tick(at(f"08:{minute:02}"))
        self.assertLessEqual(self.model.stages().count("triage"), 4)      # one more try in half an hour
        self.feed("feed:b", at("09:00"), "Beam для голоса")
        self.tick(at("09:01"))
        self.assertEqual(len(self.wire.cards()), 1)

    def test_hours_without_a_model_lose_nothing_and_cost_little(self):
        for stage in ("triage", "choice"):
            for silent in (True, False):
                with self.subTest(stage=stage, silent=silent):
                    self.setUp()
                    self.models.budgets(10**12, {PROJECT: 10**12}, daily=10**12)
                    self.feed("feed:a", at("08:00"), *[f"Beam номер {'я' * n}" for n in range(1, 41 if stage == "triage" else 13)])
                    self.model.fail, self.model.garbage = (stage, {}) if silent else (None, {stage: "Извините"})
                    for minute in range(1, 420):
                        self.tick(at(f"{8 + minute // 60:02}:{minute % 60:02}"))
                    # A useless answer about headlines is cheap, and a few smaller questions may find its cause.
                    self.assertLess(self.model.stages().count(stage), 150 if stage == "triage" and not silent else 25)
                    self.model.fail, self.model.garbage = None, {}
                    for minute in range(0, 90):     # nothing new comes to show that the model is well
                        self.tick(at(f"{15 + minute // 60}:{minute % 60:02}"))
                    self.assertEqual(len(self.wire.cards()), 40 if stage == "triage" else 12)

    def test_after_a_long_outage_of_telegram_every_card_is_in_the_chat_once(self):
        for lost in (["never", "answer"], ["answer", "never"], ["never", "never"], ["answer", "answer"]):
            with self.subTest(lost=lost):
                self.setUp()
                self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Beam для голоса")
                self.wire.lost, down = list(lost), [True]

                def broken(method, payload):
                    if method == "editMessageReplyMarkup" and down[0]:
                        raise OSError
                    return self.wire(method, payload)

                self.bot.transport = broken
                for minute in range(2, 30):         # the search fails for longer than the stream waits for it
                    self.tick(at(f"08:{minute:02}"))
                down[0] = False
                for minute in range(30, 40):
                    self.tick(at(f"08:{minute:02}"))
                self.assertEqual(sorted(re.findall("Atlas|Beam", " ".join(m["text"] for m in self.wire.chat.values()))), ["Atlas", "Beam"])
                for message in self.wire.chat.values():
                    self.assertIn("miss ", str(message["reply_markup"]))
                self.assertEqual(len({str(m["reply_markup"]) for m in self.wire.chat.values()}), 2)

    def test_a_list_with_the_title_is_not_taken_for_the_card(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.wire.lost = ["never", "answer"]
        self.tick(at("08:02"))
        with self.assertRaises(OSError):
            self.command("/current", at("08:02"))
        self.assertIn("Atlas", self.wire.chat[1]["text"])
        for minute in range(3, 9):
            self.tick(at(f"08:{minute:02}"))
        self.assertEqual(sum("Чем полезно" in m["text"] for m in self.wire.chat.values()), 1)

    def test_a_search_for_a_card_that_broke_off_starts_over(self):
        for broken in (Later, OSError):
            for heard in (True, False):
                with self.subTest(broken=broken, heard=heard):
                    self.setUp()
                    self.wire.chat[1] = dict(text="Личная лента Radar", reply_markup={})
                    self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
                    self.wire.lost = ["never"]
                    self.tick(at("08:02"))
                    edits = []

                    def breaks(method, payload):
                        if method != "editMessageReplyMarkup":
                            return self.wire(method, payload)
                        edits.append(payload)
                        if len(edits) == 1 and heard or len(edits) == 2:
                            answer = self.wire(method, payload)
                            if len(edits) == 1:
                                return answer
                        elif len(edits) == 1:
                            self.wire(method, payload)
                        raise broken()

                    self.bot.transport = breaks
                    self.tick(at("08:04"))
                    self.bot.transport = self.wire
                    for minute in range(5, 9):
                        self.tick(at(f"08:{minute:02}"))
                    self.assertEqual(sum("Atlas" in m["text"] for m in self.wire.chat.values()), 1)
                    self.assertEqual(self.wire.chat[1]["reply_markup"]["inline_keyboard"], [])

    def test_a_card_that_cannot_be_written_does_not_hold_the_other(self):
        self.model.poison = {"card": "Atlas"}
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Beam для голоса")
        self.tick(at("08:02"))
        card, = self.wire.cards()
        self.assertIn("Beam", card["text"])

    def test_cards_of_one_round_are_compared_too(self):
        page = "https://orig.example/news"
        self.feed("feed:a", at("08:00"), "Beam для голоса")
        self.feed("feed:b", at("08:00"), "Beam по-английски")
        for url in ("https://a.example/15", "https://b.example/17"):
            self.pages[url] = dict(url=page, text="Одна и та же страница", links=[])
        self.tick(at("08:02"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertIn("Уже приходило:\np1. ", self.model.prompts[-1][2])

    def test_two_news_of_one_page_both_come(self):
        self.feed("feed:a", at("08:00"), "Beam раз")
        self.tick(at("08:02"))
        self.feed("feed:a", at("09:00"), "Beam два")                # the same address, another entry of the same list
        self.tick(at("09:02"))
        self.assertEqual(len(self.wire.cards()), 2)

    def test_a_paid_card_survives_a_restart_and_a_changed_page(self):
        self.feed("feed:a", at("08:00"), "Beam для голоса", "Вышел Atlas 2")
        original = self.desk.same
        seen = []

        def dies(url, job, past, moment):
            if len(self.model.stages()) == 4 and not seen:
                seen.append(url)
                raise KeyboardInterrupt
            return original(url, job, past, moment)

        self.desk.same = dies
        with self.assertRaises(KeyboardInterrupt):
            self.tick(at("08:02"))
        self.restart()
        self.desk.read = lambda url: dict(url=url, text="Страница изменилась", links=[])
        self.tick(at("08:04"))
        self.assertEqual(self.model.stages(), ["triage", "choice", "card", "card"])
        self.assertEqual(len(self.wire.cards()), 2)

    def test_what_the_digests_sent_in_one_line_does_not_come_again(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        with self.archive.db:
            self.archive.db.execute("UPDATE desk_slots SET at=? WHERE slot='stream'", (at("08:30"),))
            self.archive.db.execute("""UPDATE assessments SET status='rejected',snapshot=json_set(snapshot,'$.status','rejected','$.stage','line')""")
        self.restart()
        self.feed("feed:b", at("09:00"), "Atlas 2 is out")
        self.tick(at("09:02"))
        self.assertEqual(len(self.wire.cards()), 1)

    def test_ideas_left_in_the_queue_do_not_come(self):
        self.command("/pause", at("07:00"))
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.command("/resume", at("08:01"))
        self.now = at("08:02")
        service.desk_step(self.desk, self.bot, at("08:02"))
        with self.archive.db:
            self.archive.db.execute("UPDATE assessments SET snapshot=json_set(snapshot,'$.profile','ideas')")
        self.bot.tick(at=at("08:03"))
        self.assertEqual(self.wire.cards(), [])

    def test_a_lost_or_useless_answer_is_asked_again(self):
        broken = ('{"title": "обры', '{"error":"try later"}')
        for stage, answers in dict(triage=('{"items":[]}',), choice=(*broken, '{"stories":null}', '{"stories":["Atlas"]}', '{"stories":[]}'),
                                   card=broken).items():
            for text in answers:
                with self.subTest(stage=stage, words=text):
                    self.setUp()
                    self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
                    self.model.garbage = {stage: text}
                    self.assertEqual(self.tick(at("08:02"))["stopped"], "invalid")
                    self.model.garbage = {}
                    self.tick(at("08:06"))
                    self.assertIn("Atlas", self.wire.cards()[-1]["text"])

    def test_a_second_change_of_the_same_price_page_is_news(self):
        def page(when, price):
            self.archive.grant("news", "feed:prices")
            self.models.allow("news", "feed:prices", providers=[URL])
            self.archive.ingest(dict(schema=1, mode="live", source="feed:prices", run=when, adapter_revision="t:1", observed_at=when,
                                     items=[dict(external_id=f"p{price}", title="Цены", text="", published_at=when, source_url="https://a.example/pricing",
                                                 metadata=dict(prices={"Pro": price}, product="Atlas"))]))
        self.model.story = dict(score=9)
        page(at("08:00", 28), "$20")
        for hour, price in ((8, "$25"), (14, "$100")):
            page(at(f"{hour:02}:00"), price)
            self.tick(at(f"{hour:02}:02"))
        self.assertEqual(len(self.wire.cards()), 2)
        self.assertNotIn("та же ссылка", self.model.prompts[-2][2])
        self.archive.grant(PROJECT, "feed:a")                   # an article that leads to the same page
        self.feed("feed:a", at("15:00"), "Atlas дорожает")
        self.archive.db.execute("UPDATE versions SET content=replace(content,'https://a.example/14','https://a.example/pricing')")
        self.tick(at("15:02"))
        self.assertEqual(len(self.wire.cards()), 3)

    def test_half_of_a_character_from_a_model_or_a_page_breaks_nothing(self):
        self.model.garbage = {"triage": r'{"items":[{"n":1,"s":9,"why":"\ud83d"}]}'}
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        self.assertEqual(self.model.stages().count("triage"), 1)
        self.assertEqual(len(self.wire.cards()), 1)

    def test_marks_change_the_card_in_place_and_reach_the_next_choice(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        card, = self.wire.cards()
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64
                            for row in card["reply_markup"]["inline_keyboard"] for b in row))
        like, miss = card["reply_markup"]["inline_keyboard"][0]
        self.command(miss["callback_data"], at("10:05"), callback="x", sender=USER + 1, message=dict(message_id=1))
        self.assertEqual(len(self.wire.calls), 1)
        self.command(miss["callback_data"], at("10:05"), callback="1", message=dict(message_id=1))
        method, edit = self.wire.calls[-1]
        self.assertEqual((method, edit["message_id"]), ("editMessageReplyMarkup", 1))
        marked = edit["reply_markup"]["inline_keyboard"][0][1]
        self.assertEqual(marked["text"], "✓ Мимо")
        self.assertEqual(len(self.wire.cards()), 1)
        self.feed("feed:a", at("11:00"), "Beam для голоса")
        self.tick(at("12:00"))
        self.assertIn("m1. мимо: Вышел Atlas 2", self.model.prompts[-2][1])
        self.command(marked["callback_data"], at("12:01"), callback="2", message=dict(message_id=1))
        self.assertEqual(self.bot.feedback.list(PROJECT, str(USER), at=at("12:02")), [])

    def test_a_refusal_is_explained(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Рецепт пирога")
        self.tick(at("08:02"))
        self.assertIn("2 из 10: не его тема", self.command("/archive", at("10:05"))["text"])
        found = self.command("/archive пирога", at("10:05"))
        key = found["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        self.assertIn("Не прошла первый разбор", self.command(key, at("10:06"), callback="1")["text"])
        self.assertIn("в источниках не было", self.command("/archive жираф", at("10:07"))["text"])

    def test_link_comes_only_from_the_pages(self):
        page = "https://a.example/13"
        self.pages[page] = dict(url=page, text="Подробности", links=["https://vendor.example/atlas", "https://dead.example/x",
                                                                       "https://x.com/atlas/status/5?ref_src=tw",
                                                                       "https://evil.example\\@x.com/a/status/1"])
        trap = "https://evil.example\\@x.com/a/status/1"
        self.pages[trap] = dict(url=trap, text="", links=[])
        self.pages["https://dead.example/x"] = dict(url="https://dead.example/x", text="", links=[])
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.now = at("09:00")
        self.desk.review(self.now)
        job, = self.desk.since(at("09:01"), status="pending")
        story = dict(main=job["assessment_id"], also=[], title="Atlas", why="", score=9)
        vendor, post = "https://vendor.example/atlas", "https://x.com/atlas/status/5"
        for numbers, expected in (([2], vendor), ([3], page), ([9], page), (["https://evil.example"], page), (None, page), ([3, 2], vendor),
                                  ([4], post), ([4, 2], post), ([2, 4], vendor), ([5], page), ([1, 4], page)):
            with patch.object(self.desk, "_ask", return_value=dict(title="Atlas", what="", why="", links=numbers)):
                card = self.desk.write(dict(story), [job], {page: self.pages[page]}, [], at("09:01"), [])
            self.assertEqual(card["url"], expected)

    def test_a_page_of_links_is_read_in_time(self):
        body = "<p>" + "Настоящий текст статьи о выпуске модели. " * 3 + "</p>"
        text = body + "".join(f'<a href="/{n}">x</a>' for n in range(200_000)) + f'<a href="/{"x" * 5000}">y</a>'
        with patch.object(article, "request", return_value=("https://a.example/", "text/html", text)):
            started = time.monotonic()
            page = article.read("https://a.example/")
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("Настоящий", page["text"])
        self.assertEqual(len(page["links"]), article.LINKS)


class ArticleTests(unittest.TestCase):
    def test_a_redirect_into_the_private_network_is_not_followed(self):
        hops = []

        def answer(request, host, address, timeout, limit):
            hops.append(host)
            return 302, {"location": "https://127.0.0.1/secret"}, b""

        with patch.object(article, "https", answer), patch(
                "radar.source_transport.addresses_for", lambda host, deadline: ["93.184.216.34"]):
            self.assertEqual(article.read("https://news.example/a")["text"], "")
        self.assertEqual(hops, ["news.example"])

    def test_text_without_menus_and_outgoing_links(self):
        body = """<meta property="og:description" content="Кратко"><nav><p>Меню сайта, которое не нужно в карточке</p></nav>
        <p>Компания открыла доступ к новой модели для всех.</p><script>bad()</script>
        <div><a href="https://vendor.example/post">Источник</a>
        <a href="/go/?url=https%3A%2F%2Fdocs.example%2Fflash&sig=1">Документация</a>
        <a href="/go/?url=https%3A%2F%2Fevil.example%5C%40x.com%2Fa%2Fstatus%2F1%0A9.%20https%3A%2F%2Fopenai.com">Ловушка</a></div>""".encode()
        with patch.object(article, "https", lambda *a: (200, {"content-type": "text/html; charset=utf-8"}, body)), patch(
                "radar.source_transport.addresses_for", lambda host, deadline: ["93.184.216.34"]):
            page = article.read("https://news.example/a")
        self.assertEqual(page["text"], "Кратко\nКомпания открыла доступ к новой модели для всех.")
        self.assertEqual(page["links"], ["https://vendor.example/post", "https://docs.example/flash"])


class InstallationTests(unittest.TestCase):
    def test_the_shipped_configuration_collects_every_listed_feed(self):
        with patch.dict("os.environ", RADAR_OWNER=str(USER)), Archive(":memory:") as archive:
            folder = Path("config")
            settings = service.expand(service.read(folder / "radar.json"), folder)
            service.apply(archive, settings, new=True)
            inputs = service.schedule_feeds(service.Scheduler(archive), settings, {})
            self.assertGreater(len(inputs), 80)
            self.assertEqual(Models(archive).today()["limit"], 100_000_000)
            self.assertTrue(Reader(archive, PROJECT, USER, None).authorized(PROJECT, USER))
            self.assertFalse(Reader(archive, PROJECT, USER, None).authorized(PROJECT, USER + 1))


if __name__ == "__main__":
    unittest.main()
