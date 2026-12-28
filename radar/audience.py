"""Offline views of reader response. Measurements are never extrapolated."""
from collections import defaultdict
from datetime import timedelta
import re
from statistics import median

from . import channels, history
from .archive import utc
from .assessments import Assessments
from .events import Events, moment
from .feedback import Feedback
from .models import Models
from .search import Search
from .comparison import compare, contaminated


FORMATS = {"реклама": "реклама", "личное": "личное", "закреп": "закреп",
           "подборка": "подборка", "навигация": "навигация"}
METRICS = ("reactions", "forwards")
GROUPING = "hashtags-1"


def _classify(row):
    tags = re.findall(r"(?<!\w)#(\w+)", row["text"].casefold())
    topic = next((t for t in tags if t not in FORMATS), None)
    if not topic:
        topic = next((term for term in ("редактура", "бизнес", "обучение", "код", "дизайн", "медиа")
                      if re.search(rf"\b{term}\b", row["text"].casefold())), "без темы")
    kind = "альбом" if row["album_id"] else ("медиа" if row["media"] else "текст")
    return topic, next((FORMATS[t] for t in tags if t in FORMATS), kind)


def _posts(archive, project, source, at):
    rows = {r["version_id"]: r for r in archive.observations(project, source=source, at=at)
            if r["adapter_revision"] == "telegram-export-1"}
    readings = history.snapshots(archive, project, source, at=at)
    # First message represents an album. Keep one measurement per age, nearest to target.
    samples = {}
    for reading in readings:
        row = rows[reading["version_id"]]
        age = reading["age_hours"]
        target = next((h for h in (1, 24, 72, 168) if age is not None and abs(age - h) <= .5), None)
        post = row["album_id"] or row["publication_id"]
        key = post, target
        order = int(row["external_id"]), abs(age - target) if target else 0
        if key in samples and samples[key][0] <= order:
            continue
        topic, kind = _classify(row)
        samples[key] = order, dict(source=source, topic=topic, format=kind, period=(row["published_at"] or "")[:7],
                                   age_hours=target, measured_age=age, url=row["source_url"], text=row["text"][:300],
                                   published_at=row["published_at"], observed_at=reading["observed_at"],
                                   version_id=row["version_id"], post=post,
                                   **{m + "_per_1000": reading[m + "_per_1000"] for m in METRICS})
    return [p for _, p in samples.values()]


def _distribution(posts, field):
    values = [p[field] for p in posts if p[field] is not None]
    return dict(count=len(values), median=median(values) if values else None,
                min=min(values, default=None), max=max(values, default=None))


