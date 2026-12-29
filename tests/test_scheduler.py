import json
from pathlib import Path
import tempfile
import unittest

from radar import Archive
from radar.scheduler import Scheduler


def packet(job, **options):
    return {"schema": 1, "source": job.source, "mode": job.mode, "run": job.run,
            "adapter_revision": "fixed:1", "items": [{"external_id": "42"}],
            "observed_at": job.end, "next_cursor": job.end, **options}


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "radar.db"
        self.now = 600
        self.archive = self.open()
        self.scheduler = Scheduler(self.archive, clock=lambda: self.now)

    def open(self):
        archive = Archive(self.path)
        self.addCleanup(archive.db.close)
        return archive

    def test_new_schema_quarantined_before_cursor_validation(self):
        self.archive.grant("news", "rss")
        self.scheduler.schedule("rss")
        job = self.scheduler.claim()
        opaque = dict(schema=2, source="rss", mode=job.mode, run=job.run, data=["new format"])
        self.assertEqual(self.scheduler.complete(job, opaque)["status"], "quarantine")
        self.assertEqual(self.archive.quarantine("news"), [opaque])
        self.assertIsNone(self.archive.cursor("rss"))

    def test_independent_schedules_overlapping_last_success_with_access_control(self):
        self.archive.grant("news", "rss:a")
        self.scheduler.schedule("rss:a", interval=120, overlap=30)
        self.scheduler.schedule("rss:b", interval=300)
        self.scheduler.step(packet)
        self.scheduler.step(packet)
        self.now = 720
        job = self.scheduler.claim()
        self.assertEqual((job.source, job.start, job.end, job.cursor),
                         ("rss:a", "1970-01-01T00:09:30Z", "1970-01-01T00:12:00Z",
                          "1970-01-01T00:10:00Z"))
        self.scheduler.complete(job, packet(job))
        self.assertIsNone(self.scheduler.claim())
        target, = self.scheduler.health("news")
        self.assertEqual((target["last_attempt"], target["last_end"]), (job.end, job.end))
        self.assertEqual((target["received"], target["accepted"]), (1, 0))
        self.assertEqual(self.scheduler.health("other"), [])

    def test_retry_after_survives_restart_limits_attempts_and_keeps_other_target_running(self):
        self.scheduler.schedule("a", interval=60, attempts=2)
        self.scheduler.schedule("b", interval=60)
        self.scheduler.step(packet)
        self.scheduler.step(packet)
        self.now += 60
        self.scheduler.step(lambda job: packet(job, status="blocked", items=[],
                                               http_status=429, retry_after="120"))
        other = self.scheduler.step(packet)
        self.assertEqual(other["source"], "b")
        self.assertEqual(self.archive.cursor("a"), "1970-01-01T00:10:00Z")
        a, b = self.scheduler.health()
        self.assertEqual((a["status"], a["next_at"], a["http_status"]),
                         ("blocked", "1970-01-01T00:13:00Z", 429))
        resumed = Scheduler(self.open(), clock=lambda: self.now)
        self.now = 779
        self.assertEqual(resumed.step(packet)["source"], "b")
        self.assertIsNone(resumed.claim())
        self.now = 780
        resumed.step(lambda job: packet(job, status="failure", items=[],
                                        retry_after="Thu, 01 Jan 1970 00:14:00 GMT"))
        failed = resumed.health()[0]
        self.assertEqual((failed["attempt"], failed["stopped"]), (2, True))
        resumed.retry("a")
        self.assertIsNone(resumed.claim())
        self.now = 840
        self.assertEqual(resumed.step(packet)["source"], "b")
        job = resumed.claim()
        self.assertEqual((job.start, job.end, job.attempt),
                         ("1970-01-01T00:10:00Z", "1970-01-01T00:14:00Z", 1))

    def test_failed_adapter_without_diagnostic_leak_or_false_success(self):
        def fail(job):
            raise OSError("private-key")

        self.scheduler.schedule("a", attempts=1)
        self.scheduler.schedule("b", attempts=1)
        self.scheduler.step(fail)
        self.scheduler.step(lambda job: packet(job, source="other", status="private-key"))
        for target in self.scheduler.health():
            self.assertTrue(target["stopped"])
            self.assertIsNone(target["last_end"])
            self.assertNotIn("private-key", json.dumps(target))
        self.assertIsNone(self.archive.cursor("other"))

    def test_expired_worker_cannot_write_after_recovery(self):
        self.archive.grant("news", "a")
        self.scheduler.schedule("a", interval=60, attempts=1)
        old = self.scheduler.claim(lease=10)
        other = Scheduler(self.open(), clock=lambda: self.now)
        self.now += 9
        self.assertIsNone(other.claim())
        self.now += 1
        new = other.claim()
        self.assertEqual((new.start, new.cursor), (old.start, old.cursor))
        other.complete(new, packet(new))
        late = self.scheduler.complete(old, packet(old))
        self.assertEqual(late["status"], "lease_lost")
        self.assertEqual(self.archive.cursor("a"), new.end)
        self.assertEqual(len(self.archive.observations("news")), 1)

    def test_live_first_and_bounded_history_resumes_at_acknowledged_boundary(self):
        self.archive.grant("news", "a")
        self.scheduler.schedule("a", interval=60, mode="archive", start=100, until=210)
        self.scheduler.schedule("a", interval=120)
        self.assertEqual(self.scheduler.step(packet)["mode"], "live")
        self.assertEqual(self.scheduler.step(packet)["mode"], "archive")
        self.scheduler.pause("a", mode="archive")
        reopened = Scheduler(self.open(), clock=lambda: self.now)
        self.assertIsNone(reopened.claim())
        reopened.resume("a", mode="archive")
        job = reopened.claim()
        self.assertEqual((job.start, job.end, job.cursor),
                         ("1970-01-01T00:02:40Z", "1970-01-01T00:03:30Z", job.start))
        reopened.complete(job, packet(job))
        self.assertIsNone(reopened.claim())
        self.assertEqual(self.archive.cursor("a"), "1970-01-01T00:10:00Z")
        history, live = reopened.health()
        self.assertTrue(history["finished"])
        self.assertEqual([o["mode"] for o in self.archive.observations("news")],
                         ["live", "archive", "archive"])

    def test_warning_after_three_missed_intervals_and_recovery(self):
        self.scheduler.schedule("a", interval=60, overlap=10)
        self.scheduler.step(packet)
        self.now = 779
        self.assertFalse(self.scheduler.health()[0]["warning"])
        self.now += 1
        status, = self.scheduler.health()
        self.assertTrue(status["warning"])
        self.assertEqual((status["missed"], status["queue_age"]), (3, 120))
        self.assertEqual(status["gap_since"], "1970-01-01T00:10:00Z")
        self.scheduler.step(packet)
        status, = self.scheduler.health()
        self.assertFalse(status["warning"])
        self.assertEqual(status["last_start"], "1970-01-01T00:09:50Z")
        self.assertEqual(status["recovered_at"], "1970-01-01T00:13:00Z")
        self.assertEqual(status["missed"], 0)

    def test_limit_with_partial_results_does_not_confirm_coverage(self):
        self.scheduler.schedule("a", interval=60)
        self.scheduler.step(lambda job: packet(job, status="success", http_status=429,
                                               retry_after="240", limitation="private-secret"))
        target, = self.scheduler.health()
        self.assertIsNone(self.archive.cursor("a"))
        self.assertEqual((target["status"], target["received"]), ("partial_failure", 1))
        self.assertEqual(target["next_at"], "1970-01-01T00:14:00Z")
        self.assertNotIn("private-secret", json.dumps(target))

    def test_reconfiguring_import_cannot_silently_discard_earlier_history(self):
        self.scheduler.schedule("a", interval=60, mode="archive", start=100, until=210)
        self.scheduler.step(packet)
        with self.assertRaises(ValueError):
            self.scheduler.schedule("a", interval=60, mode="archive", start=10, until=210)
        self.assertEqual(self.scheduler.claim().start, "1970-01-01T00:02:40Z")

    def test_a_source_read_every_minute_leaves_a_trace_of_changes_only(self):
        self.archive.grant("news", "a")
        queue = Scheduler(self.archive, clock=lambda: self.now, brief=True)
        queue.schedule("a", interval=60, attempts=1000)
        first, second = (dict(external_id=n, title=n, source_url="https://a.example/" + n) for n in "12")
        statuses = []
        for minute in range(30):
            answer = dict(status="failure", items=[]) if minute == 20 else dict(items=[first, second] if minute >= 10 else [first])
            statuses.append(queue.step(lambda job: packet(job, compact=True, **answer))["status"])
            self.now += 60 if minute != 20 else 600
        self.assertEqual((statuses.count("success"), statuses.count("failure")), (29, 1))
        rows = [r["accepted"] for r in self.archive.reports("news")]
        self.assertEqual(rows, [1, 0, 1, 0, 0, 0])
        self.assertEqual(len(self.archive.observations("news")), 2)
        self.assertLess(self.archive.db.execute("SELECT count(*) FROM collection_states").fetchone()[0], 8)
        self.assertEqual(queue.health("news")[0]["status"], "success")
        for _ in range(3):
            queue.step(lambda job: packet(job, compact=True, status="failure", items=[]))
            self.now += 6000
        rows = self.archive.db.execute("SELECT stamp,json_extract(state,'$.status') FROM collection_states ORDER BY stamp").fetchall()
        began = next(stamp for stamp, status in reversed(rows[:-1]) if status == "failure")
        self.assertEqual(queue.health("news", as_of=began + 60)[0]["status"], "failure")       # when it began is not forgotten
