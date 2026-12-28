"""Fixed RSS corpus and blind labels. No accounts, model endpoints or delivery."""
import argparse
from collections import Counter
from datetime import date, timedelta
import json
from pathlib import Path
import re
import subprocess
import tempfile

from . import Archive, channels, history
from .archive import digest
from .audience import Audience
from .editor import Editor
from .events import Events
from .horizon import job, selected as release, rss_packet, verify_build
from .models import Models, Route
from .native import configure, command, environment
from .workers.native import answer

START = "2026-12-28T07:00:00Z"
AT = "2026-12-28T10:00:00Z"
NAMES = "Atlas Beam Cedar Delta Eagle Forest Grid Halo Ion Jupiter".split()
TRIPLES = [
    ("Вышел {}", "{} released", "{} доступен"),
    ("{} доступен в США", "{} available in США", "{} доступен в Канаде"),
    ("{} откроет доступ", "{} will open", "{} не открыл доступ"),
]


def corpus():
    items = []
    for name in NAMES:
        for version, triple in enumerate(TRIPLES, 1):
            for pattern in triple:
                key = len(items)
                title = pattern.format(f"{name} v{version}.0")
                items.append(f'<item><guid isPermaLink="false">{key}</guid><title>{title}</title>'
                             f'<link>https://example.org/case/{key}</link><description>{title}</description>'
                             '<pubDate>Mon, 28 Dec 2026 09:00:00 GMT</pubDate></item>')
    return '<rss version="2.0"><channel>' + "".join(items) + '</channel></rss>'


@job()
def native(body):
    verify_build(release())
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        path = configure(root)
        settings = json.loads(path.read_text())
        settings["ai"]["languages"] = ["ru"]
        settings["digest"] = {"max_items": 10}
        path.write_text(json.dumps(settings))
        (root / "control.xml").write_text(body)
        (root / "control.at").write_text(AT)
        result = subprocess.run(command("horizon", "-d", "output", "--config", path, "--hours", "3"),
                                cwd=root, env=environment(root), capture_output=True, text=True,
                                timeout=120, check=True)
        log = result.stderr + result.stdout
        count = int(re.search(r"(\d+) fetched,", log)[1])
        markdown = next((root / "output").rglob("*.md")).read_text()
        keys = [int(k) for k in re.findall(r"https://example.org/case/(\d+)", markdown)]
        calls = len((root / "requests").read_text().splitlines())
        return dict(collected=count, **score(keys), tokens=calls*7)


