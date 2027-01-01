"""The stream from feeds to the owner's chat. The model, the pages and Telegram are recorded."""
import json
import re
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from radar import Archive, article, day, service
from radar.delivery import Later, Rejected
from radar.desk import Desk
from radar.models import Models, Route
from radar.reader import Reader
from radar.lookup import search
from radar.telegram import METHODS

USER, PROJECT, URL = 123456, "news", "https://models.example/v1"
MSK = timezone(timedelta(hours=3))


def at(clock, day=29):
    hour, minute = map(int, clock.split(":"))
    return datetime(2026, 12, day, hour, minute, tzinfo=MSK).isoformat()


def sent_cards(prompt):
    """Codes and titles of the sent cards of a question, oldest first."""
    return list({code: (code, title) for code, title in re.findall(
        r"^\(([a-z]{4,})\) (?:\d\d\.\d\d \d\d:\d\d(?:, прислана только что:)? )?(.*)$", prompt, re.M)}.values())


class Model:
    """Scores by a word of the headline. The editor joins headlines about Atlas and knows an Atlas that was sent."""
    def __init__(self):
        self.prompts, self.fail, self.garbage, self.mark, self.routes = [], None, {}, {}, []
        self.poison = {}                        # a word that makes every answer of a stage useless
        self.events = {}                        # the event a headline tells about, by a word of it
        self.story, self.page = {}, {}          # what the editor adds to a story and the writer to a card
        self.verdict = {}                       # what the second look at a repeat or a continuation says instead
        self.decide = None                      # replaces the decisions of the editor

    @staticmethod
    def card(name, past):
        """The code of a card the test calls by its place: p1 is the first one sent."""
        return past[int(name[1:]) - 1][0] if re.fullmatch(r"p\d+", str(name)) else name

    def stages(self):
        return [stage for stage, _, _ in self.prompts]

    def __call__(self, route, body):
        system, user = (m["content"] for m in body["messages"])
        stage = next((stage for words, stage in (("поток новостей", "triage"), ("редактор личной", "choice"), ("размечаешь посты", "topics"),
                                                 ("заголовки научных статей", "sift"), ("сверяешь новые записи", "check")) if words in system), "card")
        self.prompts.append((stage, system, user))
        self.routes.append((stage, route.model))
        if stage in self.garbage:
            return dict(choices=[dict(message=dict(content=self.garbage[stage]), finish_reason="stop")],
                        usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))
        if self.fail == stage:
            raise TimeoutError
        asked = user.rpartition("Записи:\n")[2] if stage == "choice" else user.partition("Материалы:")[2] if stage == "card" else user
        if self.poison.get(stage, "–") in asked:
            return dict(choices=[dict(message=dict(content="Не могу помочь"), finish_reason="stop")],
                        usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))
        lines = re.findall(r"^(\d+)\. \[.*?\] (.*)$", asked, re.M)
        past = sent_cards(user)
        if stage == "triage":
            answer = dict(items=[dict(n=int(n), s=9 if "Atlas" in t else 7 if "Beam" in t else 2, why="не его тема" if "Рецепт" in t else "по теме")
                                 | self.mark | next((e for word, e in self.events.items() if word in t), {}) for n, t in lines])
        elif stage == "topics":
            answer = dict(items=[dict(n=int(n), topic="инструменты и сервисы" if "инструмент" in t else "происшествия и безопасность",
                                      form="новость") for n, t in re.findall(r"^(\d+)\. (.*)$", user, re.M)])
        elif stage == "choice":
            atlas = [int(n) for n, t in lines if "Atlas" in t]
            beam = [int(n) for n, t in lines if "Beam" in t]
            known = next((code for code, title in past if "Atlas" in title), None)
            stories = [dict(main=n, also=[], kind="tool", score=7, title="Вышел Beam", why="пригодится") for n in beam]
            if atlas and (not known or self.story):
                stories.insert(0, dict(dict(main=atlas[0], also=atlas[1:], kind="news", score=9,
                                            title="Вышел Atlas 2", why="касается работы",
                                            event=re.search(r"Сегодня (\d{4}-\d\d-\d\d)", system)[1], basis="Анонс автора"), **self.story))
            items = [dict(n=n, card=known, do="same") for n in atlas] if known and not self.story else []
            for story in stories:
                items.append(dict({k: v for k, v in story.items() if k not in ("main", "also", "sent", "fresh")}, n=story["main"], do="send",
                                  card=self.card(story.get("sent"), past), new=story.get("fresh")))
                items += [{"n": n, "do": "join", "with": story["main"]} for n in story["also"]]
            answer = dict(items=self.decide(items, lines) if self.decide else items)
        elif stage == "sift":
            answer = dict(items=[int(n) for n, t in re.findall(r"^(\d+)\. (.*)$", user, re.M) if "Atlas" in t])
        elif stage == "check":
            # Each record stands over its own cards. Only Atlas is one story, and only a change of it is a new event.
            items = []
            for n, title, cards in re.findall(r"^(\d+)\. \[.*?\] (.*?)$(.*?)(?=^\d+\. \[|\Z)", user, re.M | re.S):
                card = next((code for code, name in sent_cards(cards) if "Atlas" in name), None) if "Atlas" in title else None
                fresh = self.story.get("fresh")
                rel = "other" if not card or self.story and not self.story.get("sent") else "event" if fresh else "same"
                items.append(dict(dict(n=int(n), card=card if rel != "other" else None, rel=rel, when="after", new=fresh), **self.verdict))
            answer = dict(items=items)
        else:
            title = re.search(r"(?:Событие|Инструмент): (.*)", user)[1]
            answer = dict(title=title, what="Стало <вдвое> дешевле.", why="Можно попробовать сегодня.", links=[1], **{"try": "Запусти пример."})
            answer.update(event=re.search(r"Сегодня по Москве (\d{4}-\d\d-\d\d)", user)[1], earlier=0, basis="Анонс автора")
            if going := re.search(r"Продолжение истории, новый факт: (.*)", user):
                answer.update(known=past[0][0] if past else None, fresh=going[1])
            answer.update(self.page)
            if "known" in answer:
                answer["known"] = self.card(answer["known"], past)
        return dict(choices=[dict(message=dict(content=json.dumps(answer, ensure_ascii=False)), finish_reason="stop")],
                    usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))


