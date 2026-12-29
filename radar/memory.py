"""Bring in what ai-news-bot sent and how the reader rated it. Reads a copy of its database, sends nothing."""
import argparse
from contextlib import closing
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import time

from .archive import Archive, digest, encode, utc
from .desk import MEMORY, address, plain, said
from .events import moment
from .feedback import Feedback
from .monitor import emit
from .scheduler import iso

# The reader could add a reason to a refusal: three of them say only that the story was not for them.
VERDICTS = {"good": "like", "bad": "miss", "known": "known", "old": "late", "repeat": "repeat",
            "offtopic": "miss", "vague": "miss", "ad": "miss"}


def told(project, row, stamp, kind):
    """One story of the previous bot in the shape of a sent card."""
    verdict = json.loads(row["verdict"] or "{}")
    title = said(verdict.get("title_ru"), 200) or plain(row["title"], 200)
    url = row["url"] if address(row["url"]) else ""
    key = digest([project, "ai-news-bot", row["nid"]])
    source = "feed:" + row["source"]
    seen = utc(row["discovered"])
    evidence = dict(source=source, source_url=url, published_at=utc(row["published"]) if row["published"] else seen,
                    title=plain(row["title"], 300))
    return dict(
        assessment_id=key, project=project, profile="desk", purpose="news", revision="ai-news-bot", change_id=key, event_id=key,
        source=source, source_url=url, mode="live", urgent=False, tags=[], calls=[], cost=0, status="carried", stage="carried",
        at=stamp, cutoff=stamp, score=verdict.get("score"), reason=said(verdict.get("reason"), 300),
        change=dict(change_id=key, event_id=key, summary=title, subject="", event_at=evidence["published_at"], first_seen_at=seen,
                    mode="live", urgent=False, confirmed=False, reason="", evidence=[evidence]),
        item=dict(title=evidence["title"], text="", **({"prices": True} if row["source_group"] == "pricing" else {})),
        **({"idea": True} if kind == "idea" else {}),       # sent as a subject for a post, not as news
        card=dict(title=title, what=said(verdict.get("summary_ru"), 600), why=said(verdict.get("reason"), 300), url=url))


def carry(archive, project, path, at):
    """A second run adds only what is new: keys of stories and marks come from the previous bot."""
    row = archive.db.execute("SELECT recipient FROM bot_recipients WHERE project=?", (project,)).fetchone()
    if not row:
        raise ValueError("У проекта нет получателя")
    user = str(row[0])
    feedback = Feedback(archive)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as old:
        old.row_factory = sqlite3.Row
        sent = {r["nid"]: r for r in old.execute("SELECT nid,kind,max(ts) AS ts FROM sends WHERE nid IS NOT NULL GROUP BY nid")}
        marks = [(r["nid"], VERDICTS[r["verdict"]], r["ts"]) for r in old.execute("SELECT * FROM feedback_log ORDER BY ts")]
        # A bookmark could also be put on an entry of the ideas archive that was never sent.
        marks += [(nid, "save", r["saved_at"]) for r in old.execute("SELECT * FROM bookmarks WHERE NOT hidden")
                  if (nid := json.loads(r["snapshot"]).get("nid")) in sent]
        start = moment(at) - MEMORY
        stamps = {nid: r["ts"] for nid, r in sent.items() if start <= moment(r["ts"]) <= moment(at)}
        for nid, _, ts in marks:
            # A mark points at a story that was there before it.
            stamps[nid] = min(sent[nid]["ts"] if nid in sent else ts, ts, key=moment)
        stories = []
        for nid, ts in stamps.items():
            found = old.execute("SELECT i.*,v.verdict FROM items i LEFT JOIN verdicts v USING(nid) WHERE nid=?", (nid,)).fetchone()
            if not found:
                raise ValueError("В базе прежнего бота нет отправленной записи")
            stories.append(told(project, found, utc(ts), sent[nid]["kind"] if nid in sent else None))
    added = 0
    with archive.db:
        archive.db.execute("BEGIN IMMEDIATE")
        for job in stories:
            added += archive.db.execute("INSERT OR IGNORE INTO assessments VALUES (?,?,?,?,?,?)", (
                job["assessment_id"], project, job["revision"], job["at"].rstrip("Z"), job["status"], encode(job))).rowcount
    rated = sum(feedback.record(project, user, digest([project, "ai-news-bot", nid]), action,
                               key=f"ai-news-bot:{action}:{nid}:{ts}", at=ts) for nid, action, ts in marks)
    return dict(stories=len(stories), added=added, marks=len(marks), marks_added=rated)


def main():
    parser = argparse.ArgumentParser(description="Память и оценки прежнего бота")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--project", default="news")
    parser.add_argument("--copy", type=Path, required=True, help="копия базы ai-news-bot, только чтение")
    args = parser.parse_args()
    if not args.db.is_file() or not args.copy.is_file():
        parser.error("Нет базы Radar или копии базы прежнего бота")
    with Archive(args.db) as archive:
        emit(carry(archive, args.project, args.copy, iso(time.time())))


if __name__ == "__main__":
    main()
