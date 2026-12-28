"""Access-scoped editorial queue. Only a pending snapshot can be replaced."""
import json
from pathlib import Path

from .archive import encode, utc


class Assessments:
    def __init__(self, archive):
        self.db = archive.db
        self.db.executescript(Path(__file__).with_name("models.sql").read_text())
        self.db.executescript(Path(__file__).with_suffix(".sql").read_text())

    def list(self, project, *, at):
        return [json.loads(row[0]) for row in self.db.execute("""
            SELECT snapshot FROM assessments WHERE project=? AND at<=? ORDER BY at,rowid
            """, (project, utc(at).rstrip("Z")))]

    def get(self, project, assessment_id):
        row = self.db.execute("SELECT snapshot FROM assessments WHERE project=? AND assessment_id=?",
                              (project, assessment_id)).fetchone()
        return json.loads(row[0]) if row else None

    def track(self, job):
        key = job["assessment_id"]
        self.db.execute("""
            UPDATE assessments SET status='superseded',
                snapshot=json_set(snapshot,'$.status','superseded','$.reason','new_evidence')
            WHERE project=? AND revision=? AND json_extract(snapshot,'$.change_id')=?
                AND json_extract(snapshot,'$.mode')=? AND assessment_id<>? AND status='pending' AND at<=?
            """, (job["project"], job["revision"], job["change_id"], job["mode"], key, job["at"].rstrip("Z")))
        old = self.db.execute("SELECT status,snapshot FROM assessments WHERE assessment_id=?", (key,)).fetchone()
        if old:
            if old["status"] != "pending":
                return None
            previous = json.loads(old["snapshot"])
            if previous["cutoff"].rstrip("Z") > job["at"].rstrip("Z"):
                return None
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

    def save(self, job):
        job["cost"] = sum(call.get("cost", 0) for call in job["calls"])
        return self.db.execute("""
            UPDATE assessments SET status=?,at=?,snapshot=?
            WHERE assessment_id=? AND status='pending'""",
            (job["status"], job["at"].rstrip("Z"), encode(job), job["assessment_id"])).rowcount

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
