import unittest

from radar import Archive
from radar.editor import Editor
from radar.editor_demo import prepare
from radar.feedback import Feedback


AT = "2026-03-05T05:00:00Z"
LATER = "2026-03-05T06:00:00Z"


class FeedbackTest(unittest.TestCase):
    def setUp(self):
        self.archive = Archive(":memory:")
        self.addCleanup(self.archive.db.close)
        models = prepare(self.archive, "pilot", AT)
        editor = Editor(self.archive, models, {"profiles": {"tech-news": {}}})
        self.target = editor.run("pilot", at=AT)["assessments"][0]["assessment_id"]
        self.fb = Feedback(self.archive)

    def test_duplicate_after_undo_cannot_restore_an_action(self):
        args = ("pilot", "reader", self.target)
        self.assertTrue(self.fb.record(*args, "save", key="1", at=AT))
        self.fb.record(*args, "save", key="2", at=AT)
        self.fb.record(*args, "known", key="3", at=AT)
        self.fb.record(*args, "save", key="4", undo=True, at=LATER)
        fb = Feedback(self.archive)
        self.assertFalse(fb.record(*args, "save", key="1", at=LATER))
        with self.assertRaises(ValueError):
            fb.record(*args, "write", key="1", at=LATER)
        self.assertEqual([x["action"] for x in fb.list(*args[:2], at=AT)], ["save", "known"])
        self.assertEqual([x["action"] for x in fb.list(*args[:2], at=LATER)], ["known"])

    def test_only_visible_assessments_and_dated_preferences(self):
        for project, when in (("other", AT), ("pilot", "2026-03-05T04:59:59Z")):
            with self.assertRaises(PermissionError):
                self.fb.record(project, "reader", self.target, "save", key="1", at=when)
        self.fb.record("pilot", "reader", self.target, "write", key="1", at=AT)
        with self.assertRaises(ValueError):
            self.fb.record("pilot", "reader", self.target, "unknown", key="2", at=AT)
        self.assertFalse(self.fb.list("pilot", "guest", at=AT))
        self.fb.set_learning("pilot", "reader", False, key="2", at=LATER)
        self.assertTrue(self.fb.learning("pilot", "reader", at=AT))
        self.assertFalse(self.fb.learning("pilot", "reader", at=LATER))
        self.assertTrue(self.fb.learning("other", "reader", at=LATER))
        self.archive.revoke("pilot", "demo:video")
        self.assertFalse(self.fb.list("pilot", "reader", at=LATER))
