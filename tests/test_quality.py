import unittest


class Quality(unittest.TestCase):
    def test_control_labels_remain_outside_the_collection_and_the_editor(self):
        from radar.quality import evaluate

        report = evaluate()
        self.assertEqual(report["originals"], 90)
        self.assertEqual(report["events"], 30)
        self.assertEqual(report["pairs"], {"repeat": 30, "development": 30, "other": 30})
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["horizon"]["cards"], 10)
        self.assertEqual(report["horizon"]["collected"], 90)
        self.assertEqual(report["radar"]["cards"], 10)
        self.assertEqual(report["radar"]["repeats"], 0)
        self.assertEqual(len(report["orders"]["own"]), 10)
        self.assertNotEqual(report["orders"]["baseline"], report["orders"]["own"])
        self.assertIsNone(report["owner_precision"])

    def test_owner_supplied_overlap_distinguishes_coverage_and_ranking(self):
        from radar.quality import shadow

        result = shadow([dict(day="2026-12-27", radar=["A", "C", "C"], ai_news_bot=["A", "B", "D"],
                              observed=["A", "B", "C"], reasons={"B": "quota"}, useful=["A", "B"])])
        self.assertEqual(result["common"], 1)
        self.assertEqual(result["missed"], [{"day": "2026-12-27", "id": "B", "reason": "quota"},
                                             {"day": "2026-12-27", "id": "D", "reason": "coverage"}])
        self.assertEqual(result["radar"]["repeats"], 1)
        self.assertEqual(result["ai_news_bot"]["useful"], 2)
        self.assertFalse(result["seven_days"])
