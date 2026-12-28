"""Measure coverage without letting held-out publications choose the candidates."""
from statistics import median

from . import channels
from .assessments import Assessments
from .events import Events, moment
from .facts import extract
from .feedback import Feedback
from .comparison import contaminated


def _identity(fact):
    return tuple(fact[k] for k in ("subject", "version", "action", "scope"))


def _controls(archive, project, start, end, selected):
    targets = set()
    for source, config in channels.subscriptions(archive, project).items():
        if not config["control"]:
            continue
        for row in archive.observations(project, source=source, at=end.isoformat()):
            if (moment(row["observed_at"]) < start or row["mode"] != "live"
                    or row["published_at"] and moment(row["published_at"]) > end):
                continue
            targets.update(_identity(f) for f in extract(row) if f["subject"])
    return dict(total=len(targets), found=len(targets & set(selected)),
                found_without=len(targets & {k for k, covered in selected.items() if covered}),
                missed=sorted(targets - set(selected)))


def source_value(archive, project, user, *, source, start, at, own_source=None, cost_per_run=None):
    """Leave a news channel out of first detection, with clustering held fixed."""
    if cost_per_run is not None and (type(cost_per_run) is not int or cost_per_run < 0):
        raise ValueError("Цена одной попытки должна быть целым неотрицательным числом")
    begin, end = moment(start), moment(at)
    if begin >= end:
        raise ValueError("Нужен непустой период")
    news = channels.selected(archive, project, "news") - {own_source}
    if source not in news:
        raise PermissionError("Канал недоступен для сравнения")
    excluded = set(channels.subscriptions(archive, project)) - news
    events, store, feedback = Events(archive), Assessments(archive), Feedback(archive)
    held = contaminated(archive, project)
    approved = {store.get(project, m["assessment_id"])["change_id"]
                for m in feedback.list(project, user, at=at)
                if m["assessment_id"] not in held and m["action"] in ("like", "write", "save", "published")}
    timeline = events.timeline(project, at=at, exclude_sources=excluded)
    selected, lost, later, leads = {}, [], [], []
    total = repeats = 0
    for change in timeline["changes"]:
        observations = [e for e in change["evidence"] if e["mode"] == "live"]
        if not observations or moment(observations[0]["observed_at"]) < begin:
            continue
        other = next((e for e in observations if e["source"] != source), None)
        selected[_identity(change)] = other is not None
        first = next((e for e in observations if e["source"] == source), None)
        if not first:
            continue
        total += 1
        entry = dict(change_id=change["change_id"], summary=change["summary"], url=first["source_url"],
                     approved=change["change_id"] in approved, observed_at=first["observed_at"],
                     published_at=first["published_at"], event_at=change["event_at"])
        if not other:
            lost.append(entry)
            continue
        seconds = (moment(other["observed_at"]) - moment(first["observed_at"])).total_seconds()
        leads.append(seconds)
        if seconds > 0:
            later.append(dict(entry, delay_seconds=seconds, alternative=other["source_url"]))
        elif seconds < 0:
            repeats += 1
    runs = [r for r in archive.reports(project) if r["source"] == source and r["mode"] == "live"
            and begin <= moment(r["observed_at"]) <= end]
    return dict(source=source, start=start, at=at, days=(end - begin).total_seconds() / 86400,
                runs=len(runs), errors=sum(r["status"] not in ("success", "empty") for r in runs),
                cost=None if cost_per_run is None else len(runs) * cost_per_run,
                changes=total, unique=len(lost), repeat_fraction=repeats / total if total else None,
                overlap=len(leads), median_lead_seconds=median(leads) if len(leads) >= 10 else None,
                without=dict(lost=lost, later=later, approved_lost=sum(e["approved"] for e in lost),
                             approved_later=sum(e["approved"] for e in later)),
                control=_controls(archive, project, begin, end, selected))
