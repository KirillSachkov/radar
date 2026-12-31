"""A day of news from recorded answers: archive, one page, named gaps and the estimate."""
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from radar import day
from radar.archive import Archive

AT = "2026-12-29T12:00:00Z"
FEED = """<rss version="2.0"><channel><title>Лента</title>
<item><guid>a</guid><title>Вышел Atlas 2</title><link>https://example.org/atlas?utm_source=x</link>
<description>Что нового</description><pubDate>Tue, 29 Dec 2026 09:00:00 GMT</pubDate></item>
<item><guid>b</guid><title>&lt;script&gt;alert(1)&lt;/script&gt;</title><link>https://example.org/b</link>
<pubDate>Tue, 29 Dec 2026 08:00:00 GMT</pubDate></item>
<item><guid>old</guid><title>Позавчера</title><link>https://example.org/old</link>
<pubDate>Sun, 27 Dec 2026 09:00:00 GMT</pubDate></item></channel></rss>"""
HITS = {"hits": [
    dict(objectID="7", title="Atlas 2 is out", url="https://example.org/atlas", points=90,
         num_comments=12, created_at="2026-12-29T10:00:00Z"),
    dict(objectID="8", title="Two days old", url="https://example.org/8", created_at="2026-12-27T10:00:00Z"),
    dict(objectID="9", created_at="2026-12-29T10:00:00Z")]}
ENTRIES = [
    dict(name="feed", type="rss", url="https://feed.example.org/rss"),
    dict(name="hn", type="hn_front_page", limit=3),
    dict(name="closed", type="rss", url="https://closed.example.org/rss"),
    dict(name="page", type="listing", url="https://example.org/news"),
    dict(name="off", type="rss", url="https://off.example.org/rss", enabled=False),
    dict(name="odd", type="carrier_pigeon"),
]
FIXTURES = {
    "feed": [{"text": FEED}],
    "hn": [{"json": {"hits": HITS["hits"][:2]}, "match": ["hn.algolia.com/api/v1/search?", "tags=front_page"]}],
    "closed": [{"status_code": 403}],
    "page": [{"text": "<html>Новости переехали</html>"}],
}


def collect(archive, at=AT, entries=ENTRIES, **answers):
    return day.run(entries, archive, at=at, fixtures={**FIXTURES, **answers})


