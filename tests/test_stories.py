"""One story is one message, and the money lasts the whole day. Real failures of 30.12.2026–01.01.2027."""
from datetime import timedelta
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from radar import desk, service
from radar.desk import codes, prior
from radar.events import moment
from radar.models import Models, Route
from tests.test_desk import PROJECT, URL, Stand, at, sent_cards


def sends(**more):
    """An editor that takes every record for a story of its own."""
    return lambda items, lines: [dict(n=int(n), do="send", kind="news", score=8, level="news", title=title, why="по теме",
                                      card=None, new=None, event=None, basis=None, **more) for n, title in lines]


class StoryTests(Stand):
    def told(self, when, title, **story):
        """A card the reader has already got."""
        self.model.decide, before = sends(), len(self.wire.cards())
        self.model.events = {title: dict(s=9, e="-".join(re.findall("[a-z0-9]+", title.lower())) or "story")}
        self.feed("feed:a", at(when), title)
        self.tick((moment(at(when)) + timedelta(minutes=2)).isoformat())
        self.assertEqual(len(self.wire.cards()), before + 1)

    def rejected(self, title):
        return next(job for job in self.desk.since(self.now, status="rejected") if job["item"]["title"] == title)

    def edits(self):
        return [payload["text"] for method, payload in self.wire.calls if method == "editMessageText"]

    def test_a_repeat_tied_to_an_unrelated_card_is_not_believed(self):
        """«SpaceX covertly used Claude» was closed as a repeat of a card about Codex Cloud."""
        title = "SpaceX covertly used Claude to train Grok"
        for check, came in ((dict(rel="other", card=None), 2), (dict(rel="same"), 1)):
            with self.subTest(check=check):
                self.setUp()
                self.told("08:00", "Codex Cloud получил новые лимиты")
                def wrong(items, lines):
                    return [dict(n=int(n), do="same", card=self.code) for n, _ in lines]
                self.code = codes(self.desk.sent(at("08:05")))[0]
                self.model.decide, self.model.verdict = wrong, dict(check, card=check.get("card", self.code))
                self.model.events = {"SpaceX": dict(s=9, e="spacex-grok-claude")}
                self.feed("feed:b", at("12:00"), title)
                for minute in (2, 6, 20):
                    self.tick(at(f"12:{minute:02}"))
                self.assertIn("check", self.model.stages())
                self.assertEqual(len(self.wire.cards()), came)

    def test_a_doubtful_repeat_waits_when_the_second_look_gives_nothing(self):
        self.told("08:00", "Codex Cloud получил новые лимиты")
        code, = codes(self.desk.sent(at("08:05")))
        self.model.decide = lambda items, lines: [dict(n=int(n), do="same", card=code) for n, _ in lines]
        self.model.events = {"SpaceX": dict(s=9, e="spacex-grok-claude")}
        self.model.verdict = dict(n=99)         # an answer about no record of the question
        self.feed("feed:b", at("12:00"), "SpaceX covertly used Claude to train Grok")
        self.tick(at("12:02"))
        job, = [job for job in self.desk.since(self.now) if "SpaceX" in job["item"]["title"]]
        self.assertEqual(job["status"], "pending")

    def test_a_fact_from_a_later_card_of_the_story_is_no_continuation_of_the_first(self):
        """«Google says hacker stole code» came again: it was compared with the first card, not with the second."""
        self.told("08:00", "Google подтвердила взлом Gemini")
        first = self.desk.sent(at("08:05"))[0]
        self.model.story, self.model.decide = dict(fresh="Google: код скопирован"), None
        code = codes([first])[0]
        self.model.decide = lambda items, lines: [dict(sends()(items, lines)[0], card=code, new="Google: код скопирован")]
        self.model.verdict = dict(rel="event", card=code, when="after", new="Google: код скопирован")
        self.model.events = {"Google": dict(s=9, e="gemini-statement")}
        self.feed("feed:b", at("12:00"), "Google: код скопирован, модели целы")
        self.tick(at("12:02"))
        self.assertEqual(len(self.wire.cards()), 2)
        second = self.desk.sent(at("12:05"))[1]
        self.assertEqual(second["card"]["before"], first["assessment_id"])
        later = codes(self.desk.sent(at("12:05")))[1]
        self.model.verdict = dict(rel="same", card=later)
        self.feed("feed:c", at("18:00"), "Hacker stole two models, says company")
        self.model.events = {"Hacker": dict(s=9, e="hacker-stole")}
        self.tick(at("18:02"))
        question = [user for stage, _, user in self.model.prompts if stage == "check"][-1]
        self.assertEqual({name for name, _ in sent_cards(question)}, {code, later})
        self.assertEqual(len(self.wire.cards()), 2)
        self.assertEqual(self.rejected("Hacker stole two models, says company")["reason"], "Уже приходило: «Google: код скопирован, модели целы»")

    def test_a_continuation_comes_only_when_its_page_shows_the_new_fact(self):
        """«Anthropic shuts down tool after users cancel» looked new by its headline alone."""
        for fresh, came in ((None, 1), ("нет", 1), ("Atlas открыли всем", 2)):
            with self.subTest(fresh=fresh):
                self.setUp()
                self.feed("feed:a", at("08:00"), "Вышел Atlas 2")
                self.tick(at("08:02"))
                self.model.story = dict(sent="p1", fresh="Atlas открыли всем", score=9)
                self.model.page = dict(fresh=fresh)
                self.feed("feed:b", at("12:00"), "Atlas открыт")
                self.tick(at("12:02"))
                self.assertEqual(len(self.wire.cards()), came)

    def test_retellings_within_three_hours_add_details_to_one_message(self):
        """NYT about SpaceX and Claude came as five messages in two hours."""
        self.told("08:00", "SpaceX тайно учила Grok на Claude")
        code, = codes(self.desk.sent(at("08:05")))
        facts = ["Копирование продолжалось больше года", "Доступ отключён также сотрудникам Tesla",
                 "Ноябрьская жалоба осталась без ответа", "Четвёртая подробность лишняя"]
        for n, fact in enumerate(facts):
            # The model insists on a new event. What comes this soon is another side of the same publication.
            self.model.decide = lambda items, lines, fact=fact: [dict(sends()(items, lines)[0], card=code, new=fact)]
            self.model.verdict = dict(rel="event", card=code, when="after" if n < 2 else "unknown", new=fact)
            self.model.events = {"SpaceX": dict(s=9, e="spacex-grok-claude")}
            self.feed("feed:b", at(f"08:{15 + 10 * n}"), f"SpaceX и Claude, пересказ {'я' * (n + 1)}")
            self.tick(at(f"08:{21 + 10 * n}"))
            self.tick(at(f"08:{22 + 10 * n}"))
        self.assertEqual(len(self.wire.cards()), 1)
        text = self.edits()[-1]
        for fact in facts[:3]:
            self.assertIn(fact, text)
        self.assertNotIn(facts[3], text)
        self.assertIn("Дополнено 08:21:", text)
        edits = len(self.edits())
        self.tick(at("08:59"))
        self.assertEqual(len(self.edits()), edits)      # the message is changed once for each detail

    def test_nothing_is_added_to_a_card_after_three_hours(self):
        self.told("08:00", "SpaceX тайно учила Grok на Claude")
        code, = codes(self.desk.sent(at("08:05")))
        self.model.decide = lambda items, lines: [dict(n=int(n), do="more", card=code, new="Копирование продолжалось больше года") for n, _ in lines]
        self.model.verdict = dict(rel="more", card=code, new="Копирование продолжалось больше года")
        self.model.events = {"SpaceX": dict(s=9, e="spacex-grok-claude")}
        self.feed("feed:b", at("11:10"), "SpaceX и Claude, поздний пересказ")
        self.tick(at("11:16"))
        self.tick(at("11:17"))
        self.assertEqual((len(self.wire.cards()), self.edits()), (1, []))

    def test_the_answer_of_the_other_side_soon_after_the_news_is_a_message(self):
        """Musk answered within hours that he had cut the access himself."""
        self.told("08:00", "Anthropic закрыла SpaceX доступ к Claude")
        code, = codes(self.desk.sent(at("08:05")))
        fact = "Маск: доступ отключил он сам, его уже вернули"
        self.model.decide = lambda items, lines: [dict(sends()(items, lines)[0], card=code, new=fact)]
        self.model.verdict = dict(rel="event", card=code, when="after", new=fact)
        self.model.events = {"Musk": dict(s=9, e="musk-cut-off-claude")}
        self.feed("feed:b", at("09:00"), "Musk says he cut them off himself")
        self.tick(at("09:02"))
        self.assertEqual(len(self.wire.cards()), 2)
        self.assertIn("Продолжение", self.wire.cards()[1]["text"])

    def test_a_card_keeps_its_name_and_the_question_its_beginning(self):
        """Numbers of records were taken for numbers of cards, and every new card changed the whole question."""
        for hour, title in ((8, "Первая история"), (9, "Вторая история"), (10, "Третья история")):
            self.told(f"{hour:02}:00", title)
        past = self.desk.sent(at("10:30"))
        self.assertEqual(codes(past)[:2], codes(past[:2]))
        self.assertEqual(len(set(codes(past))), 3)
        self.assertTrue(all(re.fullmatch("[a-z]{4,}", code) for code in codes(past)))
        whole, shorter = (prior(cards, set(), at("10:30")).strip() for cards in (past, past[:2]))
        self.assertTrue(whole.startswith(shorter))


