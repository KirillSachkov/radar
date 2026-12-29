import tempfile
import unittest
from pathlib import Path

from radar import Archive
from radar.models import Models, Route
from radar.search import Search
from tests.test_archive import packet


URL = "https://vectors.example/v1"
AT = "2026-12-28T10:00:00Z"
LATER = "2026-12-28T11:00:00Z"


class SearchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(Path(folder.name) / "radar.db")
        self.addCleanup(self.archive.db.close)
        self.archive.grant("A", "rss:demo")
        self.archive.grant("B", "rss:demo")
        self.archive.ingest(packet(items=[
            {"external_id": "a", "text": "Сбой обновления"},
            {"external_id": "b", "text": "Работа восстановлена"},
            {"external_id": "c", "text": "Сбой обновления"},
        ]))
        self.archive.ingest(packet(run="two", observed_at=LATER, items=[
            {"external_id": "b", "text": "Исправление обновления"}]))
        self.models = Models(self.archive)
        self.models.allow("A", "rss:demo", index=True)
        self.search = Search(self.models)

    def test_lexical_index_follows_cutoff_latest_edit_and_current_access(self):
        self.search.index("A", at=LATER)
        self.search.index("B", at=LATER)
        self.assertEqual(self.search.search("B", "сбой", at=AT), [])
        self.assertEqual(len(self.search.search("A", "сбой", at=AT)), 2)
        self.assertEqual(self.search.search("A", "исправление", at=AT), [])
        self.assertEqual(self.search.search("A", "работа", at=AT)[0]["version_id"], 2)
        self.assertEqual(self.search.search("A", "работа", at=LATER), [])
        self.assertEqual(self.search.search("A", "исправление", at=LATER)[0]["version_id"], 4)
        self.assertEqual(self.search.similar("A", 4, at=AT), [])
        self.assertEqual(len(self.search.similar("A", 4, at=LATER)), 2)
        self.archive.revoke("A", "rss:demo")
        self.assertEqual(self.search.search("A", "сбой", at=LATER), [])
        self.archive.grant("A", "rss:demo")
        self.models.allow("A", "rss:demo", index=True)
        self.assertEqual(self.search.search("A", "сбой", at=LATER), [])

    def vectors(self, model="vectors-v1"):
        def embed(route, body):
            self.calls.append(body["input"])
            return {"data": [{"embedding": [1, 0] if "Сбой" in body["input"] else [1, 0.1]}],
                    "usage": {"prompt_tokens": 2, "total_tokens": 2}}

        self.calls = []
        models = Models(self.archive, vectors=[
            Route(URL, model, "fixture", dimensions=2, input_price=1)
        ], transport=embed)
        models.allow("A", "rss:demo", providers=[URL], index=True)
        models.budgets(10000, {"A": 8000})
        return Search(models)

    def test_first_observation_controls_priority_and_embedding_charges(self):
        self.archive.grant("mixed", "mixed")
        for mode, text in (("archive", "older"), ("live", "fresh"), ("live", "older")):
            self.archive.ingest(packet(source="mixed", run=mode+text, mode=mode,
                                       items=[{"external_id": text, "text": text}]))
        search = self.vectors()
        search.models.allow("mixed", "mixed", providers=[URL], index=True)
        budget = search.estimate("mixed", at=AT)["ceiling"] // 2
        search.models.budgets(budget, {"mixed": budget})
        search.index("mixed", at=AT)
        self.assertEqual(self.calls, ["fresh"])
        search.models.budgets(1000, {"mixed": 1000})
        search.index("mixed", at=AT)
        self.assertEqual(self.calls, ["fresh", "older"])
        self.assertEqual([(row["mode"], row["cost"]) for row in search.models.usage("mixed")["stages"]],
                         [("archive", 2), ("live", 2)])

    def test_backlog_keeps_live_priority_across_bounded_batches(self):
        self.archive.ingest(packet(run="old", mode="archive",
                                   items=[{"external_id": "old", "text": "old"}]))
        search = self.vectors()
        for expected in (["Сбой обновления"], ["Работа восстановлена"], [], ["old"]):
            self.calls.clear()
            search.index("A", at=AT, batch_size=1)
            self.assertEqual(self.calls, expected)

    def test_budget_retry_wraps_live_batch_once_before_using_archive(self):
        self.archive.grant("mixed", "mixed")
        for mode, texts in (("live", ["l001", "l002", "l003", "l004", "l005"]),
                            ("archive", ["a001", "a002", "a003"])):
            self.archive.ingest(packet(source="mixed", run=mode, mode=mode,
                                       items=[{"external_id": t, "text": t} for t in texts]))
        search = self.vectors()
        search.models.allow("mixed", "mixed", providers=[URL], index=True)
        search.models.budgets(0, {"mixed": 0})
        self.assertEqual(search.index("mixed", at=AT, batch_size=4)["vectors"], {"budget": 4})

        # Each request reserves 52 and spends 2, so the top-up buys two vectors.
        search.models.budgets(54, {"mixed": 54})
        search.index("mixed", at=AT, batch_size=4)
        self.assertEqual(self.calls, ["l005", "l001"])

        search.models.budgets(1000, {"mixed": 1000})
        search.index("mixed", at=AT, batch_size=4)
        self.assertEqual(self.calls[2:], ["l004", "l002", "l003", "a001"])

    def test_embedding_cost_dedupe_per_rights_and_model_offline_neighbors(self):
        search = self.vectors()
        estimate = search.estimate("A", at=AT)
        self.assertEqual(estimate["requests"], 2)
        self.assertGreater(estimate["ceiling"], 4)
        self.assertFalse(self.calls)
        search.index("A", at=AT, mode="archive")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(search.estimate("A", at=AT)["requests"], 0)
        self.assertEqual(search.estimate("A", at=LATER)["requests"], 1)
        self.assertEqual(self.models.usage("A")["stages"][0]["mode"], "archive")
        self.assertEqual([r["version_id"] for r in search.similar("A", 1, at=AT)], [3, 2])
        self.assertEqual(search.similar("B", 1, at=AT), [])
        self.assertEqual(len(self.calls), 2)
        changed = self.vectors("v2")
        self.assertEqual(changed.estimate("A", at=AT)["requests"], 2)
        self.assertEqual(len(changed.similar("A", 1, at=AT)), 1)
        changed.index("A", at=LATER)
        self.assertEqual([r["version_id"] for r in changed.similar("A", 1, at=LATER)], [3, 4])
        self.assertNotIn("cosine", search.similar("A", 1, at=LATER)[1])
        search.index("A", at=AT)
        self.assertEqual(len(self.calls), 3)

    def test_erasure_purges_all_revisions_cached_vectors_and_preserves_neighbors(self):
        search = self.vectors()
        search.index("A", at=LATER)
        self.archive.erase("rss:demo", "b")
        self.assertEqual(self.archive.deletions(), [("rss:demo", "b")])
        self.assertEqual(search.search("A", "работа", at=AT), [])
        self.assertEqual(search.search("A", "исправление", at=LATER), [])
        self.assertEqual(search.similar("A", 2, at=AT), [])
        self.assertEqual(search.models.embed("A", 2, at=LATER)["status"], "denied")
        self.archive.ingest(packet(run="three", observed_at=LATER, items=[
            {"external_id": "b", "text": "Исправление обновления"},
            {"external_id": "d", "text": "Исправление обновления"},
        ]))
        self.assertEqual(self.archive.cursor("rss:demo"), "page2")
        self.assertEqual([o["external_id"] for o in self.archive.observations("B")], ["a", "c", "d"])
        self.assertEqual(search.estimate("A", at=LATER)["requests"], 1)
        search.index("A", at=LATER)
        self.assertEqual(search.similar("A", 4, at=LATER), [])
        self.assertEqual(search.search("A", "исправление", at=LATER)[0]["external_id"], "d")

    def test_budget_denial_keeps_lexical_and_replay_only_buys_missing_embeddings(self):
        search = self.vectors()
        search.models.budgets(1, {"A": 1})
        self.assertEqual(search.index("A", at=AT)["vectors"]["budget"], 3)
        self.assertFalse(self.calls)
        self.assertEqual(len(search.similar("A", 1, at=AT)), 1)
        search.models.budgets(10000, {"A": 8000})
        search.index("A", at=AT)
        self.assertEqual(len(search.similar("A", 1, at=AT)), 2)
        self.assertEqual(len(self.calls), 2)
        self.archive.revoke("A", "rss:demo")
        self.assertEqual(search.similar("A", 1, at=AT), [])
        self.archive.grant("A", "rss:demo")
        self.models.allow("A", "rss:demo", providers=[URL], index=True)
        self.assertEqual(search.estimate("A", at=AT)["requests"], 2)

    def test_quarantined_packets_cannot_restore_an_erased_message(self):
        original = packet(schema=9, items=[{"external_id": "b", "text": "old"},
                                           {"external_id": "d", "text": "safe"}])
        self.archive.ingest(original)
        self.archive.erase("rss:demo", "b")
        self.archive.ingest(dict(original, run="again"))
        for quarantined in self.archive.quarantine("A"):
            self.assertEqual(quarantined["items"], [{"external_id": "d", "text": "safe"}])

    def test_delayed_publication_is_excluded_before_release(self):
        search = self.vectors()
        self.archive.ingest(packet(run="early", items=[{"external_id": "early",
                            "text": "Ещё закрыто", "published_at": LATER}]))
        search.index("A", at=AT)
        self.assertNotIn("Ещё закрыто", self.calls)
        self.assertFalse(search.search("A", "закрыто", at=AT))
        search.index("A", at=LATER)
        self.assertEqual(len(search.search("A", "закрыто", at=LATER)), 1)

    def test_holdout_is_filtered_before_the_limit_in_both_indexes(self):
        search = self.vectors()
        self.archive.grant("A", "other")
        self.models.allow("A", "other", providers=[URL], index=True)
        self.archive.ingest(packet(source="other", items=[{"external_id": "j", "text": "Сбой"}]))
        search.index("A", at=AT)
        self.assertEqual(len(search.similar("A", 1, at=AT)), 3)
        self.assertEqual(len(search.similar("A", 1, at=AT, exclude_sources={"other"})), 2)
        self.assertEqual(search.similar("A", 5, at=AT, exclude_sources={"other"}), [])
        result = search.search("A", "сбой", at=AT, limit=1, exclude_sources={"rss:demo"})
        self.assertEqual(result[0]["external_id"], "j")
