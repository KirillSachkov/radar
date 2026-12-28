import unittest

from radar import Archive
from radar.events import Events

START = "2026-12-22T09:00:00Z"
NOW = "2026-12-28T10:00:00Z"


class EventTests(unittest.TestCase):
    def setUp(self):
        self.archive = Archive(":memory:")
        self.addCleanup(self.archive.db.close)
        self.events = Events(self.archive)

    def post(self, source, text, *, observed=START, published=START, mode="live", key="1", **fields):
        self.archive.grant("news", source)
        item = dict(external_id=key, text=text, published_at=published, **fields)
        self.archive.ingest(dict(schema=1, source=source, mode=mode, run=observed + key,
                                 adapter_revision="fixture", observed_at=observed, items=[item]))

    def timeline(self, at=NOW, **options):
        return self.events.timeline("news", at=at, **options)

    def test_roundup_has_separate_facts_and_translations_only_add_links(self):
        self.post("rss", "Вышел Orbit 2.1 и открыли доступ в Канаде. Сбой у Nebula.")
        release, access, outage = self.timeline()["changes"]
        self.assertEqual([(c["subject"], c["action"]) for c in (release, access, outage)],
                         [("orbit", "release"), ("orbit", "access"), ("nebula", "outage")])
        self.assertEqual(release["event_id"], access["event_id"])
        self.assertNotEqual(outage["event_id"], release["event_id"])
        self.assertEqual(access["scope"], "канаде")
        self.post("blog", "Orbit v2.1 released!", observed=NOW, published=NOW)
        again, _, _ = self.timeline()["changes"]
        self.assertEqual(again["assessment_key"], release["assessment_key"])
        self.assertEqual([e["source"] for e in again["evidence"]], ["rss", "blog"])
        self.assertEqual(again["evidence"][-1]["decision"], "repeat")

    def test_primary_release_and_delayed_feed_find_earliest_evidence(self):
        later = "2026-12-22T23:00:00Z"
        self.post("github", "Notes", title="acme/Orbit released v2.1",
                  metadata={"repo": "acme/Orbit", "tag": "v2.1"},
                  source_type="github", time_kind="publisher", observed=later)
        self.post("rss", "Вышла версия Orbit 2.1", published=NOW, observed=NOW)
        self.assertEqual(self.timeline(START)["changes"], [])
        release, = self.timeline()["changes"]
        self.assertEqual((release["event_at"], release["first_seen_at"]), (START, later))
        self.assertEqual(release["time_basis"], "github_release")
        self.assertEqual(release["delay_seconds"], 50400)
        self.assertFalse(release["urgent"])
        self.assertEqual(release["reason"], "expired")
        self.assertTrue(release["confirmed"])
        self.assertEqual(release["evidence"][1]["published_at"], NOW)
        self.assertEqual(release["evidence"][0]["observed_at"], later)
        self.assertIsNone(release["sent_at"])
        self.assertEqual(self.timeline(later)["changes"][0]["assessment_key"], release["assessment_key"])

    def test_only_confirmed_live_consequence_with_recent_precise_date_is_urgent(self):
        for attributes, reason in [
            ({"primary": True}, "fresh"),
            ({"primary": True, "mode": "archive"}, "archive"),
            ({"primary": True, "precision": "day"}, "imprecise_time"),
            ({"primary": True, "time_kind": "aggregator"}, "unknown_time"),
            ({"primary": True, "published": None}, "unknown_time"),
            ({"primary": True, "event_at": START}, "expired"),
            ({"primary": True, "event_at": "bad"}, "invalid_time"),
            ({"primary": True, "event_at": "2026-12-29T00:00:00Z"}, "future_event"),
            ({"event_at": NOW}, "unconfirmed"),
            ({}, "unknown_time"),
        ]:
            with self.subTest(reason=reason):
                with Archive(":memory:") as archive:
                    self.archive = archive
                    self.events = Events(archive)
                    self.post("status", "Сбой Orbit", published=attributes.pop("published", NOW),
                              observed=NOW, **attributes)
                    change, = self.timeline()["changes"]
                    self.assertEqual(change["reason"], reason)
                    self.assertEqual(change["urgent"], reason == "fresh")
                    self.assertFalse(self.timeline("2026-12-28T22:00:00.001Z")["changes"][0]["urgent"])

    def test_future_and_naive_time_are_not_accepted_as_past(self):
        self.post("site", "Orbit 2.1 released", published=NOW)
        self.assertEqual(self.timeline(START)["changes"], [])
        with self.assertRaises(ValueError):
            self.timeline("2026-12-28T10:00:00")

    def test_trending_never_doubles_as_release(self):
        for when in (START, NOW):
            self.post("chart", "Orbit 2.1 released", title="acme/Orbit", published=None, observed=when,
                      time_kind="chart", metadata={"trending_period": "daily"})
        finding, = self.timeline()["changes"]
        self.assertEqual((finding["action"], finding["reason"]), ("discovery", "chart"))
        self.assertFalse(finding["urgent"])
        self.assertIsNone(finding["event_at"])
        self.assertEqual([e["observed_at"] for e in finding["evidence"]], [START, NOW])

    def test_confirmed_recovery_and_another_outage_create_new_incident(self):
        repair = "2026-12-22T11:00:00Z"
        self.post("status", "Сбой Orbit", primary=True)
        self.post("status", "Orbit снова работает", observed=repair, published=repair, primary=True, key="2")
        self.post("status", "Сбой Orbit", observed=NOW, published=NOW, primary=True, key="3")
        self.post("blog", "Orbit outage", observed=NOW, published=NOW, event_at=START)
        down, up, again = self.timeline()["changes"]
        self.assertEqual(up["action"], "recovery")
        self.assertEqual(down["event_id"], up["event_id"])
        self.assertNotEqual(down["event_id"], again["event_id"])
        self.assertEqual(len(down["evidence"]), 2)
        self.assertTrue(again["urgent"])

    def test_promise_access_new_market_and_correction_are_linked(self):
        self.post("press", "Orbit 2.1 обещает открыть доступ в США.")
        self.post("press", "Orbit 2.1 открыл доступ в США.", observed="2026-12-23T09:00:00Z")
        self.post("press", "Orbit 2.1 открыл доступ в ЕС.", observed="2026-12-24T09:00:00Z")
        self.post("press", "Исправление: Orbit 2.1 пока недоступен в ЕС.", observed=NOW)
        promise, opened, region, correction = self.timeline()["changes"]
        self.assertEqual([promise["action"], opened["action"], region["action"], correction["action"]],
                         ["promise", "access", "access", "correction"])
        self.assertEqual(opened["event_id"], correction["event_id"])
        self.assertEqual([opened["scope"], region["scope"]], ["сша", "ес"])
        self.assertEqual(correction["previous_change_id"], region["change_id"])
        self.assertEqual(region["superseded_by"], correction["change_id"])
        self.assertEqual(self.timeline(START)["changes"][0]["action"], "promise")

    def test_native_groups_are_traceable_and_do_not_destroy_evidence(self):
        for index, title in enumerate(("Первый проект", "Второй проект", "Сбой", "Восстановление")):
            self.post("rss", title, title=title, key=str(index), source_url="https://site.invalid/",
                      links=["https://site.invalid/"], vector=[1, 0])
        self.post("media", None, media=[{"id": "m"}])
        result = self.timeline(horizon=True)
        self.assertEqual(len(result["changes"]), 4)
        group, = result["groups"]
        self.assertEqual(group["observation_ids"], [1, 2, 3, 4])
        self.assertEqual(len(group["change_ids"]), 4)
        self.assertEqual(group["decision"], "split")
        self.assertEqual(result["skipped"], [{"observation_id": 5, "reason": "no_text"}])
        self.assertTrue(result["candidates"])
        self.assertTrue(all(c["evidence"][0]["links"] for c in result["changes"]))

    def test_merge_split_and_undo_survive_restart_with_previous_ids(self):
        self.post("site", "Orbit version two")
        self.post("blog", "Orbit, вторая версия")
        left, right = self.timeline()["changes"]
        source, target = [c["evidence"][0]["fact_id"] for c in (left, right)]
        self.events.merge("news", source, target, at=NOW, reason="перевод")
        self.events = Events(self.archive)
        together, = self.timeline()["changes"]
        self.assertEqual(together["change_id"], right["change_id"])
        self.assertEqual(len(together["evidence"]), 2)
        self.assertEqual(self.timeline()["history"][0]["from_change"], left["change_id"])
        self.assertEqual(len(self.timeline(START)["changes"]), 2)
        self.events.split("news", source, at=NOW, reason="разные выпуски")
        self.assertEqual(len(self.timeline()["changes"]), 2)
        self.events.undo("news", at=NOW, reason="проверили")
        self.assertEqual(len(self.timeline()["changes"]), 1)
        self.events.undo("news", at=NOW, reason="откат")
        self.assertEqual(self.timeline()["changes"], [left, right])
        self.assertEqual([entry["action"] for entry in self.timeline()["history"]],
                         ["merge", "split", "undo", "undo"])
        with self.assertRaises(ValueError):
            self.events.merge("news", source, "missing", at=NOW, reason="неизвестно")

    def test_journal_and_evidence_follow_project_cutoff_revocation_and_erasure(self):
        self.post("secret", "Секретный проект", observed=NOW)
        self.post("public", "Публичная заметка")
        self.archive.grant("other", "public")
        public, secret = self.timeline()["changes"]
        ids = [c["evidence"][0]["fact_id"] for c in (secret, public)]
        with self.assertRaises(ValueError):
            self.events.merge("news", *ids, at=START, reason="будущее")
        self.events.merge("news", *ids, at=NOW, reason="частная причина")
        self.assertNotIn("частная", str(self.events.timeline("other", at=NOW)))
        self.assertEqual(self.timeline(exclude_sources=["secret"])["history"], [])
        self.archive.revoke("news", "secret")
        self.assertEqual(self.timeline()["changes"], [public])
        self.archive.grant("news", "secret")
        self.assertEqual(self.timeline()["history"], [])
        self.events.merge("news", *ids, at=NOW, reason="проверка")
        self.archive.erase("secret", "1")
        self.assertEqual(self.timeline()["history"], [])
        self.assertEqual(self.timeline()["changes"], [public])

    def test_editor_reuses_decision_across_later_retellings_but_not_access(self):
        self.post("github", "Release notes", source_type="github", time_kind="publisher",
                  title="acme/Orbit released v2.1", metadata={"repo": "acme/Orbit", "tag": "v2.1"})
        for source in ("rss", "tg1", "tg2", "tg3"):
            self.post(source, "Вышел Orbit 2.1")
        release, = self.events.pending("news", at=START, assessed=set())
        self.assertEqual(len(release["evidence"]), 5)
        assessed = {release["assessment_key"]}
        self.post("translation", "Orbit v2.1 released", published=NOW, observed=NOW)
        self.assertEqual(self.events.pending("news", at=NOW, assessed=assessed), [])
        self.post("access", "Orbit 2.1 доступен в ЕС", published=NOW, observed=NOW, primary=True)
        access, = self.events.pending("news", at=NOW, assessed=assessed)
        self.assertTrue(access["urgent"])
        self.assertEqual(release["event_id"], access["event_id"])
        times = {release["change_id"]: START, access["change_id"]: "2026-12-29T00:00:00Z"}
        first, second = self.timeline(sent=times)["changes"]
        self.assertEqual(first["sent_at"], START)
        self.assertIsNone(second["sent_at"])

    def test_prior_publication_and_retracted_statement_suppress_urgency(self):
        self.post("press", "Orbit 2.1 доступен в ЕС", published=NOW, observed=NOW, primary=True)
        self.post("blog", "Orbit 2.1 доступен в ЕС", published=START, observed=NOW)
        change, = self.timeline()["changes"]
        self.assertFalse(change["urgent"])
        self.assertEqual(change["reason"], "earlier_evidence")
        self.post("press", "Опровержение: Orbit 2.1 в ЕС.", observed=NOW, published=NOW, key="2")
        old, correction = self.timeline()["changes"]
        self.assertEqual(old["reason"], "superseded")
        self.assertEqual(self.events.pending("news", at=NOW, assessed=set()), [correction])

    def test_cli_replays_persistent_decisions_without_collection(self):
        import json
        from pathlib import Path
        import subprocess
        import sys
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.sqlite"
            with Archive(path) as archive:
                self.archive = archive
                self.post("site", "Example note")
                self.post("blog", "Пример")

            def command(*args):
                return json.loads(subprocess.check_output(
                    [sys.executable, "-m", "radar.events", "--db", str(path),
                     "--project", "news", "--at", NOW, *args], text=True))

            left, right = command()["changes"]
            args = [change["evidence"][0]["fact_id"] for change in (left, right)]
            merged = command("merge", *args, "--reason", "перевод")
            self.assertEqual(len(merged["changes"]), 1)
            self.assertEqual(command(), merged)
            self.assertEqual(command("undo", "--reason", "ошибка")["changes"], [left, right])

    def test_second_hand_outage_after_recovery_is_a_candidate_until_confirmed(self):
        self.post("status", "Сбой Orbit", primary=True)
        repair = "2026-12-22T11:00:00Z"
        self.post("status", "Сбой Orbit устранён", observed=repair, published=repair, primary=True, key="2")
        self.post("late", "У Orbit сбой", observed=NOW, published=NOW)
        down, repair, unclear = self.timeline()["changes"]
        self.assertEqual(repair["action"], "recovery")
        self.assertEqual(down["event_id"], repair["event_id"])
        self.assertEqual(unclear["reason"], "ambiguous_incident")
        self.assertEqual(self.events.pending("news", at=NOW,
                         assessed={down["assessment_key"], repair["assessment_key"]}), [])

    def test_ordinary_release_has_stable_identity_when_primary_arrives_late(self):
        self.post("channel", "Релиз Orbit 2.1, доступ открыт в ЕС")
        release, opened = self.timeline()["changes"]
        self.assertEqual(opened["action"], "access")
        self.post("github", "Release notes", source_type="github", observed=NOW,
                  title="acme/Orbit released v2.1", metadata={"repo": "acme/Orbit", "tag": "v2.1"})
        confirmed, access = self.timeline()["changes"]
        self.assertEqual(release["change_id"], confirmed["change_id"])
        self.assertTrue(confirmed["confirmed"])
        self.assertEqual(confirmed["event_id"], access["event_id"])

    def test_two_projects_with_same_repo_name_and_unknown_statements_stay_distinct(self):
        for repo in ["org/Orbit", "other/Orbit"]:
            self.post(repo, "Release notes", source_type="github", title=repo + " released v2.1",
                      metadata={"repo": repo, "tag": "v2.1"})
        self.post("news", "Обзор сервиса", title="Новости")
        self.post("blog", "Опыт интеграции", title="Новости")
        self.assertEqual(len(self.timeline()["changes"]), 4)

    def test_control_channel_and_its_preview_never_influence_selection(self):
        from radar.channels import confirm
        source = confirm(self.archive, "news", dict(
            id=5, evidence="https://t.me/heldout/1", reason="контроль", roles=["news"], control=True,
            public=True, collect=True, store=True, read=True))
        self.post(source, "Orbit outage", primary=True)
        self.post("telegram:preview:heldout:2026-12-01", "Изменение")
        self.post("other", "Orbit outage")
        visible, = self.events.pending("news", at=NOW, assessed=set())
        self.assertFalse(visible["confirmed"])
        self.assertEqual(len(visible["evidence"]), 1)
        self.assertEqual(self.timeline()["changes"], [visible])

    def test_numeric_github_tag_and_new_market_in_a_later_repost(self):
        self.post("github", "Release notes", source_type="github", observed=START,
                  title="demo/app released v2", metadata={"repo": "demo/app", "tag": "v2"})
        self.post("blog", "Вышел App v2. App v2 доступен в Японии.", observed=NOW, published=NOW)
        release, opened = self.timeline()["changes"]
        self.assertEqual(len(release["evidence"]), 2)
        self.assertEqual(release["event_id"], opened["event_id"])
        self.assertEqual(opened["scope"], "японии")

    def test_repeated_split_does_not_replace_preexisting_group(self):
        self.post("source", "Вышел Orbit 2.1")
        self.post("blog", "Orbit 2.1 released")
        first, second = [i["fact_id"] for i in self.timeline()["changes"][0]["evidence"]]
        self.events.split("news", first, at=NOW, reason="проверка")
        self.events.merge("news", second, first, at=NOW, reason="повтор")
        self.events.split("news", first, at=NOW, reason="исправление")
        self.assertEqual(len(self.timeline()["changes"]), 2)

    def test_denial_rumor_and_outage_followed_by_recovery_do_not_trigger_false_alerts(self):
        self.post("status", "Сбой Orbit. Orbit снова работает.", observed=NOW, published=NOW, primary=True)
        self.post("press", "Orbit не открыл доступ в ЕС.", observed=NOW, published=NOW, primary=True)
        self.post("press2", "По слухам, доступ открыт.", observed=NOW, published=NOW)
        outage, recovered, denied, rumor = self.timeline()["changes"]
        self.assertFalse(outage["urgent"])
        self.assertEqual(outage["superseded_by"], recovered["change_id"])
        self.assertNotEqual(denied["action"], "access")
        self.assertFalse(denied["urgent"])
        self.assertFalse(rumor["urgent"])
