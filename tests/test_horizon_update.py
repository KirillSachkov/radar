import json
from pathlib import Path
import tempfile
import unittest

from radar.horizon import BUILD, PIN, ROOT


class Updates(unittest.TestCase):
    def test_supply_chain_checks_before_starting_candidate(self):
        from radar.updates import inspect_source
        from shutil import copyfile

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            for name in ("uv.lock", "LICENSE", "pyproject.toml"):
                copyfile(BUILD / name, source / name)
            self.assertEqual(inspect_source(source, PIN), PIN)
            for field, value in [("tag", "v2.1.1"), ("commit", "1234"), ("url", "https://example.org"),
                                 ("lock", "a" * 64)]:
                with self.subTest(field), self.assertRaises(ValueError):
                    inspect_source(source, {**PIN, field: value})
            for name in ("uv.lock", "LICENSE"):
                (source / name).write_text("replaced")
                with self.assertRaises(ValueError):
                    inspect_source(source, PIN)
                copyfile(BUILD / name, source / name)

    def test_equal_inputs_and_tag_history_are_mandatory(self):
        from radar.updates import compare, propose

        proof = dict(schema=1, sources={"telegram": [{"id": "31"}, {"id": "32"}]}, tests=True,
                     upstream=True, editor={"calls": 3, "cost": 21}, inputs="same", delivery=0,
                     inventory={"profiles": ["tech-news"]}, next_modes={})
        pin = dict(PIN, tag="v2.1.1", commit="a" * 40)
        report = compare(PIN, pin, proof, proof)
        self.assertFalse(report["blocked"])
        for field, value in [("schema", 2), ("sources", {}), ("sources", {"telegram": [{"id": "31"}]}),
                             ("inputs", "different"), ("upstream", False), ("delivery", 1),
                             ("inventory", {"profiles": ["tech-news", "untested"]})]:
            with self.subTest(field):
                result = compare(PIN, pin, proof, {**proof, field: value})
                self.assertTrue(result["blocked"])
                self.assertIn(field, result["diff"])
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(propose(Path(root), report))
            self.assertFalse(propose(Path(root), report))
            self.assertEqual(len(list(Path(root).glob("*.json"))), 1)
            with self.assertRaises(ValueError):
                propose(Path(root), {**report, "candidate": dict(pin, commit="b" * 40)})

    def test_activation_rejects_misreported_candidate_even_with_clean_summary(self):
        from radar.updates import compare
        import os
        import subprocess
        import sys

        proof = dict(schema=1, sources={"telegram": [1]}, tests=True, upstream=True,
                     editor={"calls": 3}, inputs="same", delivery=0, inventory={"profiles": ["tech-news"]})
        old = dict(PIN, commit="1" * 40)
        report = compare(old, PIN, proof, dict(proof, delivery=1))
        self.assertEqual(report["candidate_result"]["delivery"], 1)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / PIN["commit"]).symlink_to(BUILD)
            (root / "active.json").write_text(json.dumps(dict(active=old)))
            report.update(blocked=[], diff={})
            script = "from radar.updates import activate\nactivate(" + repr(report) + ")"
            run = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True,
                                 env=dict(os.environ, RADAR_HORIZON_ROOT=folder))
            self.assertIn(b"ValueError", run.stderr)
            self.assertEqual(json.loads((root / "active.json").read_text())["active"], old)

    def test_inventory_and_next_release_modes(self):
        from radar.horizon import call
        from radar.qualification import next_modes

        inventory = call("inventory")
        self.assertIn("rss", inventory["sources"])
        self.assertIn("tech-news", inventory["profiles"])
        self.assertIn("generic", inventory["outputs"])
        self.assertIn("openai", inventory["providers"])
        modes = next_modes(inventory)
        if PIN["commit"] == "0bb2e09f1a568288aefa6bb995dc451e8a7e1528":
            self.assertNotIn("mastodon", inventory["sources"])
            self.assertNotIn("science-news", inventory["profiles"])
        if "mastodon" in inventory["sources"]:
            self.assertTrue(modes["accounts"] and modes["hashtags"])
        if "science-news" in inventory["profiles"]:
            self.assertTrue(modes["science-news"])

    def test_compare_raw_items_costs_and_recipient_count(self):
        from radar.qualification import snapshot

        result = snapshot(["telegram", "denied"])
        self.assertEqual(len(result["sources"]["telegram"]["items"]), 3)
        self.assertEqual(result["sources"]["denied"]["status"], "blocked")
        self.assertEqual(len(result["editor"]), 3)
        self.assertTrue(all(assessment["cost"] > 0 for assessment in result["editor"]))
        self.assertEqual(result["delivery"], 0)

    def test_running_job_and_rollback_preserve_history_and_output_claims(self):
        from radar.updates import compare
        import shutil
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = dict(HOME=folder, RADAR_HORIZON_ROOT=folder)
            shutil.copytree(ROOT / "radar", root / "radar", ignore=shutil.ignore_patterns("__pycache__"))
            # Two identifiers over the same read-only installation emulate compatible releases.
            old = dict(PIN, commit="1" * 40)
            for pin in (old, PIN):
                install = root / pin["commit"]
                (install / ".venv").mkdir(parents=True)
                for part in ("bin", "lib", "pyvenv.cfg"):
                    (install / ".venv" / part).symlink_to(BUILD / ".venv" / part)
                (install / ".venv/radar-build.json").write_text(json.dumps(pin))
                for file in ("LICENSE", "pyproject.toml", "uv.lock"):
                    (install / file).symlink_to(BUILD / file)
            (root / "active.json").write_text(json.dumps({"active": old}))
            proof = dict(schema=1, sources={"telegram": [{"id": "31"}]}, tests=True, upstream=True,
                         editor={"calls": 3}, inputs="same", delivery=0, inventory={"profiles": ["tech-news"]})
            report = compare(old, PIN, proof, proof)
            (root / "report.json").write_text(json.dumps(report))
            script = """
import json
from radar import Archive
from radar.editor import Editor
from radar.editor_demo import prepare
from radar.horizon import job, rss_packet
from radar.outputs import Outputs, Destination
from radar.updates import activate, rollback

def packet():
    row = rss_packet(source="rss:demo", run="same", url="https://demo.invalid/rss", body=BODY,
                     start="2026-12-28T09:00:00Z", end="2026-12-28T09:10:00Z")
    return row

at = "2026-12-28T10:00:00Z"
with Archive(":memory:") as archive:
    models = prepare(archive, "news", at)
    editor = Editor(archive, models, {"profiles":{"tech-news":{}}})
    receiver = []
    outlet = Outputs(archive, "news", destination=Destination("generic","https://example.org/hook",["demo:video"]),
                     receiver=lambda req: receiver.append(req) or {"status":200, "body":"{}"})
    def deliver():
        edition, = editor.run("news", at=at)["editions"]
        return outlet.deliver(edition["edition_id"], "ru")["status"]
    assert deliver() == "sent"
    with job():
        activate(json.load(open("report.json")))
        assert OLD in packet()["adapter_revision"]
    assert NEW in packet()["adapter_revision"]
    assert deliver() == "duplicate"
    rollback()
    from radar.native import command
    from radar.quality import evaluate
    assert OLD in str(command("horizon")[0])
    assert evaluate()["revision"] == OLD
    assert OLD in packet()["adapter_revision"]
    assert not editor.run("news", at=at)["editions"]
    assert len(archive.observations("news")) == len(receiver) == len(outlet.journal()) == 1
"""
            settings = dict(OLD=old["commit"], NEW=PIN["commit"], BODY=(ROOT / "examples/feed-1.xml").read_text())
            subprocess.run([sys.executable, "-c", f"globals().update({settings!r})\n" + script],
                           cwd=root, env=env, check=True)

    def test_every_stable_release_since_pin_is_checked_once_across_pages(self):
        from scripts.horizon_update import releases
        from io import BytesIO

        tags = {PIN["tag"]: PIN["commit"], "v2.1.1": "a"*40, "v2.1.2": "b"*40,
                "v2.1.3": "c"*40, "v2.1.4": "c"*40}
        pages = [[dict(tag_name=t) for t in ("v2.1.4", "v2.1.3", "v2.1.2")],
                 [dict(tag_name="v2.1.1"), dict(tag_name="v2.1.5", prerelease=True),
                  dict(tag_name=PIN["tag"]), dict(tag_name="v1.0.0")], []]

        def read(url, timeout):
            return BytesIO(json.dumps(pages[int(url.split("=")[-1])-1]).encode())

        history = [dict(tag="v2.1.2", commit="b"*40)]
        self.assertEqual([p["commit"] for p in releases(tags, history, read)], ["a"*40, "c"*40])

    def test_weekly_and_manual_discovery_deduplicate_by_peeled_sha(self):
        from radar.updates import discover

        sha = "a" * 40
        tags = {PIN["tag"]: PIN["commit"], "v2.1.1": sha}
        release = discover(PIN, "v2.1.1", tags, [])
        self.assertEqual(release, dict(url=PIN["url"], tag="v2.1.1", commit=sha))
        self.assertIsNone(discover(PIN, "v2.1.1", tags, [release]))
        for tag in (PIN["tag"], "v2.1.1"):
            with self.assertRaises(ValueError):
                discover(PIN, "v2.1.1", dict(tags, **{tag: "b" * 40}), [release])
        with self.assertRaises(ValueError):
            discover(PIN, "../private", {}, [])