def score(keys):
    events = {key//3 for key in keys}
    distinct = {(key//3, key % 3 == 2) for key in keys}
    return dict(cards=len(keys), shown=len(events), repeats=len(keys)-len(distinct), ids=keys)


def check_pairs(changes):
    # Hold the labels outside the corpus. Match by publisher ID after editorial selection.
    evidence = {int(e["external_id"]): (c["event_id"], c["change_id"])
                for c in changes for e in c["evidence"]}
    pairs, errors = Counter(), []
    for a in range(0, 90, 3):
        other = a+3 if a % 9 != 6 else a-6
        for b, expected in ((a+1, "repeat"), (a+2, "development"), (other, "other")):
            pairs[expected] += 1
            if a not in evidence or b not in evidence:
                actual = "missing"
            elif evidence[a] == evidence[b]:
                actual = "repeat"
            elif evidence[a][0] == evidence[b][0]:
                actual = "development"
            else:
                actual = "other"
            if actual != expected:
                errors.append(dict(left=a, right=b, expected=expected, actual=actual))
    return dict(events=len({e[0] for e in evidence.values()}), pairs=dict(pairs), errors=errors)


def references(archive):
    for number, name in [(1, "Ion"), (2, "Grid")]:
        handle = f"synthetic{number}"
        channels.confirm(archive, "pilot", dict(id=number, evidence=f"t.me/{handle}/1", roles=["reference"],
                         public=True, collect=True, store=True, read=True, reason="Контроль", control=False))
        messages = [dict(id=i, type="message", date="2026-12-25T10:00:00Z",
                         text=f"#{name if i <= 10 else 'news'} Задача {number} {i}",
                         views=1000, reactions=50 if i <= 10 else 5, forwards=2) for i in range(1, 31)]
        history.Export(dict(id=number, type="public_channel", messages=messages),
                       handle, "2026-12-26T10:00:00Z").ingest(archive, "pilot")


@job()
def evaluate():
    body = corpus()
    baseline = native(body)
    packet = rss_packet(source="release", run="fixture", url="https://feed.invalid/rss",
                        start=START, end=AT, body=body)
    for row in packet["items"]:
        row["primary"] = True

    def transport(route, payload):
        data = answer(payload["messages"][0]["content"])
        return dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(data)))],
                    usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7))

    with Archive(":memory:") as archive:
        archive.grant("pilot", "release")
        originals = archive.ingest(packet)["accepted"]
        route = Route("https://model.invalid/v1", "demo", "fixture", 1, 1)
        models = Models(archive, text=[route], transport=transport)
        models.allow("pilot", "release", providers=[route.url])
        models.budgets(1000000, {"pilot": 1000000})
        rules = dict(profiles={"tech-news": dict(topic_dedup=False, threshold=7)}, digest=dict(max_items=10))
        result = Editor(archive, models, rules).run("pilot", at=AT)
        selected = [j for j in result["assessments"] if j["status"] == "selected"]
        radar = score([int(j["source_url"].split("/")[-1]) for j in selected])
        radar["tokens"] = sum(stage["tokens"] for stage in result["usage"]["stages"])
        changes = Events(archive).timeline("pilot", at=AT)["changes"]
        references(archive)
        variant = dict(profiles={"tech-news": dict(topic_dedup=False, threshold=7, purpose="telegram")})
        jobs = Editor(archive, models, variant).run("pilot", at=AT)["assessments"]
        labels = {j["assessment_id"]: int(j["source_url"].split("/")[-1]) for j in jobs}
        comparison = Audience(archive, "telegram:1").compare("pilot", "reader", start=START, at=AT,
                                                             profile="tech-news", limit=10)
        orders = {name: [labels[k] for k in ids] for name, ids in comparison["days"][0]["orders"].items()}
    return dict(horizon=baseline, originals=originals, radar=radar, orders=orders, **check_pairs(changes),
                revision=release()["commit"], at=AT, inputs=digest([body, rules]), owner_precision=None)


def shadow(days):
    """Compare only manually aligned, owner-supplied change IDs. Never contact either bot."""
    names = ("radar", "ai_news_bot")
    stats = {name: dict(shown=0, repeats=0, useful=0, judged=0) for name in names}
    observed_days, missed, extras = set(), [], []
    seen = {name: set() for name in names}
    common = 0
    for row in sorted(days, key=lambda x: x["day"]):
        day = date.fromisoformat(row["day"])
        if day in observed_days:
            raise ValueError("Повтор даты")
        observed_days.add(day)
        for key in (*names, "observed", "useful"):
            values = row.get(key, [])
            if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
                raise ValueError("Ожидается список идентификаторов")
        for name in names:
            keys = row[name][:10]
            stats[name]["shown"] += len(keys)
            stats[name]["repeats"] += len(keys)-len(set(keys)-seen[name])
            seen[name].update(keys)
            if "useful" in row:
                stats[name]["judged"] += len(keys)
                stats[name]["useful"] += len(set(keys).intersection(row["useful"]))
        radar, bot = (set(row[name][:10]) for name in names)
        common += len(radar & bot)
        for key in sorted(bot-radar):
            reason = row.get("reasons", {}).get(key, "unknown") if key in row["observed"] else "coverage"
            missed.append(dict(day=row["day"], id=key, reason=reason))
        extras.extend(dict(day=row["day"], id=key) for key in sorted(radar-bot))
    seven = any(all(day+timedelta(days=i) in observed_days for i in range(7)) for day in observed_days)
    return dict(days=len(days), seven_days=seven, common=common, missed=missed, extras=extras, **stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Сравнить контрольную выборку или два журнала")
    parser.add_argument("--shadow", type=Path)
    path = parser.parse_args().shadow
    print(json.dumps(shadow(json.loads(path.read_text())) if path else evaluate(), ensure_ascii=False, indent=2))
