"""The memory and the ratings of ai-news-bot in the stream."""
import json
from pathlib import Path
import sqlite3

from radar.memory import carry
from tests.test_desk import PROJECT, USER, Stand, at


class MemoryTests(Stand):
    def previous(self, *rows):
        """A database of the previous bot: number, title, when it was sent, rating."""
        path = Path(self.path).with_name("news.db")
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS items (nid INTEGER PRIMARY KEY, source TEXT, source_group TEXT, title TEXT, url TEXT, published TEXT, discovered TEXT);
            CREATE TABLE IF NOT EXISTS verdicts (nid INTEGER PRIMARY KEY, verdict TEXT);
            CREATE TABLE IF NOT EXISTS sends (ts TEXT, nid INTEGER, kind TEXT);
            CREATE TABLE IF NOT EXISTS feedback_log (ts TEXT, nid INTEGER, verdict TEXT);
            CREATE TABLE IF NOT EXISTS bookmarks (snapshot TEXT, saved_at TEXT, hidden INTEGER)""")
        for nid, title, sent, rating in rows:
            db.execute("INSERT INTO items VALUES (?,?,?,?,?,NULL,?)", (nid, "lab", "ru", title, f"https://lab.example/{nid}", sent))
            db.execute("INSERT INTO verdicts VALUES (?,?)", (nid, json.dumps(dict(title_ru=title, summary_ru="Стало дешевле.", score=8))))
            db.execute("INSERT INTO sends VALUES (?,?,?)", (sent, nid, "idea" if nid == 100 else "news"))
            if rating:
                db.execute("INSERT INTO feedback_log VALUES (?,?,?)", (sent, nid, rating))
        db.commit()
        db.close()
        return path

    def carry(self, path, when):
        with self.archive.db:
            self.archive.db.execute("INSERT OR IGNORE INTO bot_recipients VALUES (?,?)", (PROJECT, USER))
        return carry(self.archive, PROJECT, path, when)

    def test_a_story_of_the_previous_bot_is_known_and_a_new_fact_still_comes(self):
        path = self.previous((1, "Вышел Atlas 2", at("20:00", 20), None), (2, "Вышел Atlas 1", at("20:00", 1).replace("12-01", "10-01"), None))
        self.assertEqual(self.carry(path, at("07:00")), dict(stories=1, added=1, marks=0, marks_added=0))
        self.assertEqual(self.carry(path, at("07:01"))["added"], 0)
        self.tick(at("07:02"))
        self.feed("feed:a", at("08:00"), "Atlas 2 is out")
        self.tick(at("08:02"))
        self.assertEqual(self.wire.calls, [])
        self.assertIn("p1. 2026-12-20 Вышел Atlas 2 — Стало дешевле.", self.model.prompts[-1][2])
        found = self.command("/archive atlas", at("08:03"))
        self.assertIn("Уже приходило: «Вышел Atlas 2»", found["text"])
        self.assertIn("прислал прежний бот", found["text"])
        for row in found["reply_markup"]["inline_keyboard"][0]:
            self.command(row["callback_data"], at("08:04"), callback=row["text"])
        self.assertTrue(any("Прислал прежний бот 20 декабря" in call["text"] for call in self.wire.sent()))
        # The same publication from the same feed: the address tells, when the editor took it for a new story.
        self.model.story = dict(score=9)
        self.archive.db.execute("UPDATE assessments SET at='2026-12-28T20:00:00' WHERE status='carried'")
        self.archive.db.execute("""UPDATE assessments SET snapshot=json_set(snapshot,'$.at','2026-12-28T20:00:00Z','$.source','feed:lab',
                                   '$.card.url','https://lab.example/13','$.change.evidence[0].source_url','https://lab.example/13') WHERE status='carried'""")
        self.feed("feed:lab", at("08:30"), "Вышел Atlas 2")
        self.tick(at("08:32"))
        self.assertEqual(self.wire.cards(), [])
        self.model.story = dict(sent="p1", fresh="Atlas закрыли", score=9, title="Atlas закрыли")
        self.feed("feed:b", at("09:00"), "Atlas shut down")
        self.tick(at("09:02"))
        card, = self.wire.cards()
        self.assertIn("Раньше приходило: «Вышел Atlas 2»", card["text"])

    def test_every_rating_counts_where_it_is_about_something_similar(self):
        rows = [(n, f"Компилятор {'я' * n}", at("10:00", n % 28 + 1), "bad") for n in range(1, 62)]
        path = self.previous((100, "Рецепт шарлотки", at("09:00", 1), "vague"), *rows)
        self.assertEqual(self.carry(path, at("07:00"))["marks_added"], 62)
        self.assertEqual(self.carry(path, at("07:01"))["marks_added"], 0)
        self.assertEqual(len(self.bot.feedback.list(PROJECT, str(USER), at=at("07:02"))), 62)
        self.feed("feed:a", at("08:00"), "Beam для голоса")
        self.tick(at("08:02"))
        self.assertNotIn("шарлотки", self.model.prompts[0][1])
        self.model.mark = dict(mark="m1")
        self.feed("feed:a", at("09:00"), "Рецепт пирога")
        self.tick(at("09:02"))
        system = self.model.prompts[-1][1]
        self.assertIn("m1. мимо, идея поста: Рецепт шарлотки", system)
        self.assertNotIn("m12.", system)            # not every mark in every question
        self.assertIn("Повлияла отметка «мимо, идея поста»: Рецепт шарлотки", self.command("/marks", at("09:03"))["text"])
