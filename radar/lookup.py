"""Private, read-only lookup on the Radar host. No chat, publication or model calls."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from .archive import utc
from .models import ZONE
from .pulse import Pulse, solid
from .scheduler import Scheduler, iso


def search(db, project, recipient, words="", *, decisions=False, limit=10, message=None):
    """Only confirmed cards by default. Never export feedback or a stored list of channel names."""
    terms = words.casefold().split()
    found = []
    for row in db.execute("""
            SELECT a.snapshot,d.status AS delivery,d.message_id,d.attempted
            FROM assessments a LEFT JOIN bot_cards c USING(assessment_id)
            LEFT JOIN bot_delivery d ON d.id=c.delivery AND d.project=a.project AND d.recipient=?
            WHERE a.project=? AND json_extract(a.snapshot,'$.profile')='desk'
            AND (? OR d.status='sent') AND (? IS NULL OR (d.status='sent' AND d.message_id=?))
            ORDER BY CASE WHEN ? THEN a.at ELSE d.attempted END DESC, a.rowid DESC""",
            (recipient, project, decisions, message, message, decisions)):
        job = json.loads(row["snapshot"])
        card = job.get("card", {})
        evidence = job["change"]["evidence"]
        links = list(dict.fromkeys(u for u in [card.get("url"), *(e["source_url"] for e in evidence)] if u))
        title = card.get("title") or job["item"]["title"]
        text = " ".join([title, job["item"]["text"], card.get("what", ""), card.get("why", ""), *(m["text"] for m in card.get("more", [])),
                         *(e["title"] for e in evidence), *links]).casefold()
        if not all(word in text for word in terms):
            continue
        found.append(dict(title=title, links=links, at=job["at"], message=row["message_id"],
                          sent=iso(row["attempted"]) if row["delivery"] == "sent" else None,
                          delivery=row["delivery"], status=job["status"], stage=job["stage"],
                          score=job.get("score"), reason=job.get("reason"),
                          **{k: card[k] for k in ("what", "more", "why", "try", "doubt", "angle") if card.get(k)}))
        if len(found) >= limit:
            break
    return found


def response(db, project, at):
    pulse = Pulse(SimpleNamespace(db=db, project=project))
    posts = pulse.response(at)
    return dict(posts=len(posts), topics=[dict(t, small=not solid(t)) for t in pulse.topics(posts)],
                examples=[{k: p[k] for k in ("channel", "title", "url", "times", "views")} for p in posts[:10]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/radar/radar.db"))
    parser.add_argument("--project", default="news")
    parser.add_argument("words", nargs="*")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--decisions", action="store_true")
    mode.add_argument("--message", type=int)
    mode.add_argument("--sources", action="store_true")
    mode.add_argument("--channels", action="store_true")
    args = parser.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        owner = db.execute("SELECT recipient FROM bot_recipients WHERE project=?", (args.project,)).fetchone()
        if not owner:
            parser.error("У проекта нет получателя")
        if args.sources:
            result = Scheduler(SimpleNamespace(db=db)).health(args.project)
        elif args.channels:
            result = response(db, args.project, utc(datetime.now(ZONE).isoformat()))
        else:
            result = search(db, args.project, owner[0], " ".join(args.words),
                            decisions=args.decisions, message=args.message)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
