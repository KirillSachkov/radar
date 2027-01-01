"""One story is one message, and the money lasts the whole day. Real failures of 30.12.2026–01.01.2027."""
from datetime import timedelta
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from radar import desk, freshness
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
        self.tick(at("12:03"))
        self.assertEqual(len(self.wire.cards()), 2)

    def test_a_fact_from_a_later_card_of_the_story_is_no_continuation_of_the_first(self):
        """«Google says hacker stole code» came again: it was compared with the first card, not with the second."""
        self.told("08:00", "Google подтвердила взлом Gemini")
        first = self.desk.sent(at("08:05"))[0]
        self.model.story = dict(fresh="Google: код скопирован")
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
            # Within half an hour even "a new event" is another side of the same publication.
            self.model.decide = lambda items, lines, fact=fact: [dict(sends()(items, lines)[0], card=code, new=fact)]
            self.model.verdict = dict(rel="event" if n < 2 else "more", card=code, when="after", new=fact)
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

    def again(self, clock, title, *, do="same", score=9, label=None, **verdict):
        """A record the editor ties to the only card, and what the second look says about it."""
        code = codes(self.desk.sent(self.now))[0]
        self.model.decide = lambda items, lines: [dict(sends()(items, lines)[0], card=code, do=do, new=verdict.get("new"))]
        self.model.verdict = dict(dict(card=code, when="after"), **verdict)
        self.model.events = {title: dict(s=score, e=label or "-".join(re.findall("[a-z0-9]+", title.lower())) or "other-story")}
        self.feed("feed:b", at(clock), title)
        for minutes in (2, 6):
            self.tick((moment(at(clock)) + timedelta(minutes=minutes)).isoformat())

    def test_a_reversal_within_half_an_hour_is_seen_in_the_message(self):
        """One word tells «закрыла доступ» from «вернула доступ», so likeness of words must not swallow it."""
        self.told("08:00", "Anthropic закрыла SpaceX доступ к Claude")
        fact = "Anthropic вернула SpaceX доступ к Claude"
        self.again("08:20", "Access restored", rel="event", new=fact)
        self.assertEqual(len(self.wire.cards()), 1)
        self.assertIn(fact, self.edits()[-1])

    def test_an_event_without_room_in_the_card_is_a_message(self):
        self.told("08:00", "Anthropic закрыла SpaceX доступ к Claude")
        old = self.desk.sent(self.now)[0]
        old["card"]["more"] = [dict(at=at("08:05"), text=f"Деталь {n}", url="https://a.example") for n in range(3)]
        with self.archive.db:
            self.desk._finish(old)
        self.again("08:10", "It lasted a year", rel="event", when="before", new="Копирование продолжалось больше года")
        self.assertEqual(len(self.wire.cards()), 1)     # what had happened before the card is no new event
        self.again("08:20", "Access restored", rel="event", new="Anthropic вернула SpaceX доступ к Claude")
        self.assertEqual(len(self.wire.cards()), 2)
        self.again("15:00", "It began a year ago", rel="event", when="before", new="Копирование началось год назад")
        self.assertEqual(len(self.wire.cards()), 2)     # hours later too

    def test_events_that_find_no_room_in_one_round_come_in_the_next(self):
        self.told("08:00", "Anthropic закрыла SpaceX доступ к Claude")
        code, = codes(self.desk.sent(self.now))
        facts = ["Доступ вернули", "Маск ответил", "Подан иск", "Штраф назначен", "Договор подписан"]
        self.model.decide = lambda items, lines: [dict(sends()(items, lines)[n], card=code, new=title) for n, (_, title) in enumerate(lines)]
        self.model.verdict = dict(rel="event", card=code, when="after", new=None)
        answer = self.model.__call__
        def called(route, body):        # the second look gives every record a fact of its own
            data = answer(route, body)
            message = data["choices"][0]["message"]
            if "сверяешь новые записи" in body["messages"][0]["content"]:
                titles = dict(re.findall(r"^(\d+)\. \[.*?\] (.*)$", body["messages"][1]["content"], re.M))
                message["content"] = json.dumps(dict(items=[dict(row, new=titles[str(row["n"])]) for row in json.loads(message["content"])["items"]]))
            return data
        self.models.transport = called
        self.model.events = {fact: dict(s=9, e=f"event-{n}") for n, fact in enumerate(facts)}
        self.feed("feed:b", at("08:10"), *facts)
        for minute in (12, 13, 14, 40, 56):
            self.tick(at(f"08:{minute}"))
        told = self.edits()[-1] + "".join(card["text"] for card in self.wire.cards()[1:])
        self.assertEqual([fact in told for fact in facts], [True] * 5)
        self.assertEqual(len(self.wire.cards()), 3)

    def test_the_second_look_finds_the_release_the_editor_took_for_the_announcement(self):
        """Grok 5 was announced in the evening and released at midnight. Labels and words of the two are alike."""
        self.told("08:00", "Маск анонсировал Grok 5")
        self.again("13:00", "Grok 5 beta is out", score=7, label="grok-5", rel="event", new="Grok 5 доступен")
        self.tick(at("13:16"))      # a likely repeat waits for a quarter of an hour
        self.assertEqual(len(self.wire.cards()), 2)

    def test_a_confirmed_event_needs_no_higher_mark_than_the_first_reading_gives(self):
        """The first reading gives a turn of a known story 7, the bar of a continuation is 8."""
        self.told("08:00", "Anthropic закрыла SpaceX доступ к Claude")
        self.again("13:00", "Access restored", score=7, rel="event", new="Anthropic вернула SpaceX доступ к Claude")
        self.assertEqual(len(self.wire.cards()), 2)

    def test_the_earliest_of_the_joined_publications_dates_the_story(self):
        self.feed("feed:a", at("08:00"), "Рецепт")         # the source is no new one, so its late record counts
        for source, title, when in (("feed:a", "Atlas, первый рассказ", at("09:00")), ("feed:b", "Atlas 2", at("10:00", 30))):
            self.archive.grant(PROJECT, source)
            self.models.allow(PROJECT, source, providers=[URL])
            self.archive.ingest(dict(schema=1, mode="live", source=source, run=source, adapter_revision="t:1", observed_at=at("10:00", 30), compact=True,
                                     items=[dict(external_id=title, title=title, text="", published_at=when, source_url=f"https://{source[5:]}.example/1")]))
        self.model.decide = lambda items, lines: [dict(sends()(items, lines)[n], **({} if "Atlas 2" in title else {"do": "join", "with": 1 + ["Atlas 2" in t for _, t in lines].index(True)}))
                                                  for n, (_, title) in enumerate(lines)]
        self.model.page = dict(event="2026-12-29")
        self.tick(at("10:02", 30))
        self.tick(at("10:03", 30))
        self.assertEqual(self.wire.cards(), [])
        self.assertEqual(self.rejected("Atlas 2")["stage"], "freshness")

    def test_an_answer_of_unknown_time_after_half_an_hour_is_a_message(self):
        self.told("08:00", "Anthropic закрыла SpaceX доступ к Claude")
        self.again("10:00", "Musk answers", rel="event", when="unknown", new="Маск: доступ отключил он сам")
        self.assertEqual(len(self.wire.cards()), 2)

    def test_half_an_answer_does_not_confirm_an_unrelated_card(self):
        for verdict in (dict(rel="event", new=None), dict(rel="да"), dict(rel=None)):
            with self.subTest(verdict=verdict):
                self.setUp()
                self.told("08:00", "Codex Cloud получил новые лимиты")
                self.again("12:00", "SpaceX covertly used Claude", **verdict)
                # Asked once more with the same empty answer, it is news of its own: a loud story is not lost.
                self.assertEqual(len(self.wire.cards()), 2)

    def test_a_silent_second_look_does_not_use_up_the_chance_of_a_refuted_repeat(self):
        self.told("08:00", "Codex Cloud получил новые лимиты")
        code, = codes(self.desk.sent(self.now))
        self.model.decide = lambda items, lines: [dict(n=int(n), do="same", card=code) for n, _ in lines]
        self.model.events = {"NSA": dict(s=9, e="nsa-algorithms")}
        self.feed("feed:b", at("12:00"), "NSA names weak algorithms")
        for minute, verdict in ((2, dict(n=99)), (4, dict(rel="other", card=None)), (6, dict(rel="other", card=None))):
            self.model.verdict = verdict
            self.tick(at(f"12:{minute:02}"))
        self.assertEqual(len(self.wire.cards()), 2)
        self.assertIn("Важное", self.wire.cards()[-1]["text"])      # loud for the first reading, so it rings

    def test_a_refuted_repeat_may_still_repeat_a_newer_card(self):
        self.told("08:00", "Codex Cloud получил новые лимиты")
        old, = codes(self.desk.sent(self.now))
        self.model.events = {"NSA": dict(s=9, e="nsa-algorithms")}
        self.model.decide = lambda items, lines: [dict(sends()(items, lines)[0]), dict(n=2, do="same", card=old)][:len(lines)]
        self.model.verdict = dict(rel="other", card=None)
        self.feed("feed:b", at("12:00"), "NSA names weak algorithms", "NSA lists the weak algorithms")
        self.tick(at("12:02"))
        self.assertEqual(len(self.wire.cards()), 2)
        new = codes(self.desk.sent(at("12:03")))[1]
        self.model.decide = lambda items, lines: [dict(n=int(n), do="same", card=new) for n, _ in lines]
        self.model.verdict = dict(rel="same", card=new)
        self.tick(at("12:04"))
        self.assertEqual(len(self.wire.cards()), 2)

    def test_a_detail_only_the_writer_ties_to_a_fresh_card_goes_into_it(self):
        for when, came in (("08:10", 1), ("09:00", 2)):
            with self.subTest(when=when):
                self.setUp()
                self.told("08:00", "SpaceX тайно учила Grok на Claude")
                code, = codes(self.desk.sent(self.now))
                self.model.page = dict(known=code, fresh="Копирование продолжалось больше года")
                self.told_by_page(when)
                self.assertEqual(len(self.wire.cards()), came)
                self.assertEqual(bool(self.edits()), came == 1)

    def told_by_page(self, when):
        title = "Инженеры рассказали подробности"
        self.model.decide, self.model.verdict = sends(), dict(rel="other", card=None)
        self.model.events = {title: dict(s=9, e="engineers-tell")}
        self.feed("feed:b", at(when), title)
        for minutes in (2, 3):
            self.tick((moment(at(when)) + timedelta(minutes=minutes)).isoformat())

    def test_a_morning_publication_of_an_evening_event_lives_a_whole_day(self):
        answer = dict(event="2026-12-28", basis="Заявление компании", earlier=0)
        for seen, now, drop in ((at("10:00"), at("00:01", 30), None), (at("10:00"), at("09:59", 30), None), (at("10:00"), at("10:01", 30), "minor"),
                                (at("10:00", 30), at("12:00", 30), "minor")):
            self.assertEqual(freshness.verdict(answer, [], now, False, seen).get("drop"), drop, (seen, now))

    def test_an_earlier_report_of_the_last_day_moves_the_date_and_an_older_one_denies_it(self):
        answer = dict(event="2026-12-30", basis="Заявление компании", earlier=1)
        for told, drop in ((at("14:00"), None), (at("10:00"), "unknown")):
            result = freshness.verdict(answer, [dict(date="2026-12-29", at=told)], at("12:00", 30), False, at("11:50", 30))
            self.assertEqual((result.get("drop"), result.get("event")), (drop, None if drop else "2026-12-29"))

    def test_a_new_story_like_a_recent_card_gets_a_second_look(self):
        """The editor sent one story twice in other words and named no card."""
        for label, came in (("anthropic-closes-spacex-access", 1), ("meta-opens-lab", 2)):
            with self.subTest(label=label):
                self.setUp()
                self.told("08:00", "Anthropic closes SpaceX access")
                code, = codes(self.desk.sent(self.now))
                self.model.decide, self.model.verdict = sends(), dict(rel="same", card=code)
                self.model.events = {"Доступ": dict(s=9, e=label)}
                self.feed("feed:b", at("12:00"), "Доступ закрыт")
                self.tick(at("12:02"))
                self.tick(at("12:06"))
                self.assertEqual(len(self.wire.cards()), came)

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

    def test_one_failure_does_not_put_an_urgent_story_behind_a_dozen_ordinary_ones(self):
        self.models.text = [Route(URL, "m", "k", 1, 1, keep=10_000_000)]
        self.spend(91)
        self.model.events = {"Beam": dict(s=8, e="beam"), "Atlas": dict(s=9, e="atlas")}
        self.feed("feed:a", at("20:00"), "Atlas", *[f"Beam {'я' * n}" for n in range(1, 13)])
        self.model.garbage = dict(choice="ошибка")
        self.tick(at("20:06"))
        self.model.garbage = {}
        for minute in (10, 20, 30):
            self.tick(at(f"20:{minute}"))
        self.assertEqual(["Atlas" in card["text"] for card in self.wire.cards()], [True])

    def test_ordinary_news_stops_before_one_call_could_touch_the_reserve(self):
        self.models.text = [Route(URL, "m", "k", 1, 1, keep=10_000_000)]
        for spent, scarce in ((87, False), (89, True)):
            self.spend(spent)
            self.assertEqual(self.desk.scarce(), scarce)

    def test_a_story_loud_in_channels_is_urgent_for_the_money(self):
        self.assertEqual([desk.pressing(job) for job in (dict(score=8), dict(score=9), dict(score=7, raised=3), dict(score=None))],
                         [False, True, True, False])
        # Nor does a wrong link send it back under the bar with the mark of the first reading.
        self.assertEqual([self.desk.own_story(job, {})["score"] for job in (dict(score=5, raised=3), dict(score=8, raised=3), dict(score=5))], [7, 8, 5])

    def test_an_ordinary_card_of_a_loud_record_is_paid_from_the_reserve(self):
        self.models.text = [Route(URL, "m", "k", 1, 1, keep=10_000_000)]
        self.spend(91)
        self.model.story = dict(level="news")
        self.feed("feed:a", at("20:00"), "Atlas")
        self.tick(at("20:06"))
        self.assertEqual(len(self.wire.cards()), 1)

    def test_a_card_without_money_waits_for_the_new_day(self):
        self.model.events = {"Beam": dict(s=8, e="beam")}
        self.feed("feed:a", at("20:00"), "Beam", "Beam снова")
        self.model.decide = lambda items, lines: [sends()(items, lines)[0], {"n": 2, "do": "join", "with": 1}][:len(lines)]
        whole = self.models.complete
        self.models.complete = lambda *args, **kw: dict(status="budget") if kw["stage"] == "card" else whole(*args, **kw)
        for minute in range(6, 50, 2):
            self.tick(at(f"20:{minute:02}"))
        self.assertEqual(self.wire.cards(), [])
        self.assertEqual(self.questions(), 1)       # the same choice is not paid for again and again
        self.models.complete = whole
        self.tick(at("00:05", 30))
        self.assertEqual(len(self.wire.cards()), 1)

    def test_a_strange_list_does_not_close_a_hundred_papers(self):
        self.assertEqual([desk.sifted(dict(items=items), 5) for items in ([], [2, 5], ["2"], [dict(n=2)], ["первая"], "2", [None], [6], [1, 6])],
                         [[], [2, 5], [2], [2], None, None, None, None, [1]])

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


