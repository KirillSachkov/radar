import hashlib
from pathlib import Path
import tempfile
import unittest

from radar import channels
from radar.archive import Archive


class ChannelTests(unittest.TestCase):
    def test_public_links_match_but_titles_and_invites_stay_unresolved(self):
        with tempfile.TemporaryDirectory() as work:
            photo = Path(work) / "screen.png"
            photo.write_bytes(b"synthetic screenshot")
            rows = channels.review([
                {"origin": "лист", "lines": ["@Radar_demo", "Сигнал"]},
                {"origin": "снимок", "screenshot": str(photo), "lines": [
                    "https://Telegram.me/s/Radar_DEMO/42?single=1", "сигнал",
                    "t.me/+Private", "https://t.me.evil.org/demo", "t.me/radar_demo"]},
            ])
        self.assertEqual(rows[0]["matches"], [3, 7])
        self.assertEqual(rows[2]["post"], "https://t.me/radar_demo/42")
        self.assertEqual(rows[2]["origin"], "снимок")
        self.assertEqual(rows[2]["screenshot_sha256"], hashlib.sha256(b"synthetic screenshot").hexdigest())
        self.assertEqual(rows[3]["possible_titles"], [2])
        self.assertEqual(rows[1]["matches"], [])
        self.assertTrue(all(row["warning"] and not row["handle"] for row in rows[3:6]))

    def test_explicit_permission_and_holdout_are_project_scoped_and_revocable(self):
        with Archive(":memory:") as archive:
            config = dict(id=45, evidence="t.me/radar_demo/42", roles=["news", "reference"],
                          reason="Ранние новости и примеры", public=True,
                          collect=True, store=True, read=True, control=True)
            for invalid in [dict(evidence="Радар"), dict(evidence="t.me/+Private"), dict(id=None),
                            dict(collect="true"), dict(public=False), dict(store=None), dict(read=False)]:
                with self.assertRaises(ValueError):
                    channels.confirm(archive, "a", {**config, **invalid})
            self.assertEqual(channels.subscriptions(archive, "a"), {})
            source = channels.confirm(archive, "a", config)
            self.assertEqual(source, "telegram:45")
            channels.confirm(archive, "b", {**config, "control": False})
            self.assertEqual(channels.selected(archive, "a", "news"), set())
            self.assertEqual(channels.excluded(archive, "a"), {source})
            for role in ["news", "reference"]:
                self.assertEqual(channels.selected(archive, "b", role), {source})
            with self.assertRaises(ValueError):
                channels.confirm(archive, "a", {**config, "id": 13})
            archive.revoke("a", source)
            archive.grant("a", source)
            self.assertEqual(channels.subscriptions(archive, "a"), {})
