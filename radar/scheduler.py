"""One durable collection job per (source, mode). Times on disk are Unix seconds."""
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import re
import time
from uuid import uuid4

from .archive import LIMITATIONS, incompatible


def iso(seconds):
    if seconds is not None:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def retry_at(value, now, attempt):
    # Retry-After can be a number of seconds or an HTTP date.
    text = str(value).strip()
    if text.isascii() and text.isdecimal() and len(text) <= 10:
        return now + max(1, int(text))
    try:
        date = parsedate_to_datetime(text)
        if date.tzinfo:
            return max(now + 1, int(date.timestamp()))
    except (ValueError, TypeError, OverflowError):
        pass
    return now + min(3600, 10 * 2 ** min(9, attempt - 1))


@dataclass(frozen=True)
class Job:
    source: str
    mode: str
    run: str
    start: str
    end: str
    cursor: object
    attempt: int
    observed_at: str


class LeaseLost(Exception):
    pass


class Scheduler:
    def __init__(self, archive, *, clock=time.time, targets=None, brief=False):
        self.archive = archive
        self.db = archive.db
        self.clock = clock
        self.targets = targets
        self.brief = brief      # keep only the changes of a state: sources are read every minute
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS collection_jobs (
                source TEXT, mode TEXT, interval INTEGER, overlap INTEGER, due INTEGER,
                last_attempt INTEGER, last_start INTEGER, last_end INTEGER, last_run TEXT,
                active TEXT, lease_until INTEGER, attempts INTEGER, attempt INTEGER DEFAULT 0, retry_at INTEGER,
                first_start INTEGER, until INTEGER, limitation TEXT, recovered_at INTEGER, paused INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending', stopped INTEGER DEFAULT 0, PRIMARY KEY(source,mode)
            )""")

        self.db.execute("""
            CREATE TABLE IF NOT EXISTS collection_states(
                source TEXT, mode TEXT, stamp INTEGER, state TEXT NOT NULL,
                PRIMARY KEY(source,mode,stamp)
            )""")

    def _record(self, source, mode):
        row = self.db.execute("SELECT * FROM collection_jobs WHERE source=? AND mode=?",
                              (source, mode)).fetchone()
        if self.brief:
            def kind(state):
                return "empty" if state["status"] == "success" else state["status"], *(
                    state[key] for key in ("limitation", "paused", "stopped", "interval"))

            last = self.db.execute("""SELECT stamp,state FROM collection_states WHERE source=? AND mode=?
                                      ORDER BY stamp DESC LIMIT 2""", (source, mode)).fetchall()
            # The first row of a state tells when it began, the last one is the present.
            if len(last) == 2 and all(kind(json.loads(old["state"])) == kind(row) for old in last):
                self.db.execute("DELETE FROM collection_states WHERE source=? AND mode=? AND stamp=?",
                                (source, mode, last[0]["stamp"]))
        self.db.execute("INSERT OR REPLACE INTO collection_states VALUES (?,?,?,?)",
                        (source, mode, int(self.clock()), json.dumps(dict(row))))

    def schedule(self, source, *, interval=600, overlap=0, attempts=3,
                 mode="live", start=None, until=None):
        now = int(self.clock())
        if mode == "archive":
            if type(start) is not int or type(until) is not int or not start < until <= now:
                raise ValueError("Нужны границы доступной истории")
        elif mode != "live" or until is not None or start is not None:
            raise ValueError("Неизвестный режим или неверные границы")
        if not isinstance(source, str) or not re.fullmatch(r"[\w.:-]{1,128}", source):
            raise ValueError("Нужен безопасный идентификатор цели")
        if any(type(n) is not int or n < minimum for n, minimum in
                             [(interval, 1), (overlap, 0), (attempts, 1)]):
            raise ValueError("Неверные параметры расписания")
        with self.db:
            changed = self.db.execute("""
                INSERT INTO collection_jobs(source,mode,interval,overlap,due,attempts,first_start,until)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(source,mode) DO UPDATE SET
                    interval=excluded.interval, overlap=excluded.overlap, attempts=excluded.attempts,
                    until=excluded.until, due=CASE WHEN excluded.mode='live' AND last_end IS NOT NULL
                        THEN last_end+excluded.interval ELSE due END
                    WHERE excluded.mode='live' OR
                        (excluded.first_start=first_start AND excluded.until>=until)""",
                (source, mode, interval, overlap, now, attempts, start, until))
            if not changed.rowcount:
                raise ValueError("Можно только продлить существующую дозагрузку")

            self._record(source, mode)

    def pause(self, source, mode="live"):
        with self.db:
            changed = self.db.execute("""
                UPDATE collection_jobs SET paused=1 WHERE source=? AND mode=?""",
                (source, mode)).rowcount
            if changed:
                self._record(source, mode)
            return changed

    def resume(self, source, mode="live"):
        with self.db:
            changed = self.db.execute("""
                UPDATE collection_jobs SET paused=0 WHERE source=? AND mode=?""",
                (source, mode)).rowcount
            if changed:
                self._record(source, mode)
            return changed

    def retry(self, source, mode="live"):
        with self.db:
            changed = self.db.execute("""
                UPDATE collection_jobs SET stopped=0,attempt=0
                WHERE source=? AND mode=? AND stopped=1""", (source, mode)).rowcount
            if changed:
                self._record(source, mode)
            return changed

    def claim(self, *, lease=180, mode=None):
        now = int(self.clock())
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            selector = ""
            values = [now, now, mode, mode]
            if self.targets is not None:
                if not self.targets:
                    return None
                pairs = ",".join("(?,?)" for _ in self.targets)
                selector = f"AND (source,mode) IN ({pairs})"
                for key in self.targets:
                    values.extend(key)
            row = self.db.execute(f"""
                SELECT * FROM collection_jobs WHERE COALESCE(retry_at,due)<=?
                    AND (active IS NULL OR lease_until<=?) AND stopped=0 AND paused=0
                    AND (until IS NULL OR last_end IS NULL OR last_end<until)
                    AND (? IS NULL OR mode=?) {selector}
                ORDER BY mode='live' DESC, COALESCE(retry_at,due), source LIMIT 1""",
                values).fetchone()
            if row is None:
                return None
            source, mode = row["source"], row["mode"]
            run = uuid4().hex
            self.db.execute("""
                UPDATE collection_jobs SET last_attempt=?, active=?, lease_until=?,
                    attempt=attempt+(active IS NULL)
                WHERE source=? AND mode=?""", (now, run, now + lease, source, mode))
            self._record(source, mode)
            start = row["last_end"]
            if mode == "archive":
                boundary = row["first_start"] if start is None else start
                end = min(boundary + row["interval"], row["until"])
                start = max(row["first_start"], boundary - row["overlap"])
            else:
                end = now
                start = (row["due"] - row["interval"] if start is None else start) - row["overlap"]
            return Job(source, mode, run, iso(start), iso(end),
                       self.archive.cursor(source, mode), row["attempt"] + (row["active"] is None), iso(now))

    def _fail(self, job, status, delay=None, limitation=None):
        if limitation not in LIMITATIONS:
            limitation = None
        retry = retry_at(delay, int(self.clock()), job.attempt)
        with self.db:
            self.db.execute("""
                UPDATE collection_jobs SET active=NULL, lease_until=NULL, status=?, retry_at=?, last_run=?,
                    limitation=?, stopped=attempt>=attempts WHERE active=? AND lease_until>?""",
                (status, retry, job.run, limitation, job.run, int(self.clock())))
            self._record(job.source, job.mode)
        return {"source": job.source, "mode": job.mode, "status": status}

    def complete(self, job, packet):
        if not self.db.execute("""
                SELECT 1 FROM collection_jobs WHERE source=? AND mode=? AND active=? AND lease_until>?
                """, (job.source, job.mode, job.run, int(self.clock()))).fetchone():
            return {"status": "lease_lost"}
        if incompatible(packet) and packet.get("source", job.source) == job.source:
            report = self.archive.ingest(dict(packet, source=job.source))
            return self._fail(job, report["status"], limitation=report["reason"])
        if (any(packet.get(k) != getattr(job, k) for k in ("source", "mode", "run"))
                or "next_cursor" not in packet):
            return self._fail(job, "invalid_packet")
        status = packet.get("status", "success" if packet.get("items") else "empty")
        if status not in {"success", "empty", "failure", "partial_failure", "blocked"}:
            return self._fail(job, "invalid_status")
        http = packet.get("http_status")
        if type(http) is int and http >= 400 and status in {"success", "empty"}:
            status = "partial_failure" if packet.get("items") else "blocked"
            packet = {**packet, "status": status}
        start, end = [int(datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp())
                      for t in (job.start, job.end)]

        def advance():
            # Same transaction as the observations and cursor.
            result = self.db.execute("""
                UPDATE collection_jobs SET active=NULL, lease_until=NULL, last_start=?, last_end=?,
                    last_run=?, due=CASE WHEN mode='archive' THEN ? ELSE ?+interval END,
                    recovered_at=CASE WHEN mode='live' AND
                        ? >= due + (2 + (last_end IS NULL))*interval THEN ? ELSE recovered_at END,
                    attempt=0, retry_at=NULL, limitation=NULL, status=?
                    WHERE active=? AND lease_until>?""",
                (start, end, job.run, int(self.clock()), end, end, end, status, job.run, int(self.clock())))
            if not result.rowcount:
                raise LeaseLost
            self._record(job.source, job.mode)

        try:
            report = self.archive.ingest(
                {**packet, "start": job.start, "end": job.end, "attempt": job.attempt},
                before_cursor=advance)
        except LeaseLost:
            return {"status": "lease_lost"}

        if report["status"] not in {"success", "empty"}:
            return self._fail(job, report["status"], packet.get("retry_after"),
                              report.get("reason", packet.get("limitation")))
        return {"source": job.source, "mode": job.mode, "status": report["status"]}

    def step(self, fetch, *, mode=None):
        job = self.claim(mode=mode)
        if job:
            try:
                packet = fetch(job)
            except Exception:
                # The adapter's exception can contain URLs, credentials or message text.
                return self._fail(job, "adapter_error")
            try:
                return self.complete(job, packet)
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                return self._fail(job, "invalid_packet")

    def health(self, project=None, *, as_of=None):
        if as_of is not None:
            rows = self.db.execute("""
                SELECT c.state,b.report FROM collection_states c LEFT JOIN batches b
                ON b.source=c.source AND b.mode=c.mode AND b.run=json_extract(c.state,'$.last_run')
                JOIN grants g ON g.source=c.source AND g.project=?
                WHERE c.stamp=(SELECT max(stamp) FROM collection_states h
                                WHERE h.source=c.source AND h.mode=c.mode AND h.stamp<=?)
                ORDER BY c.source,c.mode""", (project, as_of))
            return self._health((dict(json.loads(state), report=report) for state, report in rows), int(as_of))
        rows = self.db.execute("""
            SELECT j.*, b.report FROM collection_jobs j LEFT JOIN batches b
            ON b.source=j.source AND b.mode=j.mode AND b.run=j.last_run
            WHERE ? IS NULL OR EXISTS (
                SELECT 1 FROM grants g WHERE g.project=? AND g.source=j.source
            ) ORDER BY j.source, j.mode""", (project, project))
        return self._health(rows, int(self.clock()))

    @staticmethod
    def _health(rows, now):
        result = []
        for row in rows:
            report = json.loads(row["report"] or "{}")
            finished = row["mode"] == "archive" and row["last_end"] == row["until"]
            waiting = not (finished or row["paused"] or row["stopped"])
            since = row["last_end"] if row["last_end"] is not None else row["due"]
            lag = max(0, now - since) if row["mode"] == "live" else 0
            missed = lag // row["interval"]
            result.append({
                "missed": missed, "lag": lag, "warning": missed >= 3 and not row["paused"],
                "gap_since": iso(since) if missed else None, "recovered_at": iso(row["recovered_at"]),
                "queue_age": max(0, now - row["due"]) if not finished else 0,
                "lease_until": iso(row["lease_until"]), "retry_at": iso(row["retry_at"]),
                "limitation": row["limitation"], "attempt_limit": row["attempts"],
                "finished": finished, "paused": bool(row["paused"]),
                "source": row["source"], "mode": row["mode"],
                "last_attempt": iso(row["last_attempt"]), "last_start": iso(row["last_start"]),
                "last_end": iso(row["last_end"]),
                "next_at": iso(row["retry_at"] or row["due"]) if waiting else None,
                "attempt": row["attempt"], "stopped": bool(row["stopped"]), "status": row["status"],
                "http_status": report.get("http_status") if type(report.get("http_status")) is int else None,
                "received": report.get("received"), "accepted": report.get("accepted"),
            })
        return result
