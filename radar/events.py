"""Replay authorized observations as changes to events."""
from collections import defaultdict
from datetime import datetime

from .archive import digest, utc
from .channels import excluded
from .facts import extract
from .event_history import History, apply_edits
from .horizon import groups


def moment(value):
    return datetime.fromisoformat(utc(value).replace("Z", "+00:00"))


def evidence(row, fact):
    published = utc(row["published_at"]) if row["published_at"] else None
    kind = row.get("time_kind", "publisher" if published else "unknown")
    primary = row.get("primary") is True or fact.get("github", False)
    date, basis = None, "unknown"
    if kind == "chart":
        basis = "chart"
    elif row.get("event_at") is not None:
        try:
            date, basis = utc(row["event_at"]), "explicit"
        except (ValueError, TypeError, AttributeError, OverflowError):
            basis = "invalid"
    elif primary and published and kind == "publisher":
        date, basis = published, "github_release" if fact.get("github") else "primary_publication"
    fields = ("source", "external_id", "version_id", "publication_id", "observation_id",
              "source_url", "links", "observed_at", "mode")
    return dict({name: row[name] for name in fields}, published_at=published, event_at=date,
                time_kind=kind, primary=primary, precision=row.get("precision", "second" if date else "unknown"),
                time_basis=basis)


def freshness(change, primary, at):
    if change.get("ambiguous"):
        return "ambiguous_incident"
    if "superseded_by" in change:
        return "superseded"
    if change["mode"] != "live" or primary["mode"] != "live":
        return "archive"
    if primary["time_basis"] == "chart":
        return "chart"
    if primary["time_basis"] == "invalid":
        return "invalid_time"
    if not primary["event_at"]:
        return "unknown_time"
    if not primary["primary"]:
        return "unconfirmed"
    if primary["precision"] not in ("second", "minute", "exact"):
        return "imprecise_time"
    date = moment(primary["event_at"])
    if date > at or date > moment(primary["observed_at"]):
        return "future_event"
    if (at - date).total_seconds() > 43200:
        return "expired"
    if any(item["published_at"] and moment(item["published_at"]) < date for item in change["evidence"]):
        return "earlier_evidence"
    if change["action"] not in ("outage", "recovery", "access", "price", "security"):
        return "no_consequence"
    return "fresh"


def describe(change, at):
    items = change["evidence"]
    primary = min(items, key=lambda i: (not i["primary"], not i["event_at"],
                                        moment(i["event_at"] or i["observed_at"])))
    date = primary["event_at"]
    first = items[0]["observed_at"]
    delay = (moment(first) - moment(date)).total_seconds() if date else None
    change.update(version_id=primary["version_id"], event_at=date, first_seen_at=first,
                  sent_at=None, time_basis=primary["time_basis"], delay_seconds=delay,
                  confirmed=primary["primary"], mode=items[0]["mode"],
                  assessment_key=digest([change["change_id"], date, primary["primary"]]))
    reason = freshness(change, primary, at)
    return dict(change, urgent=reason == "fresh", reason=reason)


def episode_id(base, recoveries, item):
    date = item["event_at"]
    if date:
        for end, previous in recoveries:
            if moment(date) <= end:
                return previous
    if recoveries:
        return digest([base, recoveries[-1][1]])
    return base


def horizon_copies(rows, skipped):
    originals = []
    for row in rows:
        if row["source_url"]:
            originals.append(dict(row, title=row["title"] or row["text"] or "", text=row["text"] or ""))
        else:
            skipped.append(dict(observation_id=row["observation_id"], reason="no_url"))
    return originals


def trace_groups(rows, changes, skipped):
    originals = horizon_copies(rows, skipped)
    return group_trace(groups(originals) if originals else (), observation_changes(changes))


def observation_changes(changes):
    by_observation = defaultdict(list)
    for change in changes:
        for item in change["evidence"]:
            by_observation[item["observation_id"]].append(change["change_id"])
    return by_observation


def group_trace(grouped, by_observation):
    result = []
    for group in grouped:
        ids = group["observation_ids"]
        keys = list(dict.fromkeys(k for obs in ids for k in by_observation[obs]))
        result.append(dict(observation_ids=ids, change_ids=keys,
                           decision=group.get("reason") or ("split" if len(keys) > 1 else "keep")))
    return result


def candidates(changes):
    seen = {}
    suggestions = []
    for change in changes:
        for item in change["evidence"]:
            for link in [item["source_url"], *(item["links"] or [])]:
                if not isinstance(link, str):
                    continue
                first = seen.setdefault(link, change["change_id"])
                if first != change["change_id"]:
                    suggestions.append(dict(left=first, right=change["change_id"], reason="shared_link"))
                    break
    return suggestions


