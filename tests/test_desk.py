"""The unattended digest from feeds to the owner's chat. The model, the pages and Telegram are recorded."""
import json
import re
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from radar import Archive, article, service
from radar.delivery import Later
from radar.desk import Desk
from radar.models import Models, Route
from radar.reader import Reader

USER, PROJECT, URL = 123456, "news", "https://models.example/v1"
MSK = timezone(timedelta(hours=3))


def at(clock, day=29):
    hour, minute = map(int, clock.split(":"))
    return datetime(2026, 12, day, hour, minute, tzinfo=MSK).isoformat()


class Model:
    """Scores by a word of the headline, chooses everything from 7, joins headlines about Atlas."""
    def __init__(self):
        self.prompts, self.fail, self.garbage, self.ideas, self.urgent, self.mark, self.known = [], None, {}, [], None, {}, []

    def stages(self):
        return [stage for stage, _, _ in self.prompts]

    def __call__(self, route, body):
        system, user = (m["content"] for m in body["messages"])
        stage = "urgent" if "Следующая подборка будет позже" in system else "triage" if "поток новостей" in system else "choice" if "редактор личной" in system else (
            "topics" if "размечаешь посты" in system else "ideas" if "инфоповодов" in system else "card")
        self.prompts.append((stage, system, user))
        if stage in self.garbage:
            return dict(choices=[dict(message=dict(content=self.garbage[stage]), finish_reason="stop")],
                        usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))
        if self.fail == stage:
            raise TimeoutError
        lines = re.findall(r"^(\d+)\. \[.*?\] (.*)$", user.partition("\n\nУже приходило")[0], re.M)
        if stage == "triage":
            answer = dict(items=[dict(n=int(n), s=9 if "Atlas" in t else 7 if "Beam" in t else 2,
                                      why="не его тема" if "Рецепт" in t else "по теме", **self.mark) for n, t in lines])
        elif stage == "urgent":
            answer = dict(story=self.urgent, known=self.known)
        elif stage == "topics":
            answer = dict(items=[dict(n=int(n), topic="инструменты и сервисы" if "инструмент" in t else "происшествия и безопасность",
                                      form="новость") for n, t in re.findall(r"^(\d+)\. (.*)$", user, re.M)])
        elif stage == "ideas":
            answer = dict(ideas=self.ideas)
        elif stage == "choice":
            atlas = [int(n) for n, t in lines if "Atlas" in t]
            beam = [int(n) for n, t in lines if "Beam" in t]
            past = re.findall(r"^(p\d+)\. \S+ (.*)$", user, re.M)
            known = next((p for p, title in past if "Atlas" in title), None)
            stories = [dict(main=beam[0], also=[], kind="tool", score=7, title="Вышел Beam", why="пригодится")] if beam else []
            if atlas and not known:
                stories.insert(0, dict(main=atlas[0], also=atlas[1:], kind="news", score=9,
                                       title="Вышел Atlas 2", why="касается работы"))
            answer = dict(stories=stories, repeats=[dict(n=n, sent=known) for n in atlas] if known else [], left=[])
        else:
            title = re.search(r"(?:Событие|Инструмент): (.*)", user)[1]
            answer = dict(title=title, what="Стало <вдвое> дешевле.", why="Можно попробовать сегодня.", links=[1], **{"try": "Запусти пример."})
        return dict(choices=[dict(message=dict(content=json.dumps(answer, ensure_ascii=False)), finish_reason="stop")],
                    usage=dict(prompt_tokens=100, completion_tokens=10, total_tokens=110, cost_rub=1.5))


class Wire:
    def __init__(self):
        self.calls = []

    def __call__(self, method, payload):
        self.calls.append((method, payload))
        return dict(message_id=len(self.calls)) if method == "sendMessage" else True

    def sent(self):
        return [payload for method, payload in self.calls if method == "sendMessage"]


class Stand(unittest.TestCase):
    """An archive, a recorded model and a recorded chat."""
    ideas = alarms = 0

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
        self.bot.configure(urgent_limit=self.alarms)
        if not self.archive.db.execute("SELECT 1 FROM model_limits").fetchone():
            self.models.budgets(10**12, {PROJECT: 10**12}, daily=100_000_000)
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
        report = service.desk_step(self.desk, self.bot, when, ideas=self.ideas)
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


