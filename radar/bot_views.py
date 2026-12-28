"""Read-only views for Telegram. Resolve references again on every click."""
from datetime import date
import re
from shlex import split
from zoneinfo import ZoneInfo

from .events import moment


def visible(bot, at):
    hidden = bot.hidden()
    return [j for j in reversed(bot.store.list(bot.project, at=at)) if j["assessment_id"] not in hidden]


def lookup(bot, prefix, at):
    if len(prefix) not in (32, 64):
        raise ValueError
    jobs = [j for j in visible(bot, at) if j["assessment_id"].startswith(prefix)]
    if len(jobs) != 1:
        raise PermissionError
    return jobs[0]


def selection(bot, section, args, at):
    filters = dict(part.split("=", 1) for part in split(args))
    if filters.keys() - {"from", "to", "topic", "source", "profile"}:
        raise ValueError
    zone = ZoneInfo(bot.status(at=at)["timezone"])
    default = moment(at).astimezone(zone).date() if section == "current" else date.min
    start = date.fromisoformat(filters.get("from", default.isoformat()))
    end = date.fromisoformat(filters.get("to", date.max.isoformat()))
    topic = filters.get("topic", "").casefold()
    favorites = {m["assessment_id"] for m in bot.feedback.list(*bot.actor, at=at)
                 if m["action"] in ("save", "write")} if section == "favorites" else set()
    for job in visible(bot, at):
        change = job["change"]
        if not start <= moment(job["at"]).astimezone(zone).date() <= end:
            continue
        if filters.get("source") and not any(e["source"] == filters["source"] for e in change["evidence"]):
            continue
        if filters.get("profile", job["profile"]) != job["profile"]:
            continue
        if topic not in " ".join([change["summary"], *job.get("tags", [])]).casefold():
            continue
        if section == "archive":
            yield job
        elif section == "favorites":
            if job["assessment_id"] in favorites:
                yield job
        elif job["status"] == "selected" and job["mode"] == "live":
            if (section == "current" or (section == "urgent" and job["urgent"])
                    or job.get("purpose") == section):
                yield job


def why(bot, job):
    change = job["change"]
    delivery = bot.db.execute("""
        SELECT status FROM bot_delivery WHERE project=? AND recipient=? AND change_id=?""",
        (*bot.scope, job["change_id"])).fetchone()
    return (f'{change["summary"]}\n{job["profile"]} · {job["score"] if job["score"] is not None else "–"}/10'
            f' · {job["status"]} · {job["stage"]}\n{job["reason"]}\n'
            f'Срочность – {change["reason"]}. Доставка – {delivery[0] if delivery else "не назначена"}\n'
            f'Срез {job["cutoff"]} · свидетельств {len(change["evidence"])}\n'
            f'ID {job["assessment_id"]}\nПравила {job["revision"]}')


def similar(bot, job):
    report = bot.audience.explain(*bot.actor, job["assessment_id"])
    lines = [report["reason"], f'Сигнал личных отметок на {report["cutoff"]} – {report["owner"]}']
    for example in report["examples"]:
        rates = [example[k+"_per_1000"] for k in ("reactions", "forwards")]
        reactions, forwards = ["нет данных" if v is None else f"{v:g}" for v in rates]
        lines.append(f'{example["published_at"]} · {example["url"]}\n{example["text"][:150]}\n'
                     f'{example["reason"]}. {example["performance"]}, выборка из {example["group_size"]}. '
                     f'На 1000 просмотров – реакций {reactions}, пересылок {forwards}')
    return "\n".join(lines)


def sources(bot, job, at):
    changes = bot.events.timeline(bot.project, at=at)["changes"]
    lines = []
    for change in changes:
        if change["event_id"] != job["event_id"]:
            continue
        lines.append(f'{change["summary"]} · {change["event_at"] or "дата неизвестна"}')
        for e in change["evidence"]:
            links = [url for url in (e["source_url"], *e["links"]) if isinstance(url, str)]
            lines.append(f'{e["source"]} · {e["published_at"] or "дата неизвестна"} · '
                         f'{e["fact"]["summary"][:200]}\n' + "\n".join(dict.fromkeys(links)))
    return "\n".join(lines) or "Ссылки недоступны"

def card_text(bot, cards, urgent):
    first = cards[0]["change"]
    names = {"news": "Новость", "tools": "Инструмент", "telegram": "Инфоповод", "urgent": "Последствия"}
    lines = ["Срочное" if urgent else "Подборка", first["summary"][:400],
             f'Событие – {first["event_at"] or "дата неизвестна"}',
             f'Впервые замечено – {first["first_seen_at"]}', cards[0]["source_url"]]
    if first.get("previous_change_id"):
        lines.insert(1, "Изменение события")
    for job in cards:
        raw = bot.audience.card(*bot.actor, job["assessment_id"])
        # Horizon webhook cards contain Markdown and HTML anchors. Telegram gets only plain text.
        lines.append(f'\n{names[job["purpose"]]} · {job["score"]:g}/10')
        for line in raw.splitlines():
            if not line or line.startswith(("Материал ", '<a id="item-', "## [", "**Теги**")):
                continue
            if re.fullmatch(r".+ · .+ · \d{2}\.\d{2}\.\d{4} .*", line):
                continue
            lines.append(line.replace("**", "").replace(r"\_", "_"))
    return "\n".join(lines)
