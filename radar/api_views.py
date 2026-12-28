"""Saved decisions and authorized evidence at a single SQLite read snapshot."""
from collections import defaultdict
from datetime import datetime, timezone
from statistics import median

from .archive import utc
from .channels import excluded
from .comparison import contaminated
from .events import moment
from .scheduler import Scheduler


def select(row, fields):
    return {k: row[k] for k in fields.split() if k in row}


def decision(job, deliveries):
    # Exclude provider addresses, cache keys, internal prompts and tool traces.
    item = select(job, "assessment_id change_id event_id revision profile at cutoff mode status stage "
                       "reason urgent score source source_url version_id purpose tags summary fact cards "
                       "artifacts incomplete tool_url cost merged_into limits change horizon_groups")
    item["delivery"] = deliveries.get(job["assessment_id"])
    item["calls"] = [select(call, "stage status model cached tokens cost") for call in job["calls"]]
    return item


class View:
    def __init__(self, audience, user, args, at):
        self.audience = audience
        self.meta = {}
        self.archive = audience.archive
        self.project = args["project"]
        self.user = user
        self.at = at
        self.args = args
        self.start = moment(args["start"]) if "start" in args else None
        self.topic = args.get("topic", "").casefold()
        held = contaminated(self.archive, self.project)
        self.deliveries = self._deliveries()
        self.jobs = {}
        self.by_change = defaultdict(list)
        for job in audience.store.list(self.project, at=at):
            if (job["assessment_id"] in held or args.get("profile", job["profile"]) != job["profile"]
                    or args.get("assessment_id", job["assessment_id"]) != job["assessment_id"]):
                continue
            self.jobs[job["assessment_id"]] = job
        grants = {r[0] for r in self.archive.db.execute("SELECT source FROM grants WHERE project=?",
                                                        (self.project,))}
        self.sources = grants - excluded(self.archive, self.project)
        if "source" in args:
            self.sources.intersection_update([args["source"]])
        self.health = health(self.archive, self.project, self.sources, self.start, at)
        self.incomplete = any(row["incomplete"] for row in self.health)

    def _deliveries(self):
        db = self.archive.db
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_delivery'").fetchone():
            return {}
        rows = db.execute("""
            SELECT assessment_id,status,attempted FROM bot_delivery d JOIN bot_cards c ON d.id=c.delivery
            WHERE project=? AND CAST(recipient AS TEXT)=? AND queued<=? AND (attempted IS NULL OR attempted<=?)
            """, (self.project, self.user, moment(self.at).timestamp(), moment(self.at).timestamp()))
        return {key: dict(status=status, attempted_at=utc(datetime.fromtimestamp(stamp, timezone.utc).isoformat())
                          if stamp is not None else None) for key, status, stamp in rows}

    def matches(self, change, date, jobs, check_source=True):
        if self.start and moment(date) < self.start:
            return False
        if check_source and "source" in self.args and not any(
                e["source"] == self.args["source"] for e in change["evidence"]):
            return False
        if ("profile" in self.args or "assessment_id" in self.args) and not jobs:
            return False
        terms = [change["summary"], *(tag for j in jobs for tag in j.get("tags", []))]
        return any(self.topic in term.casefold() for term in terms)

    def rows(self, operation):
        if operation == "list_feedback":
            feedback = self.audience.feedback
            self.meta["learning"] = feedback.learning(self.project, self.user, at=self.at)
            marks = []
            for mark in feedback.list(self.project, self.user, at=self.at):
                job = self.jobs.get(mark["assessment_id"])
                if job and self.matches(job["change"], mark["at"], [job]):
                    marks.append(dict(mark, source_url=job["source_url"], event_id=job["event_id"],
                                      revision=job["revision"], profile=job["profile"]))
            return marks
        if operation == "source_health":
            return self.health
        if operation in ("list_ideas", "list_editions"):
            jobs = {key: decision(j, self.deliveries) for key, j in self.jobs.items() if j["status"] == "selected"
                    and self.matches(j["change"], j["at"], [j])}
            if operation == "list_ideas":
                return [j for j in reversed(jobs.values()) if j.get("purpose") == "telegram"]
            rows = []
            for edition in reversed(self.audience.store.editions(self.project, at=self.at)):
                visible = [jobs[key] for key in edition["assessment_ids"] if key in jobs]
                if visible:
                    rows.append(dict(select(edition, "edition_id revision at mode"), assessments=visible))
            return rows

        report = self.audience.events.timeline(self.project, at=self.at)
        self.incomplete |= bool(report["skipped"])
        # A merge may remove a change ID. Preserve the decision exactly as it was
        # and associate it with the current owner of its primary evidence.
        owners = {e["fact_id"]: c["change_id"] for c in report["changes"] for e in c["evidence"]}
        for job in self.jobs.values():
            primary = next(e for e in job["change"]["evidence"] if e["version_id"] == job["version_id"])
            self.by_change[owners.get(primary["fact_id"], job["change_id"])].append(job)
        rows = []
        if operation == "compare_sources":
            # Keep competing evidence until after first-observation times are compared.
            changes = [c for c in report["changes"] if self.matches(
                c, c["first_seen_at"], self.by_change[c["change_id"]], check_source=False)]
            return compare(changes, self.sources)
        for change in report["changes"]:
            jobs = self.by_change[change["change_id"]]
            if not self.matches(change, change["first_seen_at"], jobs):
                continue
            if operation == "explain_event":
                if ("event_id" in self.args and self.args["event_id"] != change["event_id"]
                        and not any(j["event_id"] == self.args["event_id"] for j in jobs)):
                    continue
                facts = {e["fact_id"] for e in change["evidence"]}
                edits = [edit for edit in report["history"] if facts & {edit["subject_fact"], edit["target_fact"]}]
                rows.append(dict(change, history=edits, assessments=[decision(j, self.deliveries) for j in jobs],
                                 disagreement=change["action"] in ("denial", "correction")))
            else:
                rows.append(dict(change, assessment_ids=[j["assessment_id"] for j in jobs]))
        return rows

    def page(self, operation, rows):
        # Reader comparisons replay earlier observations. Only compute them for this page.
        for row in rows:
            for job in ([row] if operation == "list_ideas" else row.get("assessments", [])):
                if job.get("purpose") == "telegram":
                    job["audience"] = self.audience.explain(self.project, self.user, job["assessment_id"])
                if job["status"] == "pending" or any(job.get("incomplete", {}).values()):
                    self.incomplete = True
        return rows


