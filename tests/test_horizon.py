import unittest
from pathlib import Path

from radar import Archive
from radar.horizon import PIN, rss_packet

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
FIRST = (EXAMPLES / "feed-1.xml").read_text()


def parse(xml=FIRST, **options):
    return rss_packet(source="rss:demo", run="one", url="https://demo.invalid/rss",
                      start="2026-12-28T09:00:00Z", end="2026-12-28T09:10:00Z",
                      body=xml, **options)


class HorizonTests(unittest.TestCase):
    def test_pinned_collector_keeps_guid_before_url_merge(self):
        with Archive(":memory:") as archive:
            archive.grant("news", "rss:demo")
            report = archive.ingest(parse())
            self.assertEqual((report["status"], report["received"]), ("success", 2))
            self.assertIn(PIN["commit"], report["adapter_revision"])
            rows = archive.observations("news")
            self.assertEqual([x["external_id"] for x in rows], ["a", "b"])
            self.assertTrue(all(x["incomplete"] for x in rows))
            self.assertEqual(rows[1]["title"], "Окно обслуживания")
            self.assertEqual(rows[0]["published_at"], "2026-12-28T09:02:00Z")
            self.assertEqual(rows[1]["observed_at"], "2026-12-28T09:10:00Z")
            self.assertEqual(rows[0]["source_url"], rows[1]["source_url"])

    def test_atom_extractors_and_fallback(self):
        atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>urn:demo:3</id><title>Статья</title>
          <link href="https://demo.invalid/3"/>
          <updated>2026-12-28T09:05:00Z</updated><summary>Кратко</summary>
          <content>Полный текст.</content></entry></feed>"""
        self.assertEqual(parse(atom)["items"][0]["text"], "Полный текст.")
        for name, response in {
            "firecrawl": {"success": True, "data": {"markdown": "Извлечено"}},
            "outcrawl": {"markdown": "Извлечено"},
            "specstream": {"data": {"results": [{"status": "ok", "text": "Извлечено"}]}},
            "trafilatura": "<html><body><article><p>Извлечено из статьи. Проверяем содержание.</p></article></body></html>",
        }.items():
            with self.subTest(name=name):
                row, = parse(atom, extractor=name, article=response)["items"]
                self.assertIn("Извлечено", row["text"])
                self.assertFalse(row["incomplete"])
        row, = parse(atom, extractor="outcrawl", article=None)["items"]
        self.assertTrue(row["incomplete"])
        self.assertEqual(row["text"], "Полный текст.")

    def test_errors_are_distinct_from_empty_without_private_data_in_diagnostics(self):
        empty = parse("<rss version='2.0'><channel><title>demo</title></channel></rss>")
        self.assertEqual(empty["status"], "empty")
        failed = parse("secret", http_status=403)
        self.assertEqual(failed["status"], "blocked")
        self.assertNotIn("secret", str(failed))
        self.assertEqual(parse("<html>login</html>")["status"], "failure")

    def test_native_url_groups_retain_trace_to_independent_originals(self):
        from radar.horizon import groups
        with Archive(":memory:") as archive:
            archive.grant("news", "rss:demo")
            archive.ingest(parse())
            before = archive.observations("news")
            group, = groups(before)
            self.assertEqual(group["observation_ids"], [1, 2])
            self.assertIn("Доступ открыт.", group["item"]["content"])
            self.assertIn("Ожидается перерыв.", group["item"]["content"])
            self.assertEqual(archive.observations("news"), before)

    def test_two_windows_and_offline_read_after_restart(self):
        import json
        import subprocess
        import sys
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            def cli(command, project="news"):
                return json.loads(subprocess.check_output(
                    [sys.executable, "-m", "radar", command, "--db", str(Path(folder) / "demo.db"),
                     "--project", project], text=True))

            result = cli("demo")
            self.assertEqual(cli("report"), result)
            self.assertEqual(cli("demo"), result)
            self.assertEqual(cli("report", "unknown")["observations"], [])
            first, second = result["reports"]
            self.assertEqual(first["accepted"], 2)
            self.assertEqual((second["accepted"], second["unchanged"]), (1, 1))
            self.assertEqual(len(result["observations"]), 4)
            self.assertEqual(len({x["publication_id"] for x in result["observations"]}), 3)
