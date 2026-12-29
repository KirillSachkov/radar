"""Access-scoped editorial queue. Only a pending snapshot can be replaced."""
import json
from pathlib import Path

from .archive import encode, utc
from .channels import excluded


class Assessments:
    def __init__(self, archive):
        self.archive = archive
        self.db = archive.db
        self.db.executescript(Path(__file__).with_name("models.sql").read_text())
        self.db.executescript(Path(__file__).with_suffix(".sql").read_text())

    def _read(self, snapshot):
        job = json.loads(snapshot)
        for position, group in enumerate(job.get("horizon_groups", [])):
            if group["decision"] != "split" or "observation_ids" in group:
                continue
            held = excluded(self.archive, job["project"], role="news")
            rows = self.db.execute("""
                SELECT observation,changes,source FROM assessment_splits
                WHERE assessment_id=? AND position=? ORDER BY rowid""", (job["assessment_id"], position))
            visible = [(oid, json.loads(ids)) for oid, ids, source in rows if source not in held]
            group.update(observation_ids=[oid for oid, _ in visible],
                         change_ids=list(dict.fromkeys(key for _, ids in visible for key in ids)))
        return job

    def list(self, project, *, at):
        return [self._read(row[0]) for row in self.db.execute("""
            SELECT snapshot FROM assessments WHERE project=? AND at<=? ORDER BY at,rowid
            """, (project, utc(at).rstrip("Z")))]

    def get(self, project, assessment_id):
        row = self.db.execute("SELECT snapshot FROM assessments WHERE project=? AND assessment_id=?",
                              (project, assessment_id)).fetchone()
        return self._read(row[0]) if row else None

    def track(self, job):
        key = job["assessment_id"]
        scope = (job["project"], job["revision"], job["change_id"], job["mode"])
        at = job["at"].rstrip("Z")
        old = self.db.execute("SELECT status,snapshot FROM assessments WHERE assessment_id=?", (key,)).fetchone()
        if old and old["status"] in ("pending", "superseded"):
            previous = json.loads(old["snapshot"])
            if max(previous["cutoff"].rstrip("Z"), previous.get("superseded_at", "").rstrip("Z")) > at:
                return None
            if old["status"] == "superseded":
                # A replay can choose this key again after the primary was withdrawn.
                # Never turn an earlier historical view into a live retry.
                if previous["reason"] != "new_evidence" or self.db.execute("""
                    SELECT 1 FROM assessments WHERE project=? AND revision=?
                    AND json_extract(snapshot,'$.change_id')=? AND json_extract(snapshot,'$.mode')=?
                    AND at>? LIMIT 1""", (*scope, at)).fetchone():
                    return None
                self.db.execute("""
                    UPDATE assessments SET status='pending',
                        snapshot=json_set(snapshot,'$.status','pending','$.reason','queued')
                    WHERE assessment_id=?""", (key,))
        self.db.execute("""
            UPDATE assessments SET status='superseded',
                snapshot=json_set(snapshot,'$.status','superseded','$.reason','new_evidence','$.superseded_at',?)
            WHERE project=? AND revision=? AND json_extract(snapshot,'$.change_id')=?
                AND json_extract(snapshot,'$.mode')=? AND assessment_id<>? AND status='pending' AND at<=?
            """, (job["at"], *scope, key, at))
        if old:
            if old["status"] not in ("pending", "superseded"):
                return None
            if "superseded_at" in previous:
                job["superseded_at"] = previous["superseded_at"]
            job.update(cutoff=previous["cutoff"], calls=previous["calls"], retries=previous.get("retries", {}))
            if previous["reason"] in ("invalid_analysis", "invalid_artifact", "invalid_groups"):
                stage = previous["stage"]
                job["retries"][stage] = job["retries"].get(stage, 0) + 1
            job.update(status="pending", stage="queue", reason="queued", score=None)
            self.depend(job, [e["version_id"] for e in job["change"]["evidence"]])
            return job
        job.update(status="pending", stage="queue", cutoff=job["at"], reason="queued", score=None)
        self.db.execute("INSERT INTO assessments VALUES (?,?,?,?,?,?)",
                        (key, job["project"], job["revision"], job["at"].rstrip("Z"), "pending", encode(job)))
        self.depend(job, [e["version_id"] for e in job["change"]["evidence"]])
        return job

    def depend(self, job, versions):
        self.db.executemany("""
            INSERT OR IGNORE INTO assessment_inputs
            SELECT ?,?,p.source,v.id FROM versions v JOIN publications p ON p.id=v.publication_id
            WHERE v.id=?""", [(job["assessment_id"], job["project"], v) for v in versions])

    def save(self, job, by_observation=None):
        job["cost"] = sum(call.get("cost", 0) for call in job["calls"])
        snapshot = job.copy()
        members = []
        if "horizon_groups" in job:
            groups = snapshot["horizon_groups"] = job["horizon_groups"].copy()
            for position, group in enumerate(groups):
                if group["decision"] == "split":
                    groups[position] = {"decision": "split"}
                    members.extend((job["assessment_id"], position, encode(by_observation[i]), job["project"], i)
                                   for i in group["observation_ids"])
        saved = self.db.execute("""
            UPDATE assessments SET status=?,at=?,snapshot=?
            WHERE assessment_id=? AND status='pending'""",
            (job["status"], job["at"].rstrip("Z"), encode(snapshot), job["assessment_id"])).rowcount
        if saved:
            self.db.execute("DELETE FROM assessment_splits WHERE assessment_id=?", (job["assessment_id"],))
            self.db.executemany("""
                INSERT INTO assessment_splits
                SELECT ?,?,g.project,b.source,o.id,? FROM observations o JOIN batches b ON b.id=o.batch_id
                JOIN grants g ON g.source=b.source AND g.project=?
                WHERE o.id=?""", members)
        return saved

    def editions(self, project, *, at):
        return [json.loads(row[0]) for row in self.db.execute("""
            SELECT snapshot FROM editions WHERE project=? AND at<=? ORDER BY at,rowid
            """, (project, utc(at).rstrip("Z")))]

    def publish_preview(self, edition):
        key = edition["edition_id"]
        self.db.execute("INSERT INTO editions VALUES (?,?,?,?)",
                        (key, edition["project"], edition["at"].rstrip("Z"), encode(edition)))
        self.db.executemany("INSERT INTO edition_inputs VALUES (?,?)",
                            [(key, a) for a in edition["assessment_ids"]])

    def history(self, job):
        return [json.loads(row[0]) for row in self.db.execute("""
            SELECT snapshot FROM editions WHERE project=? AND at<?
            ORDER BY at DESC LIMIT 100""", (job["project"], job["cutoff"][:10]))]

    def edition_versions(self, project, ids):
        return {r[0]: r[1] for edition in ids for r in self.db.execute("""
            SELECT DISTINCT version,source FROM assessment_inputs JOIN edition_inputs USING(assessment_id)
            WHERE project=? AND edition_id=?""", (project, edition))}