def health(archive, project, sources, start, at):
    targets = defaultdict(list)
    if archive.db.execute("SELECT 1 FROM sqlite_master WHERE name='collection_states'").fetchone():
        for target in Scheduler(archive).health(project, as_of=moment(at).timestamp()):
            last = target["last_attempt"]
            if start is None or last and moment(last) >= start:
                targets[target["source"]].append(target)
    attempts = defaultdict(list)
    for run in archive.reports(project):
        stamp = moment(run["observed_at"])
        if run["source"] not in sources or stamp > moment(at) or start and stamp < start:
            continue
        attempts[run["source"]].append(select(run, "mode start end observed_at adapter_revision status "
                                                    "attempt limitation received accepted unchanged rejected"))
    result = []
    for source in sorted(sources):
        rows = sorted(attempts[source], key=lambda r: moment(r["observed_at"]))
        good = [r for r in rows if r["status"] in ("success", "empty")]
        last = good[-1]["observed_at"] if good else None
        lag = (moment(at) - moment(last)).total_seconds() if last else None
        # A failed attempt can later be covered by an overlapping successful retry.
        windows = sorted((moment(r["start"]), moment(r["end"])) for r in good
                         if r["start"] and r["end"] and r["mode"] == "live")
        unknown = []
        edge = start or (windows[0][0] if windows else None)
        for left, right in windows:
            if edge < left:
                unknown.append([utc(edge.isoformat()), utc(min(left, moment(at)).isoformat())])
            edge = max(edge, right)
        if edge and edge < moment(at):
            unknown.append([utc(edge.isoformat()), at])
        failed = any(t["stopped"] or t["paused"] or t["warning"] or t["status"] not in ("empty", "success")
                     for t in targets[source])
        result.append(dict(source=source, last_success=last, lag_seconds=lag, attempts=rows, unknown=unknown,
                           targets=targets[source], incomplete=failed or not rows or bool(unknown) or len(good) < len(rows)
                           or any(r["rejected"] or r.get("limitation") for r in rows)))
    return result


def compare(changes, sources):
    """First live observation per source, one sample per change, with a common denominator."""
    examples = defaultdict(list)
    total = 0
    for change in changes:
        first = {}
        for evidence in change["evidence"]:
            if evidence["mode"] == "live":
                first.setdefault(evidence["source"], evidence)
        if not first:
            continue
        total += 1
        for source, row in first.items():
            if source not in sources:
                continue
            other = next((e for key, e in first.items() if key != source), None)
            lead = (moment(other["observed_at"]) - moment(row["observed_at"])).total_seconds() if other else None
            examples[source].append(dict(change_id=change["change_id"], url=row["source_url"],
                                         observed_at=row["observed_at"], lead_seconds=lead,
                                         alternative=other["source_url"] if other else None))
    result = []
    for source in sorted(sources):
        rows = examples[source]
        delays = [r["lead_seconds"] for r in rows if r["lead_seconds"] is not None]
        result.append(dict(source=source, changes=len(rows), sample_size=total, unique=len(rows)-len(delays),
                           coverage=len(rows)/total if total else None, overlap=len(delays),
                           median_lead_seconds=median(delays) if len(delays) >= 10 else None,
                           examples=rows[:5]))
    return result