class EvenTests(Stand):
    """01.01.2027: nothing from 15:33 to midnight, then ten cards in three minutes."""
    def minutes(self, start, count):
        for n in range(count):
            self.tick((moment(at(start)) + timedelta(minutes=n)).isoformat())

    def left(self):
        """Minutes since 29.12 00:00 when each card left, in the order of the chat."""
        rows = self.archive.db.execute("SELECT attempted FROM bot_delivery WHERE status='sent' ORDER BY message_id")
        return [round((row[0] - moment(at("00:00")).timestamp()) / 60) for row in rows]

    def spend(self, rubles):
        patch.stopall()
        patch.object(Models, "today", lambda models: dict(spent=int(rubles * 1e6), left=int((100 - rubles) * 1e6), limit=100_000_000)).start()
        self.addCleanup(patch.stopall)

    def test_what_gathered_before_midnight_comes_evenly_and_once(self):
        self.models.text = [Route(URL, "m", "k", 1, 1, keep=10_000_000)]
        self.model.decide = sends()
        self.model.events = {f"Beam {n}": dict(s=8, e=f"beam-{n}") for n in range(8)}
        self.spend(91)
        self.feed("feed:a", at("22:00"), *[f"Beam {n} {'я' * n}" for n in range(8)])
        self.minutes("22:01", 119)
        self.assertEqual(self.left(), [])
        self.spend(0)
        self.minutes("23:59", 150)
        left = self.left()
        self.assertEqual(len(left), 8)
        self.assertEqual({b - a for a, b in zip(left, left[1:])}, {15})
        self.assertEqual(len({card["text"] for card in self.wire.cards()}), 8)

    def test_fresh_urgent_news_does_not_stand_in_the_queue_and_old_one_does(self):
        self.model.decide = sends()
        self.model.events = {"Beam": dict(s=8, e="beam"), "Atlas": dict(s=9, e="atlas")}
        self.feed("feed:a", at("10:00"), *[f"Beam {'я' * n}" for n in range(1, 5)])
        self.minutes("10:02", 3)
        self.assertEqual(len(self.wire.cards()), 1)
        loud = sends()
        self.model.decide = lambda items, lines: [dict(row, level="urgent", score=9) for row in loud(items, lines)]
        self.feed("feed:b", at("10:05"), "Atlas")
        self.minutes("10:05", 2)
        self.assertIn("Atlas", self.wire.cards()[-1]["text"])
        self.assertEqual(len(self.wire.cards()), 2)
        self.minutes("10:07", 60)
        self.assertEqual(self.left()[2:], [self.left()[1] + 15 * n for n in (1, 2, 3)])
        # What a pause held for hours is no longer urgent enough to come in a pile.
        self.command("/pause", at("11:10"))
        self.model.events = {"Compass": dict(s=9, e="compass"), "Delta": dict(s=9, e="delta")}
        self.feed("feed:c", at("11:11"), "Compass вышел", "Delta закрыта навсегда")
        self.minutes("11:12", 1)
        self.command("/resume", at("13:00"))
        self.minutes("13:00", 40)
        self.assertEqual([b - a for a, b in zip(self.left()[5:], self.left()[6:])], [15])

    def test_a_story_opens_before_its_urgent_continuation(self):
        for clock, both in (("10:12", True), ("10:50", False)):        # fresh, and seen more than half an hour ago
            with self.subTest(clock):
                self.setUp()
                self.model.decide = sends()
                self.feed("feed:a", at("10:00"), "Atlas", "Beam для голоса")
                self.minutes("10:02", 1)
                waiting, = self.archive.db.execute("""SELECT d.id,a.assessment_id FROM bot_delivery d JOIN bot_cards c ON c.delivery=d.id
                                                      JOIN assessments a USING(assessment_id) WHERE d.status='pending'""").fetchall()
                self.model.events = {"Compass": dict(s=9, e="compass")}
                self.feed("feed:b", at("10:04"), "Compass отозван")
                for minute in range(4, 12):
                    self.now = at(f"10:{minute:02}")
                    self.desk.step(self.now, on_saved=self.bot.on_saved)
                with self.archive.db as db:
                    key, = db.execute("SELECT max(id) FROM bot_delivery").fetchone()
                    self.assertNotEqual(key, waiting["id"])
                    db.execute("UPDATE bot_delivery SET urgent=1 WHERE id=?", (key,))
                    db.execute("""UPDATE assessments SET snapshot=json_set(snapshot,'$.card.before',?,'$.change.urgent',json('true'))
                                  WHERE assessment_id=(SELECT assessment_id FROM bot_cards WHERE delivery=?)""", (waiting["assessment_id"], key))
                self.bot.tick(at=at(clock))
                rows = lambda: [row[0] for row in self.archive.db.execute("SELECT id FROM bot_delivery WHERE status='sent' ORDER BY message_id")]
                self.assertEqual(rows()[1:], [waiting["id"], key][:1 + both])
                self.bot.tick(at=at("11:10"))
                self.assertEqual(rows()[1:], [waiting["id"], key])
                self.assertEqual(self.wire.cards()[-1]["reply_parameters"]["message_id"], 2)

    def test_an_important_card_keeps_its_place_after_its_sound_is_gone(self):
        plain = sends()
        self.model.decide = lambda items, lines: [dict(row, level="strong" if "Atlas" in row["title"] else "news") for row in plain(items, lines)]
        self.feed("feed:a", at("10:00"), *[f"Beam {'я' * n}" for n in range(1, 4)])
        self.feed("feed:b", at("10:04"), "Atlas")
        for clock in ("10:02", "10:04", "10:06"):       # the ordinary ones stand in the queue before it
            self.now = at(clock)
            self.desk.step(self.now, on_saved=self.bot.on_saved)
        self.minutes("10:40", 50)
        self.assertEqual(["Atlas" in card["text"] for card in self.wire.cards()], [True, False, False, False])
        self.assertTrue(self.wire.cards()[0]["disable_notification"])

    def test_an_unanswered_card_counts_for_the_gap_and_a_withdrawn_one_does_not_wait(self):
        self.model.decide = sends()
        self.feed("feed:a", at("10:00"), "Beam", "Beam для голоса")
        self.feed("feed:b", at("10:00"), "Compass вышел")
        self.model.events = {"Compass": dict(s=7, e="compass")}
        self.wire.lost = ["answer"]
        self.minutes("10:02", 1)
        self.assertEqual(self.bot.line(self.archive.db.execute("SELECT * FROM bot_delivery WHERE status='pending'").fetchall(), at("10:03")), [])
        source, = self.archive.db.execute("""SELECT json_extract(snapshot,'$.source_url') FROM assessments JOIN bot_cards USING(assessment_id)
                                            JOIN bot_delivery d ON d.id=delivery WHERE d.status='pending' ORDER BY d.id DESC""").fetchone()
        self.archive.revoke(PROJECT, "feed:b" if "b.example" in source else "feed:a")
        self.minutes("10:04", 2)
        left = self.archive.db.execute("SELECT status,count(*) FROM bot_delivery GROUP BY status").fetchall()
        self.assertGreaterEqual(dict(map(tuple, left)).get("revoked", 0), 1)

    def test_money_ahead_of_the_clock_is_spread_to_midnight(self):
        self.models.text = [Route(URL, "m", "k", 1, 1, keep=10_000_000)]
        self.desk.plan = 80_000_000
        self.spend(40)
        self.assertEqual(self.desk.spread(at("18:00")), timedelta(0))
        self.spend(80)
        self.assertEqual(self.desk.spread(at("16:00")), timedelta(hours=1))         # 8 ₽ for eight hours
        self.model.decide = lambda items, lines: [dict(n=int(n), do="skip", why="мимо") for n, _ in lines]
        self.feed("feed:a", at("15:30"), *[f"Beam {'я' * n}" for n in range(1, 50)])
        self.minutes("16:00", 121)
        self.assertEqual(self.model.stages().count("choice"), 3)        # a pile of 49 used to take five questions at once
        # A failed question is no question: the next one does not wait an hour for it.
        with self.archive.db as db:
            db.execute("UPDATE desk_slots SET state='failed' WHERE slot=(SELECT max(slot) FROM desk_slots WHERE slot GLOB 'stream:*')")
        self.minutes("18:02", 1)
        self.assertEqual(self.model.stages().count("choice"), 4)
        # An urgent story does not wait for its turn.
        self.model.mark = dict(s=9, e="atlas")
        self.feed("feed:b", at("18:05"), "Atlas")
        self.minutes("18:06", 2)
        self.assertEqual(self.model.stages().count("choice"), 5)


if __name__ == "__main__":
    unittest.main()