class Audience:
    def __init__(self, archive, own_source=None):
        self.archive = archive
        self.own_source = own_source
        self.store = Assessments(archive)
        self.events = Events(archive)
        self.feedback = Feedback(archive)
        self.search = Search(Models(archive))

    def _history(self, project, at):
        for source in sorted(channels.selected(self.archive, project, "reference")):
            yield from _posts(self.archive, project, source, utc(at))

    def groups(self, project, *, at):
        grouped = defaultdict(list)
        fields = ("source", "period", "format", "age_hours", "topic")
        for post in self._history(project, at):
            grouped[tuple(post[k] for k in fields)].append(post)
        return [dict(zip(fields, key), revision=GROUPING, size=len(posts), examples=posts[:5],
                     members=[p["version_id"] for p in posts],
                     **{m: _distribution(posts, m + "_per_1000") for m in METRICS})
                for key, posts in grouped.items()]

    def _preferences(self, project, user, job, tags):
        at = job["cutoff"]
        if not self.feedback.learning(project, user, at=at):
            return {}
        held = contaminated(self.archive, project)
        votes = {}
        for mark in self.feedback.list(project, user, at=at):
            old = self.store.get(project, mark["assessment_id"])
            if (old["profile"] != job["profile"] or old["event_id"] == job["event_id"]
                    or old["at"].rstrip("Z") >= at.rstrip("Z") or old["assessment_id"] in held
                    or not tags.intersection(t.casefold().lstrip("#") for t in old.get("tags", []))):
                continue
            if mark["action"] in ("save", "write", "like", "published"):
                votes[old["event_id"]] = 1
            if mark["action"] == "miss" and mark["reason"] == "topic":
                votes[old["event_id"]] = -1
        return votes

    def _growth(self, project, job, changes):
        end = moment(job["cutoff"])
        held = channels.excluded(self.archive, project) | {self.own_source}

        def window(value):
            age = end - moment(value)
            if timedelta() <= age < timedelta(days=2):
                return age.days

        active = [set(), set()]
        for run in self.archive.reports(project):
            period = window(run["observed_at"])
            if (period is not None and run["source"] not in held and run["mode"] == "live"
                    and run["status"] in ("success", "empty")):
                active[period].add(run["source"])
        origins = [set(), set()]
        seen = set()
        for change in changes:
            if change["event_id"] != job["event_id"]:
                continue
            for row in change["evidence"]:
                if row["mode"] != "live" or row["source"] in held or row["source"] in seen:
                    continue
                seen.add(row["source"])
                period = window(row["observed_at"])
                if period is not None:
                    links = row["links"] or []
                    key = links[0] if len(links) == 1 and isinstance(links[0], str) else row["source_url"]
                    origins[period].add(key or row["source"])
        missing = sorted(active[1] - active[0])
        current, previous = map(len, origins)
        return dict(previous=previous, current=current, missing=missing,
                    delta=current - previous if active[1] and not missing else None)

    def card(self, project, user, assessment_id):
        """Add reader context only on authorized display, outside stored editions and prompts."""
        job = self.store.get(project, assessment_id)
        if not job or assessment_id in contaminated(self.archive, project):
            raise PermissionError("Оценка недоступна")
        cards = job.get("cards", {})
        card = cards.get("ru", next(iter(cards.values()), job["reason"]))
        if job.get("purpose") != "telegram" or "ru" not in cards:
            return card
        result = self.explain(project, user, assessment_id)
        lines = [result["reason"]]
        for post in result["examples"][:2]:
            line = f'{post["published_at"][:10]} · {post["url"]}'
            if post["relative"] is not None:
                line += (f' · {post["reactions_per_1000"]:g} реакций и {post["forwards_per_1000"]:g}'
                         f' пересылок на 1000 просмотров за {post["measured_age"]:g} ч'
                         f' · группа из {post["group_size"]} постов')
            lines.append(line)
        for marker in ("Отклик в этом выпуске не рассчитан", "Недостаточно примеров"):
            if marker in card:
                return card.replace(marker, "\n".join(lines))
        return card + "\n" + "\n".join(lines)

    def compare(self, project, user, **options):
        return compare(self, project, user, **options)

    def explain(self, project, user, assessment_id):
        job = self.store.get(project, assessment_id)
        if not job or assessment_id in contaminated(self.archive, project):
            raise PermissionError("Оценка недоступна")
        at = job["cutoff"]
        changes = self.events.timeline(project, at=at)["changes"]
        same = {e["version_id"] for c in changes if c["event_id"] == job["event_id"]
                for e in c["evidence"]}
        tags = {t.casefold().lstrip("#") for t in job.get("tags", [])}
        tags.add(job["change"]["subject"])
        tags.discard("")
        references = channels.selected(self.archive, project, "reference")
        blocked = {r[0] for r in self.archive.db.execute("SELECT source FROM grants WHERE project=?", (project,))
                   if r[0] not in references and r[0] != job["source"]}
        hits = self.search.similar(project, job["version_id"], at=at, limit=100,
                                   exclude_sources=blocked) if references else []
        similar = {row["version_id"]: row for row in hits}
        posts = _distinct(self._history(project, at), same)
        cohorts = defaultdict(list)
        for post in posts:
            cohorts[post["source"], post["period"], post["format"], post["age_hours"]].append(post)
        examples = []
        signals = defaultdict(list)
        for (_, _, kind, age), cohort in cohorts.items():
            if kind in FORMATS:
                continue
            distributions = {m: _distribution(cohort, m + "_per_1000") for m in METRICS}
            for p in cohort:
                words = {p["topic"], *re.findall(r"\w+", p["text"].casefold())}
                common = tags & words
                hit = similar.get(p["version_id"], {})
                reasons = ["Общие слова – " + ", ".join(sorted(common))] if common else []
                if hit.get("lexical"):
                    reasons.append("Совпадение текста в индексе")
                if "cosine" in hit:
                    reasons.append(f'Векторное сходство – {hit["cosine"]:.2f}')
                if not reasons:
                    continue
                ratios = []
                for metric, dist in distributions.items():
                    rate = p[metric + "_per_1000"]
                    if age and dist["count"] >= 10 and dist["median"] and rate is not None:
                        ratios.append(rate / dist["median"])
                relative = median(ratios) if len(ratios) == len(METRICS) else None
                label = "нет сравнения"
                if relative is not None:
                    label = "выше медианы" if relative > 1 else "обычный"
                    source = "own" if p["source"] == self.own_source else "references"
                    signals[source].append(relative)
                examples.append(dict(p, group_size=len(cohort), distribution=distributions,
                                     reason=". ".join(reasons),
                                     performance=label, relative=relative))
        enough = any(len(s) >= 10 for s in signals.values())
        reason = "Отклик относительно медианы своей группы" if enough else "Недостаточно сопоставимых примеров"
        if not examples:
            reason = "Нет похожих примеров"
        votes = self._preferences(project, user, job, tags)
        return dict(cutoff=at, examples=_representative(examples), owner=sum(votes.values()),
                    owner_events=votes, reason=reason, matches=len(examples),
                    growth=self._growth(project, job, changes),
                    own=median(signals["own"]) if len(signals["own"]) >= 10 else None,
                    references=median(signals["references"]) if len(signals["references"]) >= 10 else None)