class DeskTests(Stand):
    def test_a_day_becomes_silent_cards_once_and_repeats_are_joined(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Рецепт пирога")
        self.feed("feed:b", at("08:05"), "Atlas 2 is out", "Beam для голоса")
        self.tick(at("09:00"))
        self.assertEqual((self.wire.sent(), self.model.stages()), ([], ["triage"]))
        self.tick(at("10:01"))
        first, second = self.wire.sent()
        self.assertTrue(first["disable_notification"])
        self.assertIn("<b>Вышел Atlas 2</b>", first["text"])
        self.assertIn("&lt;вдвое&gt;", first["text"])
        self.assertIn('href="https://a.example/13">a.example</a> · 29 декабря, 08:00 · ещё публикаций: 1', first["text"])
        self.assertIn("<b>Задача:</b>", second["text"])
        self.assertIn("<b>Как проверить:</b> Запусти пример.", second["text"])
        self.assertEqual(self.model.stages(), ["triage", "choice", "card", "card"])
        self.restart()
        self.tick(at("10:02"))
        self.tick(at("12:00"))
        self.assertEqual((len(self.wire.sent()), len(self.model.prompts)), (2, 4))
        # The same event from another source in the evening is recognised by what was sent.
        self.feed("feed:c", at("15:00"), "Atlas 2 released, says vendor")
        self.tick(at("18:01"))
        self.assertEqual(len(self.wire.sent()), 2)
        self.assertIn("Уже приходило: «Вышел Atlas 2»", self.command("/archive says vendor", at("18:05"))["text"])

    def test_a_break_in_the_middle_neither_pays_nor_chooses_twice(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Beam для голоса")
        original, seen = self.desk.write, []

        def dies(story, *args):
            seen.append(story)
            if len(seen) == 2:
                raise KeyboardInterrupt
            return original(story, *args)

        self.desk.write = dies
        with self.assertRaises(KeyboardInterrupt):
            self.tick(at("10:00"))
        self.assertEqual(self.model.stages(), ["triage", "choice", "card"])
        self.restart()
        self.tick(at("10:06"))
        self.assertEqual(self.model.stages(), ["triage", "choice", "card", "card"])
        self.assertEqual(len(self.wire.sent()), 2)

    def test_silent_provider_is_asked_rarely_and_the_digest_comes_late(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("09:00"))
        self.model.fail = "choice"
        for minute in range(12):
            self.tick(at(f"10:{minute:02}"))
        self.assertEqual(self.model.stages().count("choice"), 3)
        self.assertIn("собирается", self.command("/settings", at("10:12"))["text"])
        self.model.fail = None
        self.tick(at("10:16"))
        self.assertIn("Atlas", self.wire.sent()[-1]["text"])

    def test_daily_limit_stops_the_models_until_midnight_and_collection_goes_on(self):
        self.models.budgets(10**12, {PROJECT: 10**12}, daily=1_500_000)
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("09:00"))
        self.assertEqual(self.tick(at("10:00"))["stopped"], "budget")
        self.assertEqual(self.model.stages(), ["triage"])
        text = self.command("/settings", at("10:01"))["text"]
        self.assertIn("Модели сегодня: 1,50 ₽ из 1,50 ₽", text)
        self.assertIn("лимит почти исчерпан", text)
        self.feed("feed:a", at("23:30"), "Beam для голоса")
        self.assertEqual(self.archive.reports(PROJECT)[-1]["accepted"], 1)
        self.tick(at("09:00", 30))
        self.assertEqual(self.model.stages(), ["triage", "triage"])

    def test_late_start_still_delivers_and_a_missed_day_does_not_flood(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("12:30"))
        self.assertEqual(len(self.wire.sent()), 1)
        self.feed("feed:a", at("17:00"), "Beam для голоса")
        self.tick(at("21:30"))
        self.assertEqual(len(self.wire.sent()), 1)

    def test_a_refused_connection_or_a_rate_limit_delays_the_digest_and_loses_nothing(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Beam для голоса")
        self.bot.transport = lambda method, payload: (_ for _ in ()).throw(Later())
        self.tick(at("10:00"))
        self.bot.transport = self.wire
        self.tick(at("10:01"))
        self.assertEqual(len(self.wire.sent()), 2)

    def test_cards_stuck_in_an_outage_do_not_push_out_the_next_digest(self):
        self.bot.configure(digest_limit=1)
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.now = at("10:00")
        service.desk_step(self.desk, self.bot, self.now)
        self.feed("feed:a", at("17:00"), "Beam для голоса")
        self.tick(at("18:00"))
        self.assertEqual(len(self.wire.sent()), 2)

    def test_a_useless_answer_is_asked_again(self):
        broken = ('{"title": "обры', '{"error":"try later"}')
        for stage, answers in dict(choice=(*broken, '{"stories":null}', '{"stories":["Atlas"]}'), card=broken).items():
            for words in answers:
                with self.subTest(stage=stage, words=words):
                    self.setUp()
                    self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
                    self.model.garbage = {stage: words}
                    self.assertEqual(self.tick(at("10:00"))["stopped"], "invalid")
                    self.model.garbage = {}
                    self.tick(at("10:06"))
                    self.assertIn("Atlas", self.wire.sent()[-1]["text"])

    def test_headlines_without_a_verdict_are_read_again(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.model.garbage = {"triage": '{"items":[]}'}
        self.assertEqual(self.tick(at("09:00"))["stopped"], "invalid")
        self.model.garbage = {}
        self.tick(at("10:00"))
        self.assertEqual(len(self.wire.sent()), 1)

    def test_half_of_a_character_from_a_model_or_a_page_breaks_nothing(self):
        self.model.garbage = {"triage": r'{"items":[{"n":1,"s":9,"why":"\ud83d"}]}'}
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("10:00"))
        self.assertEqual(self.model.stages().count("triage"), 1)
        self.assertEqual(len(self.wire.sent()), 1)

    def test_a_slot_waits_for_the_first_news(self):
        self.archive.grant(PROJECT, "feed:a")
        self.tick(at("10:00"))
        self.feed("feed:a", at("10:20"), "Вышел Atlas 2")
        service.desk_step(self.desk, self.bot, at("10:20"), hold=True)
        self.assertEqual(self.wire.sent(), [])
        self.tick(at("10:30"))
        self.assertEqual(len(self.wire.sent()), 1)

    def test_time_inside_the_quiet_hours_is_refused_with_words(self):
        self.assertIn("попадает в тишину", self.command("/schedule 23:30", at("12:00"))["text"])
        self.assertIn("ЧЧ:ММ", self.command("/schedule утром", at("12:00"))["text"])
        self.assertIn("10:00, 18:00", self.command("/settings", at("12:00"))["text"])

    def test_a_page_of_links_is_read_in_time(self):
        body = "<p>" + "Настоящий текст статьи о выпуске модели. " * 3 + "</p>"
        text = body + "".join(f'<a href="/{n}">x</a>' for n in range(200_000)) + f'<a href="/{"x" * 5000}">y</a>'
        with patch.object(article, "request", return_value=("https://a.example/", "text/html", text)):
            started = time.monotonic()
            page = article.read("https://a.example/")
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("Настоящий", page["text"])
        self.assertEqual(len(page["links"]), article.LINKS)

    def test_marks_change_the_card_in_place_and_reach_the_next_choice(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("10:00"))
        card, = self.wire.sent()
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
        self.assertEqual(len(self.wire.sent()), 1)
        self.feed("feed:a", at("11:00"), "Beam для голоса")
        self.tick(at("12:00"))
        self.assertIn("m1. мимо: Вышел Atlas 2", self.model.prompts[-1][1])
        self.command(marked["callback_data"], at("12:01"), callback="2", message=dict(message_id=1))
        self.assertEqual(self.bot.feedback.list(PROJECT, str(USER), at=at("12:02")), [])

    def test_a_refusal_is_explained(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Рецепт пирога")
        self.tick(at("10:00"))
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
        self.tick(at("09:00"))
        job, = self.desk.since(at("09:01"), status="pending")
        story = dict(main=job["assessment_id"], also=[], title="Atlas", why="")
        vendor, post = "https://vendor.example/atlas", "https://x.com/atlas/status/5"
        for numbers, expected in (([2], vendor), ([3], page), ([9], page), (["https://evil.example"], page), (None, page), ([3, 2], vendor),
                                  ([4], post), ([4, 2], post), ([2, 4], vendor), ([5], page), ([1, 4], page)):
            with patch.object(self.desk, "_ask", return_value=dict(title="Atlas", what="", why="", links=numbers)):
                card = self.desk.write(story, [job], {page: self.pages[page]}, at("09:01"), [])
            self.assertEqual(card["url"], expected)

    def test_a_detail_of_a_known_story_waits_and_a_strong_fact_does_not(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("10:00"))
        def answer(number, score):
            return json.dumps(dict(stories=[dict(main=number, also=[], kind="news", score=score, title="Atlas: новое", why="", sent="p1")]))
        self.feed("feed:b", at("11:00"), "Atlas в подробностях")
        self.model.garbage["choice"] = answer(1, 7)
        self.tick(at("18:01"))
        self.assertEqual(len(self.wire.sent()), 1)
        self.assertIn("Уже приходило: «Вышел Atlas 2»", self.command("/archive подробностях", at("18:02"))["text"])
        self.feed("feed:b", at("19:00"), "Atlas стал платным")
        self.model.garbage["choice"] = answer(1, None)      # without a score the first reading decides, here 9
        self.tick(at("10:00", 30))
        self.assertIn("<b>Atlas: новое", self.wire.sent()[-1]["text"])

    def test_strong_news_without_room_comes_as_lines_under_the_last_card_once(self):
        self.ideas = 2
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2", "Beam для голоса", "Beam <для> видео")
        self.model.garbage["choice"] = json.dumps(dict(stories=[dict(main=1, also=[], kind="news", score=9, title="Вышел Atlas 2", why="")],
                                                       more=[dict(n=2, title="Beam заговорил"), dict(n=3, title="Beam <снимает>"),
                                                             dict(n=2, title="Ещё раз"), dict(n=1, title="Atlas"), dict(n=77, title="Нет такой"), dict(n=3)]))
        self.tick(at("10:00"))
        message, = self.wire.sent()
        lines = message["text"].partition("Коротко, что ещё было</b>\n")[2].splitlines()
        self.assertEqual([re.sub("<.*?>", "", line) for line in lines], ["– Beam заговорил", "– Beam &lt;снимает&gt;"])
        self.assertIn("Пришла одной строкой: «Beam заговорил»", self.command("/archive голоса", at("10:05"))["text"])
        self.assertNotIn("Beam", self.command("/archive", at("10:06"))["text"])
        self.model.garbage.clear()
        self.feed("feed:b", at("12:00"), "Beam получил голос")
        self.tick(at("18:01"))
        asked = [user for stage, _, user in self.model.prompts if stage == "choice"]
        self.assertIn("Beam заговорил", asked[1].partition("Уже приходило")[2])
        self.assertIn("Beam для голоса", next(user for stage, _, user in reversed(self.model.prompts) if stage == "ideas"))
        self.feed("feed:a", at("19:00"), "Опять Atlas 2")          # the address of the first card
        self.model.garbage["choice"] = json.dumps(dict(stories=[], more=[dict(n=1, title="Atlas строкой")]))
        self.tick(at("10:00", 30))
        self.assertIn("Уже приходило: «Вышел Atlas 2»", self.command("/archive опять", at("10:05", 30))["text"])

    def test_a_withdrawn_source_removes_its_line_and_the_order_survives_a_restart(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.feed("feed:b", at("08:01"), *[f"Beam номер {n}" for n in range(1, 6)])
        self.model.garbage["choice"] = json.dumps(dict(stories=[dict(main=1, also=[], kind="news", score=9, title="Вышел Atlas 2", why="")],
                                                       more=[dict(n=n, title=f"Строка {n}") for n in (4, 2, 6, 3, 5)]))
        self.model.fail = "card"
        self.tick(at("10:00"))
        self.model.fail = None
        self.restart()
        self.now = at("10:06")
        service.desk_step(self.desk, self.bot, self.now, ideas=0)
        job, = self.bot.jobs(self.now, 1, "selected")
        self.assertEqual(re.findall(r"Строка (\d)", self.bot.card(job)), list("42635"))
        self.archive.revoke(PROJECT, "feed:b")
        self.assertNotIn("Строка", self.bot.card(job))

    def test_settings_say_that_the_digest_waits_for_money(self):
        self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
        self.tick(at("09:00"))
        self.models.budgets(10**12, {PROJECT: 10**12}, daily=1)
        self.tick(at("10:01"))
        self.assertEqual(self.wire.sent(), [])
        self.assertIn("10:00: дневной лимит на модели исчерпан", self.command("/settings", at("10:02"))["text"])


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
