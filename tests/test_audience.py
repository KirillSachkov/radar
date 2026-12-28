import json
from pathlib import Path
import unittest

from radar import Archive, channels, history
from radar.audience import Audience
from radar.editor import Editor
from radar.editor_demo import prepare


AT = "2026-03-05T05:00:00Z"
DAY = "2026-03-04T05:00:00Z"
POST = "2026-03-03T05:00:00Z"
LATER = "2026-03-06T05:00:00Z"
CONFIG = dict(roles=["news", "reference"], reason="Пример", public=True,
              collect=True, store=True, read=True, control=False)


def post(i, **fields):
    return dict(dict(id=i, type="message", text=f"#редактура пример {i}", date=POST,
                     views=1000, reactions=i, forwards=2), **fields)


class AudienceTests(unittest.TestCase):
    def setUp(self):
        self.archive = Archive(":memory:")
        self.addCleanup(self.archive.db.close)
        self.report = Audience(self.archive, own_source="telegram:1")

    def add(self, messages, channel=1, observed=DAY, **config):
        handle = f"example{channel}"
        channels.confirm(self.archive, "pilot", dict(CONFIG, id=channel,
                         evidence=f"t.me/{handle}/1", **config))
        data = dict(id=channel, type="public_channel", messages=messages)
        history.Export(data, handle, observed).ingest(self.archive, "pilot")

    def test_metrics_by_channel_period_age_and_format(self):
        self.add([post(i) for i in range(1, 11)] + [
            post(11, views=0), post(12, forwards=None), post(13, text="#реклама Другой пост"),
            post(14, grouped_id=33), post(15, grouped_id=33), post(16, date="2026-02-01T05:00:00Z")])
        self.add([post(1, views=1)], channel=2)
        self.add([post(1, views=1)], channel=3, control=True)
        self.add([post(2, reactions=500)], observed=LATER)
        groups = self.report.groups("pilot", at=AT)
        self.assertEqual(len(groups), 5)
        main = max(groups, key=lambda g: g["size"])
        self.assertEqual((main["topic"], main["age_hours"], main["size"]), ("редактура", 24, 12))
        self.assertEqual(main["reactions"]["count"], 11)
        self.assertEqual(main["reactions"]["median"], 6)
        self.assertEqual(main["forwards"]["count"], 10)
        self.assertEqual(main["forwards"]["median"], 2)
        self.assertEqual({g["format"] for g in groups}, {"текст", "альбом", "реклама"})
        self.assertLessEqual(len(main["examples"]), 5)
        self.assertTrue(all(x["published_at"] == POST for x in main["examples"]))
        self.assertFalse(self.report.groups("other", at=AT))

    def editor(self):
        models = prepare(self.archive, "pilot", AT)
        config = json.loads(Path("examples/editor.json").read_text())
        config["profiles"] = {"telegram": config["profiles"]["telegram"]}
        config["digest"] = {"max_items": 5}
        return Editor(self.archive, models, config)

    def test_examples_are_distinct_and_known_at_the_decision(self):
        editor = self.editor()
        item, = editor.run("pilot", at=AT)["assessments"]
        self.add([post(i) for i in range(1, 11)] + [
            post(11, text="Вышел Atlas #редактура"), post(12, text="#редактура пример 1")])
        self.add([post(3, reactions=500), post(11, text="#редактура будущее")], observed=LATER)
        self.add([post(1, text="#редактура контроль")], channel=3, control=True)
        args = "pilot", "reader", item["assessment_id"]
        report = self.report.explain(*args)
        self.assertEqual(report["cutoff"], AT)
        self.assertEqual(len(report["examples"]), 5)
        self.assertEqual(report["examples"][0]["reactions_per_1000"], 10)
        self.assertTrue(all(x["group_size"] == 10 and x["source"] == "telegram:1"
                            and x["reason"] for x in report["examples"]))
        self.assertIn("обычный", {x["performance"] for x in report["examples"]})
        self.assertIsNotNone(report["own"])
        self.assertIsNone(report["references"])
        self.archive.erase("telegram:1", "3")
        short = self.report.explain(*args)
        self.assertIsNone(short["own"])
        self.assertIn("Недостаточно", short["reason"])
        self.archive.revoke("pilot", "telegram:1")
        self.assertFalse(self.report.explain(*args)["examples"])
        with self.assertRaises(PermissionError):
            self.report.explain("other", *args[1:])

    def test_owner_undo_opt_out_and_future_labels_never_change_a_prior_decision(self):
        editor = self.editor()
        first, = editor.run("pilot", at=AT)["assessments"]
        args = "pilot", "reader", first["assessment_id"]
        fb = self.report.feedback
        fb.record(*args, "save", at=AT, key="1")
        fb.record(*args, "write", at=AT, key="2")
        fb.record(*args, "known", at=AT, key="3")
        fb.record(*args, "miss", at=AT, key="4")
        fb.record(*args, "like", at=AT, key="5")
        fb.record(*args, "like", at=AT, key="6", undo=True)
        self.archive.ingest(dict(schema=1, source="demo:video", run="new", mode="live", observed_at=LATER,
                                 adapter_revision="demo:1", items=[dict(external_id="second", primary=True,
                                 text="Вышел Beam", published_at=LATER, source_url="https://example.org/2")]))
        second, = editor.run("pilot", at=LATER)["assessments"]
        query = "pilot", "reader", second["assessment_id"]
        self.assertEqual(self.report.explain(*query)["owner"], 1)
        tomorrow = "2026-03-07T05:00:00Z"
        fb.set_learning("pilot", "reader", False, at=tomorrow, key="7")
        fb.record(*args, "save", at=tomorrow, key="8", undo=True)
        self.assertEqual(self.report.explain(*query)["owner"], 1)
        self.assertFalse(self.report.explain("pilot", "guest", query[-1])["owner"])
        fb.set_learning("pilot", "reader", False, at=AT, key="9")
        self.assertEqual(self.report.explain(*query)["owner"], 0)
