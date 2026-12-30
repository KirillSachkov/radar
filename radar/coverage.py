"""Measure the stream using public channel publication times and confirmed deliveries."""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from statistics import median
from types import SimpleNamespace
from urllib.parse import urlsplit

from .archive import utc
from .buzz import LOUD, SPAN, View, parts
from .events import moment
from .models import ZONE


def groups(view):
    """Anchor a cluster on its first post, never chain unrelated neighbours."""
    clusters = []
    for post in view.posts:
        target = None
        for cluster in reversed(clusters):
            first = cluster[0]
            if moment(post["at"]) - moment(first["at"]) > SPAN:
                break
            if view.alike(first["event"], post["event"]):
                target = cluster
                break
        if target is None:
            target = []
            clusters.append(target)
        target.append(post)
    return clusters


def daily(desk, at, window):
    """One fresh representative per missed story goes through the normal editor."""
    slot = "coverage:" + moment(at).astimezone(ZONE).date().isoformat()
    if desk.slot(slot):
        return
    view = desk.buzz.look(at)
    waiting = desk.since(at, window, "pending")
    known = desk.sent(at) + waiting
    found = []
    for cluster in groups(view):
        if len({p["source"] for p in cluster}) < LOUD:
            continue
        event = cluster[0]["event"]
        jobs = [desk.store.get(desk.project, p["assessment_id"]) for p in cluster]
        if any(j.get("checked") or j.get("merged_into") or j["status"] != "rejected" for j in jobs):
            continue
        if any(j.get("event") and view.alike(event, j["event"]) for j in known):
            continue
        fresh = [j for j in jobs if j["stage"] in ("triage", "choice")
                 and moment(j["change"]["event_at"]) >= moment(at) - window]
        if fresh:
            job = max(fresh, key=lambda j: (j["score"], j["at"]))
            found.append(job)
            known.append(job)
    with desk.db:
        desk.db.execute("INSERT INTO desk_slots(project,slot,at,state,progress) VALUES (?,?,?,'done',?)",
                        (desk.project, slot, at, json.dumps(dict(candidates=len(found)))))
        for job in found:
            desk._finish(job, status="pending", checked=at, lost=False, weighed=0)


def from_x(job):
    urls = [job.get("source_url"), *job["item"].get("links", [])]
    return any(urlsplit(url).hostname in ("x.com", "twitter.com", "www.x.com", "www.twitter.com") for url in urls if url)


def week(db, project, user, at):
    now = moment(at).astimezone(ZONE)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    days = {(start + timedelta(days=i)).date().isoformat(): dict(messages=0, rubles=0) for i in range(7)}
    for day, cost in db.execute("""SELECT day,sum(coalesce(cost,amount)) FROM model_days JOIN model_calls USING(id)
                                   WHERE project=? AND day>=? GROUP BY day""", (project, min(days))):
        if day in days:
            days[day]["rubles"] = cost / 1e6
    sent = {}
    for row in db.execute("""
            SELECT a.snapshot,d.attempted FROM bot_delivery d JOIN bot_cards c ON c.delivery=d.id
            JOIN assessments a USING(assessment_id)
            WHERE d.project=? AND d.recipient=? AND d.status='sent' AND a.project=d.project
            AND d.attempted BETWEEN ? AND ? AND json_extract(a.snapshot,'$.profile')='desk'
            ORDER BY d.attempted""", (project, user, (start - SPAN).timestamp(), now.timestamp())):
        job = json.loads(row[0])
        sent[job["assessment_id"]] = dict(job, delivered=datetime.fromtimestamp(row[1], ZONE))
    bounds = parts(sent.values())
    view = View(SimpleNamespace(db=db, project=project), at, span=now-start+SPAN)
    matched = {key: [] for key in sent}
    unmatched = []
    for post in view.posts:
        key = post["story"] or post["assessment_id"]
        if key not in sent:
            key = next((k for k, job in reversed(sent.items()) if job.get("event")
                        and abs(moment(post["at"]) - moment(job["change"]["event_at"])) <= SPAN
                        and (not bounds[k]["after"] or moment(post["at"]) >= moment(bounds[k]["after"]))
                        and (not bounds[k]["until"] or moment(post["at"]) < moment(bounds[k]["until"]))
                        and view.alike(post["event"], job["event"])), None)
        if key:
            matched[key].append(post)
        else:
            unmatched.append(post)
    missed = []
    view.posts = unmatched
    for cluster in groups(view):
        channels = {p["source"] for p in cluster}
        if len(channels) < LOUD or moment(cluster[-1]["at"]) < start:
            continue
        jobs = [json.loads(db.execute("SELECT snapshot FROM assessments WHERE assessment_id=?",
                                      (p["assessment_id"],)).fetchone()[0]) for p in cluster]
        job = max(jobs, key=lambda j: (bool(j.get("checked")), j["status"] != "rejected", j["score"]))
        reason = {"selected": "Нет подтверждения доставки", "pending": "Ждёт редактора"}.get(job["status"], job["reason"])
        missed.append(dict(event=cluster[0]["event"], channels=len(channels), reason=reason,
                           url=job["source_url"], x=any(map(from_x, jobs))))
    stories, leads, seen = [], [], set()
    for key, job in sent.items():
        when = job["delivered"]
        event = job.get("event")
        repeated = bool(event and event in seen and not job["card"].get("before"))
        seen.add(event)
        if when < start:
            continue
        days[when.date().isoformat()]["messages"] += 1
        posts = matched[key]
        lead = None
        if posts:
            lead = (moment(posts[0]["at"]) - when).total_seconds() / 60
            leads.append(lead)
        mark = db.execute("""SELECT active FROM feedback WHERE project=? AND user=? AND assessment_id=?
                             AND action='repeat' AND at<=? ORDER BY at DESC,rowid DESC LIMIT 1""",
                          (project, str(user), key, utc(at).rstrip("Z"))).fetchone()
        stories.append(dict(title=job["card"]["title"], sent=when.isoformat(), url=job["card"]["url"],
                            lead_minutes=round(lead, 2) if posts else None, rescued=bool(job.get("checked")),
                            possible_repeat=repeated, marked_repeat=bool(mark and mark[0])))
    return dict(days=[dict(day=k, **v) for k, v in days.items()], missed=missed, stories=stories,
                compared=len(leads), ahead=sum(x > 0 for x in leads), behind=sum(x < 0 for x in leads),
                median_minutes=round(median(leads), 2) if leads else None,
                x_misses=sum(m["x"] for m in missed),
                **{field: sum(s[field] for s in stories) for field in ("rescued", "possible_repeat", "marked_repeat")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--project", default="news")
    args = parser.parse_args()
    with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        user, = db.execute("SELECT recipient FROM bot_recipients WHERE project=?", (args.project,)).fetchone()
        print(json.dumps(week(db, args.project, user, datetime.now(ZONE).isoformat()), ensure_ascii=False, indent=2))
