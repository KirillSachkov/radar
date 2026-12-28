"""Daily shadow rankings and a separate evaluation over verified impressions."""
from collections import defaultdict

from . import channels
from .archive import encode, utc


VARIANTS = ("baseline", "topic", "own", "references")


def contaminated(archive, project):
    """Hide decisions whose inputs are no longer available for news."""
    held = channels.excluded(archive, project, role="news")
    if not held:
        return set()
    rows = archive.db.execute("""
        SELECT DISTINCT assessment_id FROM assessment_inputs WHERE project=?
        AND source IN (SELECT value FROM json_each(?))""", (project, encode(sorted(held))))
    return {r[0] for r in rows}


def _rank(job, signals):
    base = job["score"]
    owner = max(-1, min(1, signals["owner"]))
    scores = dict.fromkeys(VARIANTS, base)
    if signals["matches"] >= 10:
        scores["topic"] += .25
    for name in ("own", "references"):
        rates = [signals["own"]]
        if name == "references":
            rates.append(signals["references"])
        known = [r for r in rates if r is not None]
        if known:
            lift = sum(max(-1, min(1, r - 1)) for r in known) / len(known)
            scores[name] += lift + owner * .25
    return scores


def _evaluate(days, shown, marks):
    actions = defaultdict(set)
    for mark in marks:
        actions[mark["assessment_id"]].add(mark["action"])

    def counts(ids):
        visible = set(ids) & shown
        return dict(count=len(visible), unshown=len(ids) - len(visible),
                    useful=sum(bool(actions[i] & {"save", "write"}) for i in visible),
                    **{a: sum(a in actions[i] for i in visible) for a in ("save", "write", "published")})

    totals = counts([key for d in days for key in d["signals"]])
    outcomes = {v: counts([key for d in days for key in d["orders"][v]]) for v in VARIANTS}
    choice = "baseline"
    reason = "Недостаточно данных для вывода"
    if len(days) >= 7 and totals["count"] >= 30 and not totals["unshown"]:
        choice = max(VARIANTS, key=lambda v: outcomes[v]["useful"])
        reason = "Больше сохранений или выборов в работу" if choice != "baseline" else "Выигрыш не обнаружен"
    return dict(outcomes=outcomes, shown=totals, choice=choice, reason=reason)


def compare(audience, project, user, *, start, at, profile, limit=5, shown=()):
    start, at = utc(start), utc(at)
    if start.rstrip("Z") > at.rstrip("Z") or type(limit) is not int or limit < 1:
        raise ValueError("Проверьте период и размер выдачи")
    by_day = defaultdict(dict)
    held = contaminated(audience.archive, project)
    for edition in audience.store.editions(project, at=at):
        if edition["mode"] != "live" or edition["at"].rstrip("Z") < start.rstrip("Z"):
            continue
        for key in edition["assessment_ids"]:
            job = audience.store.get(project, key)
            if job["profile"] != profile or job.get("purpose") != "telegram" or key in held:
                continue
            signals = audience.explain(project, user, key)
            signals.update(scores=_rank(job, signals), urgent=job["urgent"], confirmed=job["change"]["confirmed"],
                           revision=job["revision"])
            by_day[edition["at"][:10]][key] = signals
    days = []
    for day, entries in by_day.items():
        orders = {}
        for v in VARIANTS:
            orders[v] = sorted(entries, key=lambda k: entries[k]["scores"][v], reverse=True)[:limit]
        days.append(dict(day=day, signals=entries, orders=orders))
    labels = audience.feedback.list(project, user, at=at)
    return dict(start=start, at=at, profile=profile, limit=limit, days=days, **_evaluate(days, set(shown), labels))