def _distinct(posts, same):
    # Prefer a 24h reading. Never use two ages of the same post for a prediction.
    seen, texts = set(), set()
    for post in sorted(posts, key=lambda p: (24, 72, 168, 1, None).index(p["age_hours"])):
        key = post["source"], post["post"]
        text = " ".join(post["text"].casefold().split())
        if not text or not post["published_at"] or post["version_id"] in same or key in seen or text in texts:
            continue
        seen.add(key)
        texts.add(text)
        yield post


def _representative(examples):
    ranked = sorted(examples, key=lambda x: (x["relative"] is not None, x["relative"], x["published_at"]),
                    reverse=True)
    ordinary = [x for x in ranked if x["performance"] == "обычный"]
    if ordinary and ordinary[0] not in ranked[:5]:
        return ranked[:4] + ordinary[:1]
    return ranked[:5]


def main():
    import argparse
    import json
    from pathlib import Path
    from .archive import Archive
    from .source_value import source_value

    parser = argparse.ArgumentParser(description="Сравнить подборки и вклад источников без сети")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--own-source")
    parser.add_argument("--at", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("groups")
    compare = commands.add_parser("compare")
    compare.add_argument("--start", required=True)
    compare.add_argument("--profile", required=True)
    compare.add_argument("--limit", type=int, default=5)
    compare.add_argument("--shown", type=Path)
    source = commands.add_parser("source")
    source.add_argument("source")
    source.add_argument("--start", required=True)
    source.add_argument("--cost-per-run", type=int)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Архив не найден")
    try:
        with Archive(args.db) as archive:
            audience = Audience(archive, args.own_source)
            if args.command == "groups":
                result = audience.groups(args.project, at=args.at)
            elif args.command == "compare":
                shown = json.loads(args.shown.read_text()) if args.shown else []
                if not isinstance(shown, list) or not all(isinstance(s, str) for s in shown):
                    parser.error("Нужен список ID показанных оценок")
                result = audience.compare(args.project, args.user, start=args.start, at=args.at,
                                          profile=args.profile, limit=args.limit, shown=shown)
            else:
                result = source_value(archive, args.project, args.user, source=args.source, start=args.start,
                                      at=args.at, own_source=args.own_source, cost_per_run=args.cost_per_run)
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, PermissionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