class Events(History):
    def pending(self, project, *, at, assessed, mode="live", exclude_sources=()):
        """Pass keys already evaluated under the same profile, instructions and policy."""
        held = excluded(self.archive, project, role="news").union(exclude_sources)
        report = self.timeline(project, at=at, exclude_sources=held)
        return [c for c in report["changes"] if c["mode"] == mode and "superseded_by" not in c
                and not c.get("ambiguous") and c["assessment_key"] not in assessed]

    def timeline(self, project, *, at, horizon=False, exclude_sources=(), sent=None):
        if self.db.in_transaction:
            return self._replay(project, at, horizon, exclude_sources, sent)
        with self.db:
            self.db.execute("BEGIN")
            return self._replay(project, at, horizon, exclude_sources, sent)

    def _replay(self, project, at, horizon, exclude_sources, sent):
        exclude_sources = excluded(self.archive, project).union(exclude_sources)
        eligible, skipped = [], []
        changes, aliases, latest = {}, {}, {}
        recoveries = defaultdict(list)
        names = set()
        rows = self.archive.observations(project, at=at)
        for row in sorted(rows, key=lambda x: moment(x["observed_at"])):
            if row["published_at"] and moment(row["published_at"]) > moment(at):
                continue
            if row["source"] in exclude_sources:
                continue
            parsed = extract(row)
            if not parsed:
                skipped.append(dict(observation_id=row["observation_id"], reason="no_text"))
                continue
            eligible.append(row)
            for fact in parsed:
                name = fact["subject"]
                if not name:
                    name = digest([row["version_id"], fact["summary"]])
                short = name.split("/")[-1]
                if "/" in name:
                    aliases.setdefault(short, set()).add(name)
                    if short in names and len(aliases[short]) == 1:
                        name = short
                elif name not in names and len(aliases.get(short, ())) == 1:
                    name, = aliases[short]
                names.add(name)
                item = evidence(row, fact)
                item.update(fact_id=digest([project, row["version_id"], fact]), fact=fact)
                action = fact["action"]
                event = digest([project, name, fact["version"]])
                ambiguous = False
                if action in ("outage", "recovery"):
                    base = digest([event, "incident", fact["scope"]])
                    event = episode_id(base, recoveries[base], item)
                    if recoveries[base] and not item["event_at"]:
                        event = digest([base, item["fact_id"]])
                        ambiguous = True
                    if action == "recovery" and item["primary"] and item["event_at"]:
                        if not recoveries[base] or recoveries[base][-1][1] != event:
                            recoveries[base].append((moment(item["event_at"]), event))
                detail = fact["summary"] if action == "correction" else ""
                key = digest([event, action, fact["scope"], detail])
                item["decision"] = "repeat" if key in changes else "new"
                if key not in changes:
                    changes[key] = dict(**fact, event_id=event, change_id=key, ambiguous=ambiguous, evidence=[])
                changes[key]["evidence"].append(item)
        visible = {i["fact_id"] for c in changes.values() for i in c["evidence"]}
        history = self.history(project, at, visible)
        apply_edits(changes, history)
        for key, change in changes.items():
            previous = latest.get(change["event_id"])
            if previous:
                change["previous_change_id"] = previous
                recovered = change["action"] == "recovery" and changes[previous]["action"] == "outage"
                if change["action"] == "correction" or (recovered and any(i["primary"] for i in change["evidence"])):
                    changes[previous]["superseded_by"] = key
            latest[change["event_id"]] = key
        results = [describe(change, moment(at)) for change in changes.values()]
        if sent:
            for change in results:
                date = sent.get(change["change_id"])
                if date and moment(change["first_seen_at"]) <= moment(date) <= moment(at):
                    change["sent_at"] = utc(date)
        return dict(changes=results, history=history, skipped=skipped, candidates=candidates(results),
                    groups=trace_groups(eligible, results, skipped) if horizon else [])


def main():
    import argparse
    import json
    from pathlib import Path
    from . import Archive

    parser = argparse.ArgumentParser(description="События Radar и журнал решений")
    parser.add_argument("--db", type=Path, default=Path(".local/demo.sqlite"))
    parser.add_argument("--project", default="news")
    parser.add_argument("--at", required=True, help="Срез с часовым поясом")
    parser.add_argument("--horizon", action="store_true", help="Сопоставить с группами Horizon")
    actions = parser.add_subparsers(dest="action")
    for action, count in (("merge", 2), ("split", 1), ("undo", 0)):
        sub = actions.add_parser(action)
        sub.add_argument("--reason", required=True)
        if count:
            sub.add_argument("facts", nargs=count, metavar="fact_id")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Архив не найден")
    with Archive(args.db) as archive:
        events = Events(archive)
        if args.action:
            getattr(events, args.action)(args.project, *getattr(args, "facts", []),
                                         at=args.at, reason=args.reason)
        report = events.timeline(args.project, at=args.at, horizon=args.horizon)
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
