"""Pages without a feed. The markup repeats the real pages of 29.12.2026, shortened."""
import time
import unittest
from datetime import datetime, timedelta, timezone

from radar import pages
from tests.test_desk import PROJECT, URL, Stand, at

ANTHROPIC = """<article><time>Dec 21, 2026</time><p><a href="/news/announcements">Announcements</a></p>
<a href="/claude-opus-5-6"><h2>Introducing Claude Opus 5.6</h2></a><p>Text</p></article>
<div><article><header><p><a href="/science">Science</a></p><time>Dec 28, 2026</time></header>
<a tabindex="-1" href="/conjectures"><img></a><h3><a href="/conjectures">Introducing Claude Conjectures</a></h3></article></div>"""
OPENAI = """<a href="/index/animating-worlds/"><div><div>Animating worlds</div><p><span>Product</span><span>
<time dateTime="2026-12-28T19:00:00.000Z">Dec 28, 2026</time></span></p></div></a>"""
UBER = """<div data-testid="card"><a href="/us/en/blog/hidden/"><picture></picture></a><p>Dec 28, 2026</p>
<a href="/us/en/blog/hidden/">Hidden in the Weights: Backdoors</a></div><div><p>Dec 20, 2026</p><a href="/us/en/blog/two/">Another older story here</a></div>"""
DEEPSEEK = """<h2 id="date-2026-12-28">Date: 2026-12-28<a href="#">\u200b</a></h2><h3 id="search">Search API supports images<a>\u200b</a></h3>
<p>Search images with text.</p><h2>Date: 2026-01-02</h2><h3 id="old">Old change</h3>"""
PRICES = "<h3>Pro</h3><span>{}</span><span>/month</span><h3>Max</h3><span>$100</span><span>per month</span>"


def post(number, text, *, when="2026-12-29T05:00:00+00:00", kind=""):
    return (f'<div class="tgme_widget_message js-widget_message {kind}" data-post="atlas_news/{number}">'
            f'<a class="reply"><div class="js-message_reply_text">Чужой ответ</div></a>'
            f'<div class="tgme_widget_message_text js-message_text">{text}</div><time datetime="{when}"></time></div>')


def read(entry, body, end="2026-12-29T09:00:00Z"):
    start = (datetime.fromisoformat(end.replace("Z", "+00:00")) - timedelta(hours=36)).isoformat()
    return pages.collect(dict(name="x", **entry), source="feed:x", run="1", start=start, end=end, fixtures=[{"text": body}])


class PageTests(unittest.TestCase):
    def test_newsrooms_give_the_title_the_address_and_the_day(self):
        for url, body, title, address in (
                ("https://www.anthropic.com/news", ANTHROPIC, "Introducing Claude Conjectures", "https://www.anthropic.com/conjectures"),
                ("https://openai.com/news/", OPENAI, "Animating worlds", "https://openai.com/index/animating-worlds/"),
                ("https://www.uber.com/us/en/blog/engineering/", UBER, "Hidden in the Weights: Backdoors",
                 "https://www.uber.com/us/en/blog/hidden/"),
                ("https://api-docs.deepseek.com/updates", DEEPSEEK, "Search API supports images",
                 "https://api-docs.deepseek.com/updates#search")):
            with self.subTest(url):
                items = read(dict(type="listing", url=url), body)["items"]
                self.assertEqual([(i["title"], i["source_url"]) for i in items], [(title, address)])

    def test_news_about_advertising_is_not_an_advertisement(self):
        body = post(1, "Реклама в ChatGPT: OpenAI начала показывать объявления") + post(2, "Реклама. ООО «Ромашка», erid: 2Vf")
        channel = dict(type="telegram_web", channel="atlas_news")
        self.assertEqual([i["external_id"] for i in read(channel, body)["items"]], ["1"])
        self.assertEqual(read(channel, post(2, "#реклама"))["items"], [])
        self.assertNotIn("status", read(channel, post(2, "#реклама")))
        self.assertEqual(read(channel, post(1, "Новость").replace("js-message_text", "renamed"))["status"], "failure")

    def test_a_hostile_page_does_not_hold_the_collector(self):
        started = time.monotonic()
        read(dict(type="listing", url="https://openai.com/news/"), "<div>" * 400 + "<p><time>Dec 28, 2026</time></p>" * 20_000)
        read(dict(type="telegram_web", channel="x"), '<div data-post="x/1"><i>y</i>' * 20_000)
        self.assertLess(time.monotonic() - started, 10)

    def test_a_moved_page_is_followed_only_to_a_known_site(self):
        entry = dict(name="x", type="telegram_web", channel="atlas_news")
        fields = dict(source="feed:x", run="1", start="2026-12-28T00:00:00Z", end="2026-12-29T09:00:00Z")
        moved = lambda url: dict(status_code=302, headers=dict(location=url))
        found = pages.collect(entry, **fields, fixtures=[moved("/s/atlas"), dict(text=post(1, "Вышел Atlas 2, подробности внутри"))])
        self.assertEqual(len(found["items"]), 1)
        self.assertEqual(pages.collect(entry, **fields, fixtures=[moved("https://other.example/")])["limitation"], "host_denied")

    def test_a_page_that_lost_its_news_is_broken_not_quiet(self):
        for entry in (dict(type="listing", url="https://openai.com/news/"), dict(type="telegram_web", channel="gone"),
                      dict(type="pricing", url="https://claude.com/pricing", product="Claude", plans=["Pro"])):
            self.assertEqual(read(entry, "<html><p>Скоро вернёмся</p></html>")["status"], "failure")

    def test_posts_keep_addresses_and_leave_advertising_out(self):
        body = (post(1, 'Привет!<br/>Вышел <b>Atlas 2</b><br/>Подробнее: <a href="https://atlas.example/2?a=1&amp;amp;b=2">тут</a> '
                        '<a href="https://t.me/atlas_news">канал</a>')
                + post(2, '#реклама<br/>Курс по нейросетям со скидкой') + post(3, 'Канал закрепил запись', kind="service_message")
                + post(4, 'Старая запись о чём-то важном', when="2026-12-20T05:00:00+00:00"))
        item, old = read(dict(type="telegram_web", channel="atlas_news"), body)["items"]
        self.assertEqual(old["external_id"], "4")
        self.assertEqual((item["title"], item["source_url"]), ("Привет! Вышел Atlas 2", "https://t.me/atlas_news/1"))
        self.assertEqual(item["links"], ["https://atlas.example/2?a=1&b=2"])


