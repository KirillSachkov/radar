import json
from pathlib import Path
import tempfile
import unittest

from radar import channels, history
from radar.archive import Archive

ROOT = Path(__file__).resolve().parents[1]
CONFIG = dict(id=45, evidence="t.me/radar_demo/42", roles=["news", "reference"],
              reason="Пример", public=True, collect=True, store=True, read=True, control=False)
SOURCE = "telegram:45"
SEEN = "2026-04-01T10:00:00Z"


class HistoryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "radar.db"
        self.data = json.loads((ROOT / "examples/telegram-export.json").read_text())

    def test_preflight_separates_unknown_metrics_and_unobserved_ids_from_deletions(self):
        export = history.Export(self.data, "radar_demo", SEEN)
        with Archive(self.path) as archive:
            plan = export.plan(archive, "pilot")
            self.assertEqual((plan["posts"], plan["service"], plan["external_requests"]), (4, 1, 0))
            self.assertEqual(plan["id_gaps"], [[44, 45]])
            self.assertEqual(plan["missing_id_fraction"], 2 / 7)
            self.assertEqual(plan["available"], {"views": 2, "forwards": 1, "reactions": 1, "replies": 0})
            self.assertEqual((plan["first_id"], plan["last_id"]), (42, 48))
            self.assertFalse(plan["allowed"])
            channels.confirm(archive, "pilot", CONFIG)
            self.assertTrue(export.plan(archive, "pilot")["allowed"])
            self.assertEqual(archive.observations("pilot"), [])
            for invalid in [dict(type="private_channel"), dict(id=True),
                            dict(messages=[self.data["messages"][0]] * 2)]:
                with self.assertRaises(ValueError):
                    history.Export({**self.data, **invalid}, "radar_demo", SEEN)

    def test_exact_resume_across_restart_and_revocation_preserves_all_originals(self):
        export = history.Export(self.data, "radar_demo", SEEN)
        with Archive(self.path) as archive:
            channels.confirm(archive, "pilot", CONFIG)
            first = export.ingest(archive, "pilot", batch_size=2, max_batches=1)
            self.assertEqual(first["offset"], 2)
            self.assertEqual(archive.cursor(SOURCE, "archive")["offset"], 2)
            self.assertIsNone(archive.cursor(SOURCE))
        with Archive(self.path) as archive:
            archive.revoke("pilot", SOURCE)
            with self.assertRaises(PermissionError):
                export.ingest(archive, "pilot")
            channels.confirm(archive, "pilot", CONFIG)
            self.assertEqual(export.ingest(archive, "pilot")["imported"], 2)
            self.assertEqual(export.ingest(archive, "pilot")["imported"], 0)
            rows = archive.observations("pilot")
            self.assertEqual([row["external_id"] for row in rows], ["42", "43", "47", "48"])
            self.assertEqual({row["mode"] for row in rows}, {"archive"})
            self.assertEqual(set(rows[0]["links"]), {
                "https://example.org/a", "https://example.org/b", "https://example.org/c",
                "https://example.org/d", "https://example.org/signature",
            })
            self.assertEqual(rows[3]["media"], {"photo": "photos/b.jpg"})
            self.assertEqual(rows[3]["media_status"], "unprocessed")
            self.assertEqual(rows[2]["album_id"], rows[3]["album_id"])
            self.assertEqual(rows[2]["album_id"], "80")
            self.assertEqual(archive.reports("pilot")[0]["next_cursor"]["coverage"]["id_gaps"], [[44, 45]])

    def test_metrics_keep_age_null_and_zero_without_reconstructing_day_one(self):
        with Archive(self.path) as archive:
            channels.confirm(archive, "pilot", CONFIG)
            history.Export(self.data, "radar_demo", SEEN).ingest(archive, "pilot")
            self.data["messages"] = self.data["messages"][:1]
            history.Export(self.data, "radar_demo", SEEN).ingest(archive, "pilot")
            snapshots = history.snapshots(archive, "pilot", SOURCE)
            self.assertEqual(len(snapshots), 4)
            self.assertEqual(snapshots[0]["age_hours"], 744)
            self.assertIsNone(snapshots[0]["forwards"])
            self.assertEqual(snapshots[0]["reactions_per_1000"], 2)
            self.assertEqual(snapshots[1]["forwards"], 0)
            self.assertIsNone(snapshots[1]["forwards_per_1000"])
            self.assertEqual(snapshots[-1]["age_hours"], 24)
            archive.erase(SOURCE, "42")
            self.assertEqual(len(history.snapshots(archive, "pilot", SOURCE)), 3)
            archive.revoke("pilot", SOURCE)
            self.assertEqual(history.snapshots(archive, "pilot", SOURCE), [])

    def test_require_new_evidence_after_rename_and_keep_album_and_old_revision(self):
        later = "2026-04-02T10:00:00Z"
        with Archive(self.path) as archive:
            channels.confirm(archive, "pilot", CONFIG)
            history.Export(self.data, "radar_demo", SEEN).ingest(archive, "pilot")
            self.data["messages"][0].update(text="Исправлено", edited="2026-04-02T08:00:00Z")
            renamed = history.Export(self.data, "renamed", later)
            with self.assertRaises(PermissionError):
                renamed.ingest(archive, "pilot")
            channels.confirm(archive, "pilot", {**CONFIG, "evidence": "t.me/renamed/42"})
            archive.erase(SOURCE, "43")
            renamed.ingest(archive, "pilot")
            first, album = history.groups(archive, "pilot", SOURCE, at=SEEN)
            latest, updated_album = history.groups(archive, "pilot", SOURCE, at=later)
            self.assertEqual(len(album), 2)
            self.assertEqual(len(updated_album), 2)
            self.assertEqual(first[0]["source_url"], "https://t.me/radar_demo/42")
            self.assertEqual(latest[0]["source_url"], "https://t.me/renamed/42")
            self.assertEqual(latest[0]["text"], "Исправлено")
            self.assertEqual(latest[0]["edited_at"], "2026-04-02T08:00:00Z")
            self.assertEqual(first[0]["publication_id"], latest[0]["publication_id"])
            self.assertNotEqual(first[0]["version_id"], latest[0]["version_id"])
            self.assertEqual(len(history.snapshots(archive, "pilot", SOURCE)), 6)

    def test_owner_cli_preflight_resume_and_report(self):
        import subprocess
        import sys

        def run(*args):
            result = subprocess.run(
                [sys.executable, "-m", "radar.history", "--db", self.path, "--project", "pilot", *args],
                cwd=ROOT, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        options = ["examples/telegram-export.json", "--handle", "radar_demo", "--observed-at", SEEN]
        self.assertEqual(run("review", "examples/channel-list.json")[0]["matches"], [2])
        self.assertFalse(run("plan", *options)["allowed"])
        run("confirm", "examples/channel-confirm.json")
        self.assertTrue(run("plan", *options)["allowed"])
        self.assertFalse(run("import", *options, "--batch-size", "2", "--max-batches", "1")["finished"])
        self.assertTrue(run("import", *options)["finished"])
        report = run("report", SOURCE)
        self.assertEqual(len(report["snapshots"]), 4)
        self.assertEqual(report["coverage"][0]["id_gaps"], [[44, 45]])
        run("revoke", SOURCE)
        self.assertEqual(run("report", SOURCE)["coverage"], [])

    def test_preview_alias_requires_equal_overlapping_id_date_and_content(self):
        preview = "telegram:preview:radar_demo:2026-03-01"
        with Archive(self.path) as archive:
            channels.confirm(archive, "pilot", {**CONFIG, "control": True})
            history.Export(self.data, "radar_demo", SEEN).ingest(archive, "pilot")
            archive.grant("pilot", preview)
            packet = dict(schema=1, mode="live", source=preview, run="preview",
                          adapter_revision="fixture", observed_at=SEEN,
                          items=[{"external_id": "43", "published_at": "2026-03-22T10:00:00Z",
                                  "text": "Статья https://example.org/signature"}])
            archive.ingest(packet)
            self.assertEqual(channels.aliases(archive, "pilot", SOURCE), {preview: "matched"})
            self.assertEqual(channels.excluded(archive, "pilot"), {SOURCE, preview})
            archive.ingest({**packet, "run": "conflict",
                            "items": [{**packet["items"][0], "text": "Чужая публикация"}]})
            self.assertEqual(channels.aliases(archive, "pilot", SOURCE), {preview: "conflict"})
            archive.revoke("pilot", preview)
            self.assertEqual(channels.aliases(archive, "pilot", SOURCE), {})

    def test_partial_coverage_and_empty_export_are_not_successes(self):
        with Archive(self.path) as archive:
            channels.confirm(archive, "pilot", CONFIG)
            export = history.Export(self.data, "radar_demo", SEEN)
            self.assertEqual(export.plan(archive, "pilot")["albums"], 1)
            export.ingest(archive, "pilot", batch_size=2, max_batches=1)
            coverage = history.report(archive, "pilot", SOURCE)["coverage"][0]
            self.assertEqual((coverage["received"], coverage["status"]), (2, "partial"))
            export.ingest(archive, "pilot")
            coverage = history.report(archive, "pilot", SOURCE)["coverage"][0]
            self.assertEqual((coverage["received"], coverage["accepted"], coverage["status"]),
                             (4, 4, "finished"))
            empty = history.Export({**self.data, "messages": []}, "radar_demo", SEEN)
            self.assertEqual(empty.ingest(archive, "pilot")["status"], "empty")
            self.assertIsNone(empty.plan(archive, "pilot")["missing_id_fraction"])
            with self.assertRaises(ValueError):
                history.Export(self.data, "radar_demo", "2026-03-01T10:00:00Z")