class PaceTests(Stand):
    def questions(self, stage="choice"):
        return self.model.stages().count(stage)

    def spend(self, rubles):
        """Money the day has already cost."""
        self.patched = patch.object(Models, "today", lambda models: dict(spent=int(rubles * 1e6), left=int((100 - rubles) * 1e6), limit=100_000_000))
        self.patched.start()
        self.addCleanup(self.patched.stop)

    def test_ordinary_news_waits_two_minutes_for_company_and_hot_news_does_not(self):
        for score, minutes in ((8, 2), (9, 0)):
            with self.subTest(score=score):
                self.setUp()
                self.model.mark = dict(s=score, e="atlas-release")
                self.feed("feed:a", at("08:00"), "Atlas")
                self.tick(at("08:01"))
                self.assertEqual(self.questions(), int(minutes == 0))
                self.tick(at("08:02"))
                self.assertEqual(self.questions(), 1)

    def test_a_likely_repeat_waits_longer_but_is_never_dropped(self):
        for score, early, late in ((8, "09:14", "09:15"), (9, "09:04", "09:05")):
            with self.subTest(score=score):
                self.setUp()
                self.model.mark = dict(s=9, e="atlas-2-release")
                self.feed("feed:a", at("08:00"), "Atlas")
                self.tick(at("08:02"))
                self.model.mark = dict(s=score, e="atlas-2-release")
                self.feed("feed:b", at("09:00"), "Atlas 2 is out")
                self.tick(at("09:01"))
                self.tick(at(early))
                self.assertEqual(self.questions(), 1)
                self.tick(at(late))
                self.assertEqual(self.questions(), 2)

    def test_spending_ahead_of_the_clock_slows_ordinary_news_only(self):
        self.desk.plan = 80_000_000
        self.spend(20)
        self.assertEqual(self.desk.pace(at("18:00")), 1)
        self.assertGreater(self.desk.pace(at("02:00")), 2)
        self.spend(75)
        self.assertEqual(self.desk.pace(at("08:00")), desk.SLOWEST)
        self.model.mark = dict(s=8, e="beam")
        self.feed("feed:a", at("08:00"), "Beam")
        self.tick(at("08:02"))
        self.tick(at("08:15"))
        self.assertEqual(self.questions(), 0)
        self.tick(at("08:16"))
        self.assertEqual(self.questions(), 1)       # later, but it comes
        self.model.mark = dict(s=9, e="atlas")
        self.feed("feed:b", at("09:00"), "Atlas")
        self.tick(at("09:01"))
        self.assertEqual(self.questions(), 2)

    def test_the_reserve_is_for_urgent_news_at_any_hour(self):
        """On 31.12 the limit was gone and the feed stood still until midnight."""
        self.models.text = [Route(URL, "m", "k", 1, 1, keep=10_000_000)]
        self.model.mark = dict(s=8, e="beam")
        self.spend(91)
        self.feed("feed:a", at("20:00"), "Beam")
        self.assertIsNone(self.tick(at("20:06"))["stopped"])      # the stream does not rest: a loud story may come next
        self.assertEqual((self.questions("triage"), self.questions()), (1, 0))
        self.model.mark = dict(s=9, e="atlas")
        self.model.story = dict(level="urgent")
        self.feed("feed:b", at("21:00"), "Atlas")
        self.tick(at("21:06"))
        self.assertEqual(len(self.wire.cards()), 1)
        self.patched.stop()
        patch.object(Models, "today", lambda models: dict(spent=0, left=100_000_000, limit=100_000_000)).start()
        self.addCleanup(patch.stopall)
        self.tick(at("00:10", 30))
        self.assertIn("Beam", str(self.wire.cards()[-1]))       # the others wait for the new day

    def test_arxiv_is_read_by_titles_once_and_only_the_chosen_get_a_full_reading(self):
        """922 of 3281 publications of a day were papers, half of them twice."""
        def papers(source, when, *titles):
            self.archive.grant(PROJECT, source)
            self.models.allow(PROJECT, source, providers=[URL])
            self.archive.ingest(dict(schema=1, mode="live", source=source, run=when + source, adapter_revision="t:1", observed_at=when, compact=True,
                                     items=[dict(external_id=t, title=t, text="Аннотация " + t, published_at=when,
                                                 source_url=f"https://arxiv.org/abs/2612.{len(t):05}") for t in titles]))
        names = ["Atlas wins at poker", "A bound for graph kernels", "Yet another benchmark of agents"]
        papers("feed:arxiv_ai", at("08:00"), *names)
        papers("feed:arxiv_cl", at("08:00"), *names)
        self.tick(at("08:02"))
        self.assertEqual(self.model.prompts, [])
        self.tick(at("08:30"))
        stages = self.model.stages()
        self.assertEqual((stages.count("sift"), stages.count("triage")), (1, 1))
        titles, triage = (next(user for stage, _, user in self.model.prompts if stage == wanted) for wanted in ("sift", "triage"))
        self.assertEqual([titles.count(name) for name in names], [1, 1, 1])
        self.assertNotIn("Аннотация", titles)
        self.assertIn("Аннотация Atlas", triage)
        self.assertNotIn("graph kernels", triage)
        papers("feed:arxiv_lg", at("10:00"), *names)        # the same papers in one more section
        self.tick(at("10:40"))
        self.assertEqual(self.model.stages().count("sift"), 1)

    def test_every_call_tells_its_model_and_cached_share(self):
        answer = self.models.transport
        def metered(route, body):
            data = answer(route, body)
            data["usage"]["prompt_tokens_details"] = dict(cached_tokens=60)
            return data
        self.models.transport = metered
        self.feed("feed:a", at("08:00"), "Atlas")
        self.tick(at("08:02"))
        rows = {row["stage"]: row for row in self.models.breakdown()}
        self.assertEqual(set(rows), {"triage", "choice", "card"})
        for row in rows.values():
            self.assertEqual((row["model"], row["calls"], row["cost"], row["cached"]), ("m", 1, 1_500_000, .6))

    def test_the_shipped_desk_asks_only_deepseek_and_pays_within_its_plan(self):
        settings = json.loads(Path("config/radar.json").read_text())["projects"]["news"]["desk"]
        routes = settings["reader"] + settings["editor"]
        self.assertEqual({route["model"] for route in routes}, {"deepseek-v4.1-flash-1017"})
        for route in routes:
            # Measured on 01.01.2027: 15.7 and 56.2 rubles for a million. A reserve must not be less than the bill.
            self.assertGreaterEqual(route["input_price"], 15.7)
            self.assertGreaterEqual(route["output_price"], 56.3)
            self.assertEqual(route["keep"], 10_000_000)
        self.assertLessEqual(settings["plan"] + routes[0]["keep"], 100_000_000)


if __name__ == "__main__":
    unittest.main()