class PagesInTheDigest(Stand):
    def read(self, source, when, entry, body):
        self.archive.grant(PROJECT, source)
        self.models.allow(PROJECT, source, providers=[URL])
        end = datetime.fromisoformat(when).astimezone(timezone.utc).isoformat()
        self.archive.ingest({**read(entry, body, end), "source": source, "run": when, "observed_at": end, "compact": True})

    def test_a_date_without_a_time_counts_from_the_first_look(self):
        entry = dict(type="listing", url="https://openai.com/news/")
        body = '<a href="/index/atlas-2/"><div>Вышел Atlas 2</div><p><time datetime="{}T00:00:00Z"></time></p></a>'
        self.read("feed:page", at("05:30"), entry, body.format("2026-12-28") + body.format("2026-12-26").replace("atlas-2", "old"))
        self.tick(at("10:00"))
        card, = self.wire.sent()
        self.assertIn("28 декабря", card["text"])
        self.assertNotIn("03:00", card["text"])
        self.assertEqual(self.archive.db.execute("SELECT count(*) FROM publications").fetchone()[0], 1)

    def test_only_a_changed_price_is_news(self):
        entry = dict(type="pricing", url="https://claude.com/pricing", product="Atlas", plans=["Pro", "Max"])
        self.read("feed:prices", at("08:00"), entry, PRICES.format("$20"))
        self.tick(at("09:00"))
        self.assertEqual(self.model.stages(), [])
        self.read("feed:prices", at("09:20"), entry, PRICES.format("$25"))
        self.tick(at("10:00"))
        self.assertIn("Atlas меняет цены в месяц: Pro $20 → $25", self.model.prompts[0][2])
        self.assertEqual(len(self.wire.sent()), 1)
        # A return to the old price is a change too, and the next one counts from it.
        self.read("feed:prices", at("08:00", 30), entry, PRICES.format("$20"))
        self.read("feed:prices", at("09:00", 31), entry, PRICES.format("$30"))
        self.tick(at("09:30", 30))
        self.tick(at("09:30", 31))
        prompts = [prompt for stage, _, prompt in self.model.prompts if stage == "triage"]
        self.assertIn("Pro $25 → $20", prompts[1])
        self.assertIn("Pro $20 → $30", prompts[2])

    def test_a_retelling_leads_to_the_original(self):
        self.pages["https://atlas.example/2"] = dict(url="https://atlas.example/2", text="Atlas 2 вышел сегодня", links=[])
        self.read("feed:channel", at("09:00"), dict(type="telegram_web", channel="atlas_news"),
                  post(1, 'Вышел Atlas 2, вот что внутри <a href="https://atlas.example/2">ссылка</a>'))
        self.tick(at("10:00"))
        stage, _, prompt = self.model.prompts[-1]
        self.assertEqual(stage, "card")
        self.assertLess(prompt.index("https://atlas.example/2"), prompt.index("https://t.me/atlas_news/1"))
        self.assertIn("https://atlas.example/2", self.wire.sent()[0]["text"])

    def test_an_official_page_comes_before_the_addresses_of_a_post(self):
        job = lambda key, **item: dict(source="feed:" + key, source_url=f"https://{key}.example/1", version_id=1,
                                       item=dict(dict(title=key, text=key), **item))
        jobs = dict(channel=job("channel", post=True, links=["https://promo.example/", "https://two.example/"]), vendor=job("vendor"))
        members = self.desk.members(dict(main="channel", also=["vendor"]), jobs)
        self.assertEqual([m["source"] for m in members], ["feed:vendor", "feed:channel"])


if __name__ == "__main__":
    unittest.main()
