"""Cross-check the stream against actual channel posts and chat deliveries."""
from radar.coverage import week
from tests import test_pulse
from tests.test_desk import PROJECT, USER, at


class CoverageTests(test_pulse.PulseTests):
    def report(self, when):
        return week(self.archive.db, PROJECT, USER, when)

    def test_midnight_recovers_a_miss_once_and_measures_delivery(self):
        self.tick(at("11:59"))
        self.model.events = {"Atlas": dict(e="atlas-release", s=3)}
        for source in "abc":
            self.channel("feed:" + source, test_pulse.channel(test_pulse.post(1, "Вышел Atlas 2", 29, "1K", 9)), at("12:01"))
        self.tick(at("12:03"))
        self.assertFalse(self.wire.cards())
        self.assertEqual(len(self.report(at("23:59"))["missed"]), 1)
        self.tick(at("00:01", 30))
        self.restart()
        self.tick(at("00:03", 30))
        self.assertEqual(len(self.wire.cards()), 1)
        report = self.report(at("00:04", 30))
        self.assertFalse(report["missed"])
        self.assertEqual(report["stories"][0]["lead_minutes"], -721)
        self.assertEqual(report["rescued"], 1)
        self.assertEqual(report["days"][-1]["messages"], 1)
        self.assertGreater(report["days"][-1]["rubles"], 0)

    def test_older_outage_cannot_hide_a_new_one(self):
        self.model.events = {"Atlas": dict(e="atlas-outage", s=9)}
        self.feed("feed:web", at("10:00", 27), "Сбой Atlas")
        self.tick(at("10:02", 27))
        self.model.events["Atlas"]["s"] = 3
        self.tick(at("11:59", 31))
        for source in "abc":
            self.channel("feed:" + source, test_pulse.channel(test_pulse.post(1, "Сбой Atlas", 31, "1K", 9)), at("12:01", 31))
        self.tick(at("12:03", 31))
        self.assertEqual(len(self.report(at("12:05", 31))["missed"]), 1)
        self.tick("2027-01-01T00:01:00+03:00")
        self.assertEqual(self.model.stages().count("choice"), 2)

    def test_editor_link_identifies_the_whole_group(self):
        self.feed("feed:web", at("10:00"), "Вышел Atlas 2")
        self.tick(at("10:02"))
        self.model.events = {"Atlas": dict(e="atlas-release", s=9)}
        for source in "abcd":
            self.channel("feed:" + source, test_pulse.channel(test_pulse.post(1, "Вышел Atlas 2", 29, "1K", 9)), at("12:01"))
            self.tick(at("12:03"))
            self.model.events["Atlas"]["s"] = 3
        self.tick(at("12:05"))
        self.assertFalse(self.report(at("12:06"))["missed"])
        self.assertEqual(self.report(at("12:06"))["compared"], 1)

    def test_later_channel_and_no_match(self):
        self.model.events = {"Atlas": dict(e="atlas-release")}
        self.feed("feed:web", at("10:00"), "Вышел Atlas 2", "Новый Beam")
        self.tick(at("10:02"))
        self.channel("feed:a", test_pulse.channel(test_pulse.post(1, "Вышел Atlas 2", 29, "1K", 9)), at("12:01"))
        self.tick(at("12:03"))
        self.assertCountEqual([s["lead_minutes"] for s in self.report(at("12:04"))["stories"]], [118, None])
        self.archive.revoke(PROJECT, "feed:a")
        self.assertFalse(self.report(at("12:05"))["compared"])


for name in dir(test_pulse.PulseTests):
    if name.startswith("test_"):
        setattr(CoverageTests, name, None)
