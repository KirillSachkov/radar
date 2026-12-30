"""Find older reports for the card writer. Only a match on the change itself bounds its date."""
from collections import Counter
from datetime import date
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
from math import log
import re
import time
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree

from . import article
from .archive import utc
from .events import moment
from .models import ZONE


def day(at):
    return moment(at).astimezone(ZONE).date()


def terms(text):
    return set(re.findall(r"[^\W_]{3,}|\d+", text.casefold()))


def archive_reports(desk, members, at):
    """Include unjudged and rejected publications. Rare names count more than common words."""
    wanted, keys = set(), set()
    for job in members:
        keys.update(terms(job.get("event") or ""))
        wanted.update(terms(job["item"]["title"]))
    wanted.update(keys)
    if not wanted:
        return []
    cutoff = min(utc(j["change"]["evidence"][0]["published_at"]) for j in members)
    routes = {route.url for route in desk.editor.text}
    allowed = {source for source, providers in desk.db.execute(
        "SELECT source,providers FROM model_policy WHERE project=?", (desk.project,))
        if source not in desk.own and routes <= set(json.loads(providers))}
    found, counts = [], Counter()
    for version, source, content, edited in desk.db.execute("""
            SELECT v.id,p.source,v.content,
                CASE WHEN v.id<>(SELECT min(id) FROM versions WHERE publication_id=p.id)
                THEN (SELECT min(rtrim(b.observed_at,'Z')) FROM observations o JOIN batches b ON b.id=o.batch_id
                      WHERE o.version_id=v.id) END
            FROM versions v JOIN publications p ON p.id=v.publication_id
            JOIN grants g ON g.source=p.source AND g.project=?
            WHERE rtrim(p.first_seen_at,'Z')<=? AND EXISTS (
                SELECT 1 FROM observations o JOIN batches b ON b.id=o.batch_id
                WHERE o.version_id=v.id AND rtrim(b.observed_at,'Z')<=?)""",
            (desk.project, utc(at).rstrip("Z"), utc(at).rstrip("Z"))):
        if source not in allowed:
            continue
        item = json.loads(content)
        stamp = item.get("published_at")
        # An addition to an old post is known only from the first observation of that revision.
        if stamp and edited and edited > utc(stamp).rstrip("Z"):
            stamp = edited + "Z"
        if not stamp or utc(stamp).rstrip("Z") >= cutoff.rstrip("Z"):
            continue
        title = str(item.get("title") or "")
        text = str(item.get("text") or "")
        links = " ".join(str(u) for u in item["links"][:8]) if isinstance(item.get("links"), list) else ""
        common = wanted & terms(title + " " + text[:4000] + " " + links)
        if common:
            counts.update(common)
            found.append((common, stamp, version, title, text, links))
    weights = {word: log(1 + len(found) / count) for word, count in counts.items()}
    ranked = []
    for common, stamp, version, title, text, links in found:
        rare = min((common & keys) or common, key=lambda w: (counts[w], w))
        start = max(0, text.casefold().find(rare) - 100)
        excerpt = " ".join((title[:180] + " " + text[start:start+300]).split())
        if rare not in excerpt.casefold() and rare in links.casefold():
            excerpt += " (ссылка на " + rare + ")"
        rank = sum(weights[w] ** 2 * (4 if w in keys else 1) for w in sorted(common))
        ranked.append((-rank, day(stamp).isoformat(), version, excerpt))
    return [dict(date=d, version_id=v, text=t) for _, d, v, t in sorted(ranked)[:8]]


def verdict(answer, reports, at, important):
    """An earlier report proves the fact was known by that day, even without an exact release date."""
    today = day(at)
    try:
        event = date.fromisoformat(str(answer.get("event")))
    except ValueError:
        event = None
    match = answer.get("earlier")
    if event and (today - event).days > 3:
        return dict(drop="old", event=str(event))
    if type(match) is int and 1 <= match <= len(reports):
        seen = date.fromisoformat(reports[match - 1]["date"])
        if (today - seen).days > 3:
            return dict(drop="old", event=str(seen), bound=True)
        if event and event > seen:
            return dict(drop="unknown")
    basis = answer.get("basis")
    if (not event or event > today or not isinstance(basis, str) or len(basis.strip()) < 5
            or reports and (type(match) is not int or not 0 <= match <= len(reports))):
        return dict(drop="unknown")
    if event < today and not important:
        return dict(drop="minor", event=str(event))
    return dict(event=str(event), basis=" ".join(basis.split())[:180])


def public_reports(query, at, topic=""):
    """Undated syndication is common. Search earlier news by public product names only."""
    url = "https://news.google.com/rss/search?" + urlencode(dict(
        q=" ".join(f'"{name}"' for name in query.split()) + f" before:{day(at)}", hl="en-US", gl="US", ceid="US:en"))
    reports = []
    try:
        _, _, data = article.request(url, time.monotonic() + 5)
        if "<!DOCTYPE" in data or "<!ENTITY" in data:
            return []
        for item in ElementTree.fromstring(data).findall("./channel/item")[:100]:
            title = " ".join((item.findtext("title") or "").split())[:240]
            try:
                stamp = parsedate_to_datetime(item.findtext("pubDate") or "")
                if title and stamp.tzinfo and stamp < moment(at):
                    reports.append(dict(date=stamp.astimezone(ZONE).date().isoformat(), text=title))
            except (TypeError, ValueError, OverflowError):
                continue
    except (OSError, HTTPException, ValueError, ElementTree.ParseError):
        return []

    def relevance(report):
        title = report["text"]
        matches = sum(name.title() in title for name in query.split())
        return -len(terms(topic) & terms(title)), -matches, report["date"]
    return sorted(reports, key=relevance)[:6]


def investigate(desk, members, links, at):
    """Check one likely original linked by the press and search by the public feed's topic."""
    job = next((j for j in members if j["source"] in desk.public), None)
    if not job:
        return [], ""
    names = (job.get("event") or "").split("-")
    if len(names) < 2:
        names = re.findall(r"\b[A-Z][a-zA-Z0-9]{2,}\b", job["item"]["title"])
    names = [name.casefold() for name in names[:2]]
    if not names:
        return [], ""
    reports = public_reports(" ".join(names), at, job["item"]["title"] + " " + (job.get("event") or ""))
    # The publisher can link to many unrelated stories. Prefer the maker's domain or repository.
    def weight(link):
        parts = urlsplit(link)
        host = (parts.hostname or "").casefold()
        return sum(2 * (name in host) + (name in parts.path.casefold()) for name in names if len(name) >= 3)

    best = max(links, key=weight, default=None)
    original = ""
    if best and weight(best):
        page = article.read(best, timeout=5) if desk.read is article.read else desk.read(best)
        if page["text"]:
            original = f'\nВозможный первоисточник {best}\n{page["text"][:2500]}'
    return reports, original
