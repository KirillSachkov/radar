"""One day of real news: ai-news-bot's open sources, a local archive and one local page."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape
import json
from pathlib import Path
import subprocess
import time
from urllib.parse import urljoin, urlsplit

from . import open_api, pages
from .archive import Archive, digest, utc
from .horizon import ROOT, call, job, verify_build, selected
from .models import Route
from .open_api import moment
from .output_site import link, page
from .source_transport import Transport
from .sources import collect

PROJECT = "day"
SOURCES = Path("~/Work/Content/ai-news-bot/sources.json")
# https://api-docs.deepseek.com/quick_start/pricing and /token_usage, read on 2026-12-29.
# The bot's editor model. Dollars per million tokens at peak hours without cache, twice the night price.
PRICE = dict(model="deepseek-flash (DeepSeek V4.1 Flash)", input=0.3, output=1.2, date="29.12.2026",
             ascii=0.3, other=0.6, answer=Route.max_tokens)
# Feeds that answer from another site of the same owner.
MOVED = {"developers.openai.com": ["learn.chatgpt.com"], "github.blog": ["blog.github.com"]}
REASONS = {
    "timeout": "не ответил вовремя", "network": "нет соединения", "host_denied": "переадресует на другой сайт",
    "encoding": "прислал сжатый ответ", "size_limit": "ответ больше допустимого",
    "unsafe_url": "небезопасный адрес", "invalid_source": "не подошла настройка источника",
    "request_limit": "слишком много запросов", "unknown": "сбой Radar при разборе",
}
STYLE = """
h2{margin-top:2.5rem}.news{padding:1rem 0;border-top:1px solid #bec9c1}
.news h3{font:600 1.15rem/1.35 Georgia,serif;margin:.2rem 0}.news p{margin:.3rem 0;color:#3b4c46}
.news small{font-weight:500}dt{margin-top:.6rem}dd{margin:0}
@media(min-width:40rem){dl{display:grid;grid-template-columns:auto 1fr;gap:.3rem 1rem}dt{margin:0}}
summary{cursor:pointer;font-weight:600;padding:.4rem 0}
"""


def horizon_config(entry):
    """Horizon settings of one bot source, None when Horizon has no such collector."""
    kind = entry["type"]
    if kind == "rss":
        host = urlsplit(entry["url"]).hostname
        bare = host.removeprefix("www.")
        config = dict(kind="rss", settings=dict(name=entry["name"], url=entry["url"]),
                      allow_hosts=[bare, "www." + bare, *MOVED.get(bare, [])], timeout=60)
    elif kind == "bsky_user":
        config = dict(kind="bluesky", allow_hosts=["public.api.bsky.app"], settings=dict(
            enabled=True, users=[dict(handle=entry["handle"], fetch_limit=entry.get("limit", 30))]))
    else:
        return None
    return dict(max_bytes=16 * 1024 * 1024, allow_collect=True, allow_store=True, allow_network=True, **config)


def refusal(entry):
    if entry.get("enabled") is False:
        return "выключен в ai-news-bot"
    if entry["type"] not in {*open_api.KINDS, *pages.KINDS} and horizon_config(entry) is None:
        return f"тип {entry['type']} не поддержан"


class Glance:
    """What each feed answered last. An unchanged list is not taken apart again: that is most of the work.

    Every half hour a feed is read in full anyway, for entries dated a little ahead of the clock."""
    FULL = 1800

    def __init__(self, clock=time.monotonic):
        self.clock, self.seen = clock, {}

    def read(self, entry, *, run, start, end):
        name, config = entry["name"], horizon_config(entry)
        fields = dict(source="bot:" + name, run=run, start=start, end=end)
        last = self.seen.get(name)
        # The window moves on only when the last answer is in the archive.
        if last and (self.clock() - last["at"] >= self.FULL or moment(start) <= moment(last["start"])):
            last = None
        url, opened = entry["url"], {}
        transport = Transport(config, None, fields["source"], start, None, "live")
        # The feeds know Horizon by this name.
        headers = {"user-agent": f"Horizon/{selected()['tag'].removeprefix('v')} (+https://github.com/Thysrael/Horizon)", "accept": "*/*"}
        if last:
            headers.update({k: v for k, v in (("if-none-match", last["etag"]), ("if-modified-since", last["modified"])) if v})
        for _ in range(5):
            parts = urlsplit(url)
            reply = transport(dict(url=url, path=(parts.path or "/") + ("?" + parts.query if parts.query else ""),
                                   method="GET", body="", headers=dict(headers)))
            if reply.get("status_code") == 304 and last:
                return self.same(fields)
            if "error" in reply:
                break
            opened[url] = reply
            if reply["status_code"] not in (301, 302, 303, 307, 308) or not reply["headers"].get("location"):
                break
            url = urljoin(url, reply["headers"]["location"])
        if reply.get("status_code") != 200:
            self.seen.pop(name, None)
            code = transport.diagnostic.get("http_status")
            return dict(self.same(fields), status="blocked" if code in {401, 403, 429} else "failure", **transport.diagnostic)
        body = digest(reply["body"])
        if last and last["body"] == body:
            return self.same(fields)
        self.seen.pop(name, None)
        packet = collect(config=config, opened=opened, **fields)
        if packet.get("status", "success") in ("success", "empty"):
            self.seen[name] = dict(at=self.clock(), start=start, body=body, etag=reply["headers"].get("etag"),
                                   modified=reply["headers"].get("last-modified"))
        return packet

    @staticmethod
    def same(fields):
        return dict(schema=1, mode="live", **fields, observed_at=fields["end"], next_cursor=fields["end"],
                    adapter_revision="radar:glance:1", access="network", items=[], status="empty")


def read(entry, *, run, start, end, fixtures=None, glance=None):
    fields = dict(source="bot:" + entry["name"], run=run, start=start, end=end, fixtures=fixtures)
    try:
        if entry["type"] in open_api.KINDS:
            return open_api.collect(entry, **fields)
        if entry["type"] in pages.KINDS:
            return pages.collect(entry, **fields)
        if glance and entry["type"] == "rss" and fixtures is None:
            return glance.read(entry, run=run, start=start, end=end)
        return collect(config=horizon_config(entry), **fields)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # One broken answer must not cost the day of the others.
        return dict(schema=1, source=fields["source"], run=run, mode="live", start=start, end=end,
                    observed_at=end, next_cursor=end, adapter_revision="radar:day:1", items=[], status="failure", limitation="unknown")


def cut(entry, packet):
    """The list ended before the day did. An ordinary feed does not tell, rankings are not a day."""
    count = len(packet["items"])
    if entry["type"] in {"hn_new", "hn_show", "hn_topic", "bsky_user"}:
        return count and count >= entry.get("limit", 25)
    return entry["type"] == "rss" and urlsplit(entry["url"]).hostname == "news.google.com" and count >= 100


def reason(report):
    code = report.get("limitation")
    if code and code.startswith("http_"):
        return "сайт ответил ошибкой HTTP " + code[5:]
    if code:
        return REASONS.get(code, code)
    if rejected := report["rejected"]:
        return f"не разобрано записей: {rejected}"
    return "ответ не читается"


def published(archive, start, end):
    """The latest version of every publication of the window, whichever run brought it."""
    latest = {}
    for row in archive.observations(PROJECT, at=end):
        latest[row["publication_id"]] = row
    return [row for row in latest.values()
            if row["published_at"] and moment(start) <= moment(row["published_at"]) <= moment(end)]


def cost(measured):
    tokens = measured["ascii"] * PRICE["ascii"] + measured["other"] * PRICE["other"]
    answers = measured["requests"] * PRICE["answer"]
    return dict(requests=measured["requests"], tokens_in=round(tokens), tokens_out=answers,
                dollars=(tokens * PRICE["input"] + answers * PRICE["output"]) / 1e6)


@job()
def run(entries, archive, *, at, fixtures=None):
    """Collect the 24 hours before `at`. The answer is read back from the archive."""
    end = utc(at)
    start = utc((moment(end) - timedelta(days=1)).isoformat())
    names = [entry["name"] for entry in entries]
    if len(set(names)) != len(names):
        raise ValueError("Имена источников повторяются")
    skipped = [(entry["name"], why) for entry in entries if (why := refusal(entry))]
    active = [entry for entry in entries if not refusal(entry)]

    def fetch(entry):
        answers = None if fixtures is None else fixtures[entry["name"]]
        return entry, read(entry, run="day:" + end, start=start, end=end, fixtures=answers)

    failed, empty, partial, answered = [], [], [], 0
    with ThreadPoolExecutor(8) as pool:
        for entry, packet in pool.map(fetch, active):
            name = entry["name"]
            archive.grant(PROJECT, packet["source"])
            report = archive.ingest(packet)
            if cut(entry, packet):
                partial.append((name, f"видны только последние {len(packet['items'])}"))
            if report["status"] in {"success", "empty"}:
                answered += 1
                if report["status"] == "empty":
                    empty.append(name)
            else:
                failed.append((name, reason(report)))
    rows = published(archive, start, end)
    measured = call("selection", observations=rows)
    by_id = {row["observation_id"]: row for row in rows}
    news = []
    for group in measured.pop("groups"):
        members = sorted((by_id[oid] for oid in group["observation_ids"]), key=lambda r: moment(r["published_at"]))
        main = group.get("item") or dict(title=members[0]["title"], url=members[0]["source_url"],
                                         content=members[0]["text"])
        news.append(dict(title=main["title"] or "Без названия", url=main["url"], text=main["content"] or "",
                         published_at=members[0]["published_at"],
                         sources=sorted({m["source"].removeprefix("bot:") for m in members}),
                         discussion=next((m["discussion_url"] for m in members if m.get("discussion_url")), None)))
    news.sort(key=lambda n: moment(n["published_at"]), reverse=True)
    return dict(start=start, end=end, received=len(rows), fresh=sum(r["first_seen_at"] == end for r in rows),
                news=news, answered=answered, failed=failed, empty=empty, partial=partial, skipped=skipped, cost=cost(measured))


def thousands(number):
    return f"{number:,}".replace(",", " ")


def summary(day):
    price = day["cost"]
    return [
        ("Пришло за сутки", f"{day['received']}, из них впервые в этом запуске {day['fresh']}"),
        ("После склейки повторов", str(len(day["news"]))),
        ("Источники", f"ответили {day['answered']}, не прочитаны {len(day['failed'])}, "
                      f"не подключены {len(day['skipped'])}. "
                      f"У {len(day['partial'])} список короче суток: на деле новостей больше"),
        ("Отбор моделью за день", f"примерно ${price['dollars']:.2f}: {PRICE['model']}, "
                                  f"запросов {price['requests']}"),
        ("Как посчитано", f"один запрос на новость без режима рассуждений, около {thousands(price['tokens_in'])} токенов на вход и не больше "
                          f"{thousands(price['tokens_out'])} на выход. Цена за миллион: вход ${PRICE['input']}, "
                          f"выход ${PRICE['output']} в часы пик, на {PRICE['date']}. "
                          "Модель не вызывалась, тексты карточек сюда не входят"),
    ]


def local(stamp, form):
    return moment(stamp).astimezone().strftime(form)


def render(day):
    parts = ["<h1>Новости за сутки</h1>",
             f"<p>{local(day['start'], '%d.%m.%Y %H:%M')} – {local(day['end'], '%d.%m.%Y %H:%M')}, "
             f"UTC{local(day['end'], '%z')}</p><dl>"]
    parts += [f"<dt><strong>{escape(k)}</strong></dt><dd>{escape(v)}</dd>" for k, v in summary(day)]
    parts.append("</dl>")
    for title, rows in [("Не прочитаны", day["failed"]), ("Список короче суток", day["partial"]),
                        ("Не подключены", day["skipped"]),
                        ("Ответили, но за сутки ничего нового", [(name, "") for name in day["empty"]])]:
        if rows:
            lines = "".join(f"<li><strong>{escape(name)}</strong>{' – ' + escape(why) if why else ''}</li>"
                            for name, why in rows)
            parts.append(f"<details{' open' if title in ('Не прочитаны', 'Список короче суток') else ''}><summary>{title}: {len(rows)}"
                         f"</summary><ul>{lines}</ul></details>")
    parts.append("<h2>Новости</h2>")
    for item in day["news"]:
        text = " ".join(item["text"].split())
        text = text[:280].rstrip() + "…" if len(text) > 280 else text
        talk = ""
        if item["discussion"] and item["discussion"] != item["url"]:
            talk = " · " + link(item["discussion"], "Обсуждение")
        parts.append(f'<div class="news"><small>{escape(", ".join(item["sources"]))} · '
                     f'<time datetime="{escape(item["published_at"])}">{local(item["published_at"], "%d.%m %H:%M")}'
                     f'</time></small><h3>{link(item["url"], item["title"])}</h3>'
                     f'{f"<p>{escape(text)}</p>" if text else ""}{f"<small>{talk[3:]}</small>" if talk else ""}</div>')
    return page("ru", f"Новости за сутки {local(day['end'], '%d.%m.%Y')}", "", "".join(parts), style=STYLE)


def main():
    parser = argparse.ArgumentParser(description="Собрать новости за последние сутки в один локальный выпуск")
    parser.add_argument("--sources", type=Path, default=SOURCES, help="sources.json ai-news-bot, только чтение")
    parser.add_argument("--dir", type=Path, default=ROOT / ".local/day", help="Папка архива и выпусков")
    args = parser.parse_args()
    try:
        entries = json.loads(args.sources.expanduser().read_text(encoding="utf-8"))["sources"]
        if not all(entry["name"] and entry["type"] for entry in entries):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        parser.error(f"Не удалось прочитать список источников {args.sources}")
    verify_build(selected())
    args.dir.mkdir(parents=True, exist_ok=True)
    with Archive(args.dir / "archive.sqlite") as archive:
        day = run(entries, archive, at=datetime.now(timezone.utc).isoformat())
    path = (args.dir / f"{local(day['end'], '%Y-%m-%d')}.html").resolve()
    path.write_text(render(day), encoding="utf-8")
    for name, value in summary(day):
        print(f"{name}: {value}")
    for name, why in day["failed"] + day["partial"] + day["skipped"]:
        print(f"  {name}: {why}")
    print(f"Выпуск: {path}")


if __name__ == "__main__":
    main()