class Day(unittest.TestCase):
    def test_a_day_becomes_one_page_with_merged_repeats_and_named_gaps(self):
        with Archive(":memory:") as archive:
            result = collect(archive)
        self.assertEqual((result["received"], result["fresh"], len(result["news"])), (3, 3, 2))
        self.assertEqual(result["news"][0]["sources"], ["feed", "hn"])
        self.assertEqual(result["failed"], [("closed", "сайт ответил ошибкой HTTP 403"), ("page", "ответ не читается")])
        self.assertEqual(result["skipped"], [
            ("off", "выключен в ai-news-bot"), ("odd", "тип carrier_pigeon не поддержан")])
        page = day.render(result)
        for text in ('href="https://example.org/atlas', "feed, hn", 'datetime="2026-12-29T09:00:00Z"',
                     "news.ycombinator.com/item?id=7", "HTTP 403", "DeepSeek V4.1 Flash", "запросов 2"):
            self.assertIn(text, page)
        self.assertNotIn("Позавчера", page)
        self.assertNotIn("<script", page)

    def test_repeat_adds_nothing_and_a_failed_repeat_keeps_the_news(self):
        with Archive(":memory:") as archive:
            first = collect(archive)
            again = collect(archive, at="2026-12-29T12:01:00Z")
            broken = collect(archive, at="2026-12-29T12:02:00Z", feed=[{"text": "<html>Стоп</html>"}])
        self.assertEqual((again["received"], again["fresh"]), (3, 0))
        self.assertEqual(again["news"], first["news"])
        self.assertEqual(broken["news"], first["news"])
        self.assertIn(("feed", "ответ не читается"), broken["failed"])

    def test_estimate_multiplies_measured_prompts_by_the_published_price(self):
        # 1,000,000 Latin and 500,000 Cyrillic characters: 300,000 tokens each. 100 answers of 256.
        price = day.cost(dict(requests=100, ascii=1_000_000, other=500_000))
        self.assertEqual((price["tokens_in"], price["tokens_out"]), (600_000, 25_600))
        self.assertAlmostEqual(price["dollars"], 0.21072)
        with Archive(":memory:") as archive:
            small = collect(archive)["cost"]
            empty = collect(archive, at="2027-01-29T12:00:00Z")
        self.assertEqual(small["requests"], 2)
        # Both prompts carry the instructions of the profile, not only the few words of the news.
        self.assertGreater(small["tokens_in"], 600)
        self.assertEqual((empty["news"], empty["cost"]["requests"], empty["cost"]["dollars"]), ([], 0, 0))

    def test_github_finds_small_tools_without_losing_or_repeating_the_general_list(self):
        sources = json.loads((Path(__file__).parents[1] / "config/sources.json").read_text())["sources"]
        entry = next(e for e in sources if e["name"] == "github_rising")

        def repo(name, **fields):
            return dict(dict(full_name="Demo/" + name, html_url="https://github.com/Demo/" + name,
                             created_at="2026-12-29T09:00:00Z"), **fields)

        general = dict(json={"items": [repo("News"), repo("Both")]}, match=["stars%3A%3E%3D50", "per_page=50"])
        tools = dict(json={"items": [repo("Both"), repo("Sprites"), repo("Board"), repo("Copy", fork=True),
                                     repo("Old", created_at="2026-12-20T01:00:00Z")]},
                     match=["created%3A%3E2026-12-27", "stars%3A%3E%3D2", "godot", "OR", "coding%20agent"])
        packet = day.read(entry, run="r", start="2026-12-28T10:00:00Z", end=AT, fixtures=[general, tools])
        self.assertCountEqual([row["external_id"] for row in packet["items"]],
                              ["demo/news", "demo/both", "demo/sprites", "demo/board"])

        changed = dict(json={"items": [repo("Both", description="Added GLB export")]})
        packet = day.read(entry, run="v", start="2026-12-28T10:00:00Z", end=AT, fixtures=[general, changed])
        with Archive(":memory:") as archive:
            archive.grant("news", packet["source"])
            archive.ingest(packet)
            versions = [r for r in archive.observations("news") if r["external_id"] == "demo/both"]
            self.assertEqual([r["text"] for r in versions], ["", "Added GLB export"])
            self.assertEqual(len({r["publication_id"] for r in versions}), 1)

        busy = dict(status_code=429, headers={"Retry-After": "120"})
        partial = day.read(entry, run="p", start="2026-12-28T10:00:00Z", end=AT, fixtures=[general, busy])
        self.assertEqual([row["external_id"] for row in partial["items"]], ["demo/news", "demo/both"])
        self.assertEqual((partial["status"], partial["retry_after"]), ("partial_failure", "120"))

    def test_open_lists_keep_the_day_and_report_broken_rows(self):
        entries = [
            dict(name="topic", type="hn_topic", query="breach", limit=1),
            dict(name="papers", type="hf_daily_papers"), dict(name="rising", type="github_rising", days=7),
            dict(name="org", type="github_org", url="https://api.github.com/orgs/demo/repos?per_page=5"),
            dict(name="spaces", type="hf_spaces", url="https://huggingface.co/api/spaces?limit=5"),
            dict(name="models", type="hf_trending_models")]
        stamp = "2026-12-29T01:00:00.000Z"
        repo = dict(full_name="Demo/App", description="Tool", html_url="https://github.com/Demo/App", created_at=stamp)
        with Archive(":memory:") as archive:
            result = collect(
                archive, entries=entries,
                topic=[{"json": HITS, "match": ["query=breach", "search_by_date"]}],
                papers=[{"json": [dict(paper=dict(id="2612.1", title="Paper", publishedAt="2026-12-20T00:00:00Z",
                                                  submittedOnDailyAt=stamp))]}],
                rising=[{"json": {"items": [repo]}, "match": ["2026-12-22"]}],
                org=[{"json": [repo, dict(repo, full_name="Demo/Fork", fork=True)]}],
                spaces=[{"json": [dict(id="demo/space", createdAt=stamp)]}],
                models=[{"json": {"error": "busy"}}])
        self.assertEqual({n["title"]: n["sources"] for n in result["news"]}, {
            "Atlas 2 is out": ["topic"], "Paper": ["papers"], "Demo/App: Tool": ["org", "rising"],
            "Hugging Face Space demo/space": ["spaces"]})
        self.assertEqual(result["partial"], [("topic", "видны только последние 1")])
        self.assertEqual(result["failed"], [("topic", "не разобрано записей: 1"), ("models", "ответ не читается")])
        self.assertTrue(all(re.match("https://", n["url"]) for n in result["news"]))


class GlanceTests(unittest.TestCase):
    def test_an_unchanged_feed_is_not_parsed_and_nothing_new_is_missed(self):
        now, answers, asked = [0], [], []

        def answer(request, host, address, timeout, limit):
            asked.append(request["headers"])
            return answers.pop(0)

        glance, entry = day.Glance(clock=lambda: now[0]), ENTRIES[0]
        begun = [0]

        def read(saved=True):
            begun[0] += saved           # the window moves on when the previous answer is in the archive
            return day.read(entry, run="r", start=f"2026-12-28T12:00:{begun[0]:02}Z", end=AT, glance=glance)

        ok = (200, {"etag": '"v1"'}, FEED.encode())
        moved = (301, {"location": "https://www.feed.example.org/rss"}, b"")
        with patch("radar.source_transport.https", answer), patch(
                "radar.source_transport.addresses_for", lambda host, deadline: ["93.184.216.34"]), patch.object(
                day, "collect", wraps=day.collect) as parsed:
            answers[:] = [moved, ok, (304, {}, b""), ok, (503, {}, b""), ok, ok, (429, {"retry-after": "77"}, b"")]
            self.assertEqual([item["external_id"] for item in read()["items"]], ["a", "b"])
            self.assertEqual(len(asked), 2)                             # the parser gets the answer that is here already
            self.assertEqual((read()["items"], read()["items"], parsed.call_count), ([], [], 1))
            self.assertEqual(asked[2]["if-none-match"], '"v1"')
            broken = read()
            self.assertEqual((broken["status"], broken["limitation"]), ("failure", "http_503"))
            self.assertEqual((len(read()["items"]), parsed.call_count), (2, 2))     # after a failure in full again
            now[0] = 1801
            self.assertEqual((len(read()["items"]), parsed.call_count), (2, 3))     # and every half hour
            self.assertNotIn("if-none-match", asked[-1])
            answers.insert(0, ok)
            self.assertEqual((len(read(saved=False)["items"]), parsed.call_count), (2, 4))
            limited = read()
            self.assertEqual((limited["status"], limited["retry_after"]), ("blocked", "77"))


if __name__ == "__main__":
    unittest.main()