class Wire:
    """A chat. `lost` is what happens to the next cards: they arrive without an answer, or never leave."""
    def __init__(self):
        self.calls, self.chat, self.lost = [], {}, None

    def __call__(self, method, payload):
        if method not in METHODS:
            raise ValueError(method)            # as the real transport does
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
    def test_a_new_repository_does_not_date_the_news_it_documents(self):
        source = "bot:github_rising"
        self.archive.grant(PROJECT, source)
        self.models.allow(PROJECT, source, providers=[URL])
        packet = day.read(dict(name="github_rising", type="github_rising"), run="r",
                          start=at("08:00"), end=at("08:10"), fixtures=[dict(json=dict(items=[
                              dict(full_name="dev/Atlas-evidence", html_url="https://github.com/dev/Atlas-evidence",
                                   created_at=at("08:03"))]))])
        self.archive.ingest(packet)
        self.now = at("08:12")
        self.desk.step(self.now)
        [(system, prompt)] = [(s, p) for stage, s, p in self.model.prompts if stage == "card"]
        self.assertNotIn("GitHub API", system + prompt)
        self.assertIn("Дата публикации в ленте 2026-12-29", prompt)

    def test_only_a_repository_search_dates_creation_not_a_link_or_release(self):
        for kind in ("github_rising", "hn_show"):
            source = "bot:" + kind
            self.archive.grant(PROJECT, source)
            self.models.allow(PROJECT, source, providers=[URL])
            url = "https://github.com/demo/Beam-" + kind
            stamp = "2026-12-28T22:30:00Z"  # already the 29th in Moscow
            data = (dict(items=[dict(full_name="demo/Beam-game", html_url=url, created_at=stamp)])
                    if kind == "github_rising" else
                    dict(hits=[dict(objectID="1", title="Show HN: Beam", url=url, created_at=stamp)]))
            packet = day.read(dict(name=kind, type=kind), run="r", start=at("01:00"), end=at("01:35"),
                              fixtures=[dict(json=data)])
            self.archive.ingest(packet)
        self.now = at("01:37")
        self.desk.step(self.now)
        prompts = [text for stage, _, text in self.model.prompts if stage == "card"]
        self.assertEqual(len(prompts), 2)
        repo = next(t for t in prompts if "Beam-github_rising" in t)
        self.assertIn("Дата создания репозитория по GitHub API 2026-12-29", repo)
        hn = next(t for t in prompts if "Beam-hn_show" in t)
        self.assertNotIn("Дата создания репозитория", hn)
        self.assertIn("Дата публикации в ленте 2026-12-29", hn)

    def test_both_readings_see_the_repository_behind_a_short_title(self):
        self.feed("feed:a", at("08:00"))
        repo = "https://github.com/demo/tiles"
        self.archive.ingest(dict(schema=1, mode="live", source="feed:a", run="post", adapter_revision="t:1",
                                 observed_at=at("08:01"), items=[
            dict(external_id="p", title="Beam рисует тайлы", source_url="https://t.me/example/1",
                 published_at=at("08:01"), metadata=dict(post=True),
                 links=["https://github.com.example/fake/repo", repo + "?ref=private", repo + "#demo"]),
            dict(external_id="h", title="Show HN: Beam animates icons", source_url="https://github.com/demo/icons",
                 published_at=at("08:01"))]))
        self.now = at("08:03")
        self.desk.step(self.now)
        prompts = {stage: text for stage, _, text in self.model.prompts}
        for stage in ("triage", "choice"):
            self.assertEqual(prompts[stage].count("github.com/demo/tiles"), 1)
            self.assertIn("github.com/demo/icons", prompts[stage])
            self.assertNotIn("private", prompts[stage])
            self.assertNotIn("fake/repo", prompts[stage])


    def test_unknown_waits_once_across_restart_without_holding_the_next_story(self):
        self.model.page = dict(event=None)
        self.feed("feed:a", at("08:00"), "Atlas запуск")
        self.tick(at("08:02"))
        self.assertFalse(self.wire.cards())
        self.restart()
        self.model.page = {}
        self.feed("feed:a", at("08:03"), "Beam уже здесь")
        self.tick(at("08:05"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertIn("Beam", self.wire.cards()[0]["text"])
        self.assertEqual(self.model.stages().count("card"), 2)
        self.model.page = dict(event="2026-12-29")
        self.tick(at("08:20"))
        self.assertIn("Atlas", self.wire.cards()[1]["text"])

    def test_only_important_news_from_previous_days_and_no_old_continuation(self):
        for hour, event, level, sent in [(8, "2026-12-27", "news", 0), (9, "2026-12-26", "strong", 1),
                                         (10, "2026-12-25", "urgent", 1), (11, "2026-12-29", "news", 2)]:
            self.model.story = dict(level=level)
            if hour >= 10:
                self.model.story.update(sent="p1", fresh="Открыли доступ")
            self.model.page = dict(event=event)
            self.feed("feed:a", at(f"{hour}:00"), f"Atlas версия {'я'*hour}")
            self.tick(at(f"{hour}:02"))
            self.assertEqual(len(self.wire.cards()), sent, event)

    def test_late_mark_can_be_undone_and_explanation_names_the_date(self):
        self.feed("feed:a", at("08:00"), "Atlas")
        self.tick(at("08:02"))
        row = self.wire.cards()[0]["reply_markup"]["inline_keyboard"][1]
        self.assertEqual(row[1]["text"], "Старое")
        marked = self.command(row[1]["callback_data"], at("08:03"), callback="1", message=dict(message_id=1))
        self.assertEqual(self.bot.feedback.list(PROJECT, str(USER), at=at("08:03"))[0]["action"], "late")
        undo = marked["reply_markup"]["inline_keyboard"][1][1]
        self.command(undo["callback_data"], at("08:04"), callback="2", message=dict(message_id=1))
        self.assertFalse(self.bot.feedback.list(PROJECT, str(USER), at=at("08:04")))
        self.command(row[-1]["callback_data"], at("08:05"), callback="3", message=dict(message_id=1))
        self.assertIn("2026-12-29", self.wire.sent()[-1]["text"])

    def test_unfamiliar_release_is_checked_against_public_reports_and_the_linked_original(self):
        self.model.events = {"Atlas": dict(e="anthropic-rattle-language")}
        self.desk.public = {"feed:news"}
        self.feed("feed:news", at("06:21", 30), "Atlas Anthropic Rattle")
        url = "https://news.example/22"
        self.pages[url] = dict(url=url, text="What is Rattle?", links=["https://github.com/anthropics/rattle"])
        original = "https://github.com/anthropics/rattle"
        self.pages[original] = dict(url=original, text="Research preview. Initial release on Dec 17.", links=[])
        self.model.page = dict(event=None, earlier=1)
        rss = """<rss><channel><item><title>Anthropic launches Rattle</title>
            <pubDate>Sat, 19 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"""
        with patch("radar.article.request", return_value=("https://news.google.com/", "application/xml", rss)):
            self.tick(at("06:23", 30))
        self.assertIn("Anthropic launches Rattle", self.model.prompts[-1][2])
        self.assertIn("Initial release on Dec 17", self.model.prompts[-1][2])
        self.assertEqual(search(self.archive.db, PROJECT, USER, decisions=True)[0]["status"], "rejected")

    def test_writer_outage_cannot_bypass_an_unchecked_original(self):
        self.model.events = {"Atlas": dict(e="anthropic-rattle-language")}
        self.desk.public = {"feed:news"}
        self.feed("feed:news", at("06:21", 30), "Atlas Anthropic Rattle")
        url = "https://news.example/22"
        original = "https://github.com/anthropics/rattle"
        self.pages[url] = dict(url=url, text="What is Rattle?", links=[original])
        self.pages[original] = dict(url=original, text="Initial release on Dec 17.", links=[])
        self.model.garbage = dict(card="ошибка")
        with patch("radar.article.request", side_effect=TimeoutError):
            for minute in range(23, 58):
                self.tick(at(f"06:{minute}", 30))
                self.pages[original]["text"] = ""   # The second check cannot recover the original.
        self.assertFalse(self.wire.cards())
        self.assertEqual(search(self.archive.db, PROJECT, USER, decisions=True)[0]["stage"], "freshness")

    def test_old_tool_needs_a_current_reason_and_an_undated_story_expires(self):
        self.model.page = dict(event="2026-12-17")
        self.feed("feed:a", at("08:00"), "Beam выпустили")
        self.tick(at("08:02"))
        self.assertFalse(self.wire.cards())
        self.model.page = dict(finding="Сегодня вышел новый пример проверки кода")
        self.feed("feed:a", at("08:10"), "Beam для проверки кода")
        self.tick(at("08:12"))
        self.assertIn("Почему сейчас", self.wire.cards()[0]["text"])
        self.model.page = dict(event="2026-12-31")
        self.feed("feed:b", at("08:20"), "Atlas запуск")
        self.tick(at("08:22"))
        self.model.page = dict(event="2026-12-29", basis="null")
        self.tick(at("08:32"))
        self.tick(at("08:52"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertEqual(search(self.archive.db, PROJECT, USER, "запуск", decisions=True)[0]["status"], "rejected")

    def test_edit_today_does_not_backdate_access_to_the_original_post(self):
        self.feed("feed:archive", at("08:00", 17), "Планируется Atlas")
        self.archive.ingest(dict(schema=1, mode="live", source="feed:archive", run="edit", adapter_revision="t:1",
                                 observed_at=at("08:00"), items=[dict(
                                     external_id="Планируется Atlas", title="Atlas доступ открыт 29 декабря",
                                     text="", published_at=at("08:00", 17), source_url="https://archive.example/1")]))
        self.model.page = dict(event="2026-12-29", earlier=1)
        self.feed("feed:a", at("08:10"), "Atlas доступ открыт")
        self.tick(at("08:12"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertIn("2026-12-29 Atlas доступ открыт", self.model.prompts[-1][2])

    def test_midnight_alone_makes_no_news_old_but_a_whole_day_does(self):
        for clock, day, came in (("00:02", 30, 1), ("20:00", 30, 1), ("00:30", 31, 0)):
            with self.subTest(clock=clock, day=day):
                self.setUp()
                self.feed("feed:a", at("23:55"), "Atlas")
                self.model.garbage = dict(card="ошибка")
                self.tick(at("23:58"))
                self.model.garbage = {}
                self.model.page = dict(event="2026-12-29")      # the page dates the event, the evening is over
                self.tick(at(clock, day))
                self.assertEqual(len(self.wire.cards()), came)
        self.assertEqual(search(self.archive.db, PROJECT, USER, decisions=True)[0]["stage"], "freshness")

    @patch.object(Reader, "gap", 0)
    def test_archive_context_after_many_marks_does_not_stop_the_stream(self):
        self.feed("feed:a", at("08:00"), *[f"Beam номер {'я' * n}" for n in range(1, 12)])
        for minute in range(2, 15):
            self.tick(at(f"08:{minute:02}"))
        self.assertEqual(len(self.wire.cards()), 11)
        for n, card in enumerate(self.wire.cards(), 1):
            button = card["reply_markup"]["inline_keyboard"][0][0]
            self.command(button["callback_data"], at("08:15"), callback=str(n), message=dict(message_id=n))
        self.feed("feed:b", at("08:20"), "Atlas и Beam")
        for minute in (22, 23):
            self.tick(at(f"08:{minute}"))
        self.assertIn("Atlas", self.wire.cards()[-1]["text"])

    def test_rattle_retelling_is_old_even_if_the_release_was_never_sent(self):
        self.feed("feed:archive", at("21:00", 19), "Anthropic открыла Rattle для проверки кода")
        self.feed("feed:news", at("06:21", 30), "Atlas: What is Rattle, Anthropic’s new programming language?")
        self.model.story = dict(title="Anthropic представила Rattle", level="strong")
        self.model.page = dict(event="2026-12-30", earlier=1, basis="Презентация Rattle")
        self.tick(at("06:23", 30))
        self.assertFalse(self.wire.cards())
        self.assertIn("2026-12-19", search(self.archive.db, PROJECT, USER, "What is Rattle", decisions=True)[0]["reason"])
        self.assertIn("открыла Rattle", self.model.prompts[-1][2])
        self.archive.revoke(PROJECT, "feed:archive")
        self.assertFalse(search(self.archive.db, PROJECT, USER, "What is Rattle", decisions=True))

    def test_article_reaches_chat_as_one_copyable_list_with_the_original_link(self):
        self.model.story = dict(kind="article", title="Прогноз команды Atlas на 2027 год")
        points = ["Спрос может удвоиться", "Упадут цены на API", "Вырастет выпуск роботов", "Агенты получат бюджеты"]
        self.model.page = dict(what="", points=[dict(text=t, quote=t) for t in points])
        url = "https://a.example/5"
        self.pages[url] = dict(url=url, text=". ".join(points), links=[])
        self.feed("feed:a", at("08:00"), "Atlas")
        self.feed("feed:b", at("08:00"), "Обсуждают прогноз Atlas")
        self.tick(at("08:02"))
        card, = self.wire.cards()
        self.assertIn("📝 Главное из статьи", card["text"])
        self.assertIn("Прогноз команды Atlas", card["text"])
        self.assertIn(url, card["text"])
        self.assertEqual(re.findall(r"^– (.+)$", card["text"], re.M), points)
        self.assertIn(points[-1], search(self.archive.db, PROJECT, USER, "Atlas")[0]["what"])
        # Another submission of the same article, even if the editor misses the duplicate.
        self.feed("feed:a", at("08:10"), "Atlas again")
        self.pages["https://a.example/11"] = self.pages[url]
        self.tick(at("08:12"))
        self.assertEqual(len(self.wire.cards()), 1)


    def test_article_needs_four_supported_points_and_can_use_the_full_feed_after_a_teaser(self):
        points = ["У агентов будет бюджет", "Обучение станет дороже", "К июлю ждут 100 роботов", "Проверка займёт год"]
        self.model.story = dict(kind="article")
        self.model.page = dict(points=[dict(text=t, quote=t) for t in points])
        self.feed("feed:a", at("08:00"), "Atlas opinion")
        self.tick(at("08:02"))
        self.assertFalse(self.wire.cards())
        self.archive.ingest(dict(schema=1, mode="live", source="feed:a", run="full", adapter_revision="t:1",
                                 observed_at=at("08:10"), compact=True, items=[dict(
                                     external_id="full", title="Atlas разбор", source_url="https://a.example/full",
                                     published_at=at("08:10"), text="<p>Введение. </p>" * 900 + ". ".join(points))]))
        self.tick(at("08:12"))
        card, = self.wire.cards()
        self.assertIn(points[-1], card["text"])
        self.assertIn(points[-1], self.model.prompts[-1][2])

    def test_a_post_can_supply_the_missing_text_when_several_headlines_link_to_an_unreadable_article(self):
        points = ["Расходы вырастут", "Ожидают тысячу роботов", "Удешевление прогнозируют к маю", "Проверка займёт год"]
        self.model.story = dict(kind="article")
        self.model.page = dict(points=[dict(text=t, quote=t) for t in points], doubt="По пересказу канала")
        self.feed("feed:a", at("08:00"), *[f"Atlas source {n}" for n in range(4)])
        self.archive.ingest(dict(schema=1, mode="live", source="feed:a", run="post", adapter_revision="t:1",
                                 observed_at=at("08:01"), compact=True, items=[dict(
                                     external_id="post", title="Atlas прогнозы", source_url="https://t.me/example/1",
                                     published_at=at("08:01"), metadata=dict(post=True), text=". ".join(points))]))
        self.tick(at("08:03"))
        card, = self.wire.cards()
        self.assertIn("По пересказу канала", card["text"])
        self.assertIn(points[-1], card["text"])

    def test_a_secondary_post_can_have_the_only_readable_original(self):
        points = ["У агентов будет бюджет", "Обучение станет дороже", "К июлю ждут 100 роботов", "Проверка займёт год"]
        self.model.story = dict(kind="article")
        self.model.page = dict(points=[dict(text=t, quote=t) for t in points])
        url = "https://author.example/atlas"
        self.pages[url] = dict(url=url, text=". ".join(points), links=[])
        self.archive.grant(PROJECT, "feed:a")
        self.models.allow(PROJECT, "feed:a", providers=[URL])
        self.archive.ingest(dict(schema=1, mode="live", source="feed:a", run="post", adapter_revision="t:1",
                                 observed_at=at("08:01"), compact=True, items=[dict(
                                     external_id=str(n), title="Atlas прогнозы", source_url=f"https://t.me/example/{n}",
                                     published_at=at("08:01"), metadata=dict(post=True), links=links,
                                     text="Обсуждают прогнозы") for n, links in enumerate([[], [url]], 1)]))
        self.tick(at("08:03"))
        card, = self.wire.cards()
        self.assertIn(url, card["text"])
        self.assertIn(points[-1], card["text"])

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
        self.assertIn('href="https://a.example/13">https://a.example/13</a> · 29 декабря, 08:00 · ещё публикаций: 1', card["text"])
        self.assertEqual(self.model.stages(), ["triage", "choice", "card"])
        self.restart()
        self.tick(at("08:02"))
        # The same event from another source, also weeks later, is recognised by what was sent.
        self.feed("feed:c", at("08:10"), "Atlas 2 released, says vendor")
        self.tick(at("08:12"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertEqual(self.model.stages().count("card"), 1)
        self.assertIn("Уже приходило: «Вышел Atlas 2»", search(self.archive.db, PROJECT, USER, "says vendor", decisions=True)[0]["reason"])
        self.assertEqual(self.bot.delays(at("08:16"))["median"], 60)

    @patch.object(Reader, "gap", 0)
    def test_every_story_comes_at_any_hour_and_loud_news_rings_by_day(self):
        self.feed("feed:a", at("10:00"), *[f"Beam номер {'я' * n}" for n in range(1, 31)])
        for minute in range(1, 35):
            self.tick(at(f"10:{minute:02}"))
        self.assertEqual(len(self.wire.cards()), 30)
        self.assertEqual(self.bot.delays(at("10:40"))["sent"], 30)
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
            self.assertIn(reason, search(self.archive.db, PROJECT, USER, "рассказ " + "я" * hour, decisions=True)[0]["reason"])
        self.model.story = dict(score=9, level="strong")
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
        self.assertRegex(self.model.prompts[-1][2], r"\([a-z]{4}\) 01\.12 08:02 Вышел Atlas 2 — Стало")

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
        self.assertEqual(search(self.archive.db, PROJECT, USER, "утром", decisions=True)[0]["stage"], "room")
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
                self.tick(at("08:20"))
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
        self.assertEqual(self.models.today()["limit"], 1)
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
                ("strong", "news", {}, "🔥 Важное", False), ("news", "news", dict(doubt=None), "📰 Новость", True), ("news", "news", dict(doubt="null"), "📰 Новость", True),
                ("loud", "news", {}, "📰 Новость", True), (None, "news", {}, "📰 Новость", True),
                ("news", "tool", {}, "🛠 Инструмент", True), ("strong", "tool", {}, "🔥 Важное · Инструмент", False),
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

    def test_a_copied_card_has_all_a_post_needs(self):
        self.pages["https://a.example/13"] = dict(url="https://news.example/atlas?a=1&b=2", text="Подробности", links=[])
        self.model.page = dict(doubt="Цену назвал <один> канал", links=[1])
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        text = article.unescape(re.sub(r"<[^>]+>", "", self.wire.cards()[0]["text"].replace("&lt;", "‹").replace("&gt;", "›")))
        for words in ("Вышел Atlas 2", "Стало ‹вдвое› дешевле.", "Чем полезно: ", "Не подтверждено: Цену назвал ‹один› канал",
                      "https://news.example/atlas?a=1&b=2 · 29 декабря, 08:00"):
            self.assertIn(words, text)

    def test_a_like_and_a_dislike_replace_each_other(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("08:02"))
        rows = self.wire.cards()[0]["reply_markup"]["inline_keyboard"]
        self.assertEqual([[b["text"] for b in row] for row in rows],
                         [["👍 Нравится", "👎 Не нравится"], ["Повтор", "Старое", "Почему здесь"]])
        key = rows[0][0]["callback_data"].split()[1]
        marks = lambda when: [m["action"] for m in self.bot.feedback.list(PROJECT, str(USER), at=at(when))]
        # An older card has the button "write", and the previous version kept such marks.
        self.bot.feedback.record(PROJECT, str(USER), self.archive.db.execute("SELECT assessment_id FROM assessments").fetchone()[0],
                                 "write", key="old", at=at("08:03"))
        for n, (command, left, shown) in enumerate((
                ("miss", ["miss"], ["👍 Нравится", "✓ 👎 Не нравится"]), ("write", ["like"], ["✓ 👍 Нравится", "👎 Не нравится"]),
                ("miss", ["miss"], ["👍 Нравится", "✓ 👎 Не нравится"]), ("like", ["like"], ["✓ 👍 Нравится", "👎 Не нравится"]),
                ("undo-write", [], ["👍 Нравится", "👎 Не нравится"]))):
            when = f"08:{n+10}"
            self.command(f"{command} {key}", at(when), callback=str(n), message=dict(message_id=1))
            self.assertEqual(marks(when), left)
            self.assertEqual([b["text"] for b in self.wire.calls[-1][1]["reply_markup"]["inline_keyboard"][0]], shown)
        self.assertEqual(len(self.wire.sent()), 1)      # no message besides the card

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
                    for minute in range(2, 40):
                        self.tick(at(f"08:{minute:02}"))
                    self.assertEqual(sorted(re.findall("Atlas|Beam|Radar", " ".join(m["text"] for m in self.wire.chat.values()))),
                                     ["Atlas", "Beam", *["Radar"] * menu])
                    self.assertEqual(self.bot.status(at=at("08:40"))["delivery"], {"sent": 2})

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
                self.tick(at("09:02"))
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
        self.tick(at("09:02"))
        self.assertEqual(len(self.wire.cards()), 1)

    @patch.object(Reader, "gap", 0)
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
                for minute in range(30, 60):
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
            self.wire("sendMessage", self.bot._reply("Вышел Atlas 2"))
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
        self.assertRegex(self.model.prompts[-1][2], r"Уже приходило:\n\([a-z]{4}\) ")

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
        self.tick(at("08:20"))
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
        self.assertEqual(marked["text"], "✓ 👎 Не нравится")
        self.assertEqual(len(self.wire.cards()), 1)
        self.feed("feed:a", at("11:00"), "Beam для голоса")
        self.tick(at("12:00"))
        self.assertIn("m1. мимо: Вышел Atlas 2", self.model.prompts[-2][1])
        self.command(marked["callback_data"], at("12:01"), callback="2", message=dict(message_id=1))
        self.assertEqual(self.bot.feedback.list(PROJECT, str(USER), at=at("12:02")), [])

    def test_a_refusal_is_explained(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Рецепт пирога")
        self.tick(at("08:02"))
        self.assertFalse(search(self.archive.db, PROJECT, USER, "пирога"))
        job, = search(self.archive.db, PROJECT, USER, "ПИРОГА", decisions=True)
        self.assertEqual((job["stage"], job["score"], job["reason"]), ("triage", 2, "не его тема"))
        card, = search(self.archive.db, PROJECT, USER, "atlas", message=1)
        self.assertEqual(card["links"][0], "https://a.example/13")
        self.assertFalse(search(self.archive.db, PROJECT, USER + 1))
        self.archive.revoke(PROJECT, "feed:a")
        self.assertFalse(search(self.archive.db, PROJECT, USER, decisions=True))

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
            with patch.object(self.desk, "_ask", return_value=dict(title="Atlas", what="", why="", links=numbers, event="2026-12-29", basis="Анонс")):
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
