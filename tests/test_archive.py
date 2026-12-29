import tempfile
import unittest
from pathlib import Path

from radar import Archive


def packet(**changes):
    return dict({
        "schema": 1, "source": "rss:demo", "run": "one", "mode": "live",
        "observed_at": "2026-12-28T10:00:00Z", "adapter_revision": "example-1",
        "start": "2026-12-28T09:00:00Z", "end": "2026-12-28T10:00:00Z",
        "next_cursor": "page2", "items": [
            {"external_id": "a", "source_url": "https://example.org/", "text": "first"},
            {"external_id": "b", "source_url": "https://example.org/", "text": "second"},
        ],
    }, **changes)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "radar.db"

    def test_restart_and_replay_keep_both_originals(self):
        with Archive(self.path) as archive:
            archive.grant("news", "rss:demo")
            report = archive.ingest(packet())
            self.assertEqual(report["accepted"], 2)
        with Archive(self.path) as archive:
            self.assertEqual(archive.ingest(packet()), report)
            self.assertEqual(archive.ingest(packet(adapter_revision="rolled-back")), report)
            with self.assertRaises(ValueError):
                archive.ingest(packet(adapter_revision="rolled-back", items=[]))
            self.assertEqual(archive.reports("news"), [report])
            self.assertEqual(archive.cursor("rss:demo"), "page2")
            rows = archive.observations("news")
            self.assertEqual([x["external_id"] for x in rows], ["a", "b"])
            self.assertNotEqual(rows[0]["publication_id"], rows[1]["publication_id"])
            self.assertEqual(rows[0]["adapter_revision"], "example-1")

    def test_metrics_and_content_at_a_cutoff_follow_current_grants(self):
        with Archive(self.path) as archive:
            for project in ("A", "B"):
                archive.grant(project, "rss:demo")
            archive.grant("A", "private")
            archive.ingest(packet(source="private", items=[{"external_id": "a", "text": "secret"}]))
            archive.ingest(packet())
            update = packet(run="two", observed_at="2026-12-28T11:00:00Z")
            update["items"][0]["metrics"] = {"views": 0}
            update["items"][1]["text"] = "corrected"
            report = archive.ingest(update)
            self.assertEqual((report["accepted"], report["unchanged"]), (1, 1))
            self.assertEqual(len(archive.observations("A")), 5)
            self.assertEqual(len(archive.reports("B")), 2)
            a, b, a2, b2 = archive.observations("B")
            self.assertEqual(a["version_id"], a2["version_id"])
            self.assertEqual(a2["metrics"], {"views": 0})
            self.assertNotEqual(b["version_id"], b2["version_id"])
            self.assertEqual(b["publication_id"], b2["publication_id"])
            self.assertEqual(archive.observations("B", at="2026-12-28T10:30:00Z"), [a, b])
            archive.revoke("B", "rss:demo")
            self.assertEqual(archive.observations("B"), [])
            self.assertEqual(archive.reports("B"), [])

    def test_abort_before_cursor_rolls_back_observations_and_report(self):
        def abort():
            raise InterruptedError

        with Archive(self.path) as archive:
            archive.grant("news", "rss:demo")
            with self.assertRaises(InterruptedError):
                archive.ingest(packet(), before_cursor=abort)
        with Archive(self.path) as archive:
            self.assertIsNone(archive.cursor("rss:demo"))
            self.assertEqual(archive.observations("news"), [])
            self.assertEqual(archive.reports("news"), [])
            self.assertEqual(archive.ingest(packet())["accepted"], 2)

    def test_quarantine_keeps_opaque_packet_for_recovery_and_never_advances(self):
        with Archive(self.path) as archive:
            archive.grant("news", "rss:demo")
            archive.ingest(packet())
            unknown = packet(run="two", schema=99, next_cursor="page3", items="private payload")
            self.assertEqual(archive.ingest(unknown)["status"], "quarantine")
            archive.ingest(unknown)
            self.assertEqual(archive.quarantine("news"), [unknown])
            self.assertEqual(archive.quarantine("other"), [])
            self.assertNotIn("private payload", str(archive.reports("news")))
            self.assertEqual(archive.cursor("rss:demo"), "page2")
            self.assertEqual(len(archive.observations("news")), 2)
            fixed = packet(run="two", next_cursor="page3")
            self.assertEqual(archive.ingest(fixed)["unchanged"], 2)
            self.assertEqual(archive.cursor("rss:demo"), "page3")

    def test_partial_window_and_bad_items_leave_last_successful_cursor(self):
        with Archive(self.path) as archive:
            archive.grant("news", "rss:demo")
            archive.ingest(packet())
            report = archive.ingest(packet(
                run="two", next_cursor="page3",
                items=[{}, {"text": "secret", "external_id": ""}, {"external_id": "c"}],
            ))
            self.assertEqual(report["status"], "partial_failure")
            self.assertEqual((report["received"], report["rejected"], report["accepted"]), (3, 2, 1))
            self.assertNotIn("secret", str(report))
            self.assertEqual(report["reasons"], {"invalid_item": 2})
            failure = archive.ingest(packet(run="three", items=[], status="failure", attempt=2))
            self.assertEqual((failure["status"], failure["attempt"]), ("failure", 2))
            self.assertEqual(archive.cursor("rss:demo"), "page2")
            with self.assertRaises(ValueError):
                archive.ingest(packet(items=[]))

    def test_timezone_and_fraction_dont_expose_future_observations(self):
        with Archive(self.path) as archive:
            archive.grant("news", "rss:demo")
            archive.ingest(packet(observed_at="2026-12-28T10:00:00.500Z"))
            self.assertEqual(archive.observations("news", at="2026-12-28T13:00:00+03:00"), [])
            archive.ingest(packet(run="early"))
            self.assertEqual(archive.observations("news")[0]["first_seen_at"], "2026-12-28T10:00:00Z")

    def test_incomplete_response_cannot_advance_a_cursor(self):
        with Archive(self.path) as archive:
            archive.grant("news", "rss:demo")
            report = archive.ingest(packet(truncated=True))
            self.assertEqual(report["status"], "quarantine")
            self.assertIsNone(archive.cursor("rss:demo"))
            self.assertEqual(archive.observations("news"), [])
