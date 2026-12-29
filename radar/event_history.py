"""Append-only grouping decisions. An edit disappears with any source it depended on."""
from collections import defaultdict
from pathlib import Path

from .archive import digest, utc


def active(history):
    undone = {entry["undoes"] for entry in history}
    return [entry for entry in history if not entry["undoes"] and entry["id"] not in undone]


def apply_edits(changes, history):
    for entry in active(history):
        owners = {item["fact_id"]: key for key, change in changes.items() for item in change["evidence"]}
        source = owners[entry["subject_fact"]]
        target = owners[entry["target_fact"]]
        if source == target and entry["action"] == "merge":
            continue
        change = changes[source]
        if entry["action"] == "merge":
            moved = change["evidence"]
            del changes[source]
        else:
            target = entry["to_change"]
            moved = [i for i in change["evidence"] if i["fact_id"] == entry["subject_fact"]]
            change["evidence"] = [i for i in change["evidence"] if i not in moved]
            if not change["evidence"]:
                del changes[source]
            changes[target] = dict(moved[0]["fact"], event_id=target, change_id=target, evidence=[])
        for item in moved:
            item["decision"] = entry["action"]
        changes[target]["evidence"].extend(moved)
        changes[target]["evidence"].sort(key=lambda i: (i["observed_at"].rstrip("Z"), i["observation_id"]))


class History:
    def __init__(self, archive):
        self.archive = archive
        self.db = archive.db
        self.db.executescript(Path(__file__).with_name("events.sql").read_text())

    def history(self, project, at, visible):
        inputs = defaultdict(set)
        for row in self.db.execute("SELECT edit, fact FROM event_inputs WHERE project=?", (project,)):
            inputs[row["edit"]].add(row["fact"])
        return [dict(row) for row in self.db.execute("""
            SELECT * FROM event_edits WHERE project=? AND rtrim(at,'Z')<=? ORDER BY id""",
            (project, utc(at).rstrip("Z"))) if inputs[row["id"]] <= visible]

    def merge(self, project, source, target, *, at, reason):
        self._edit(project, "merge", source, target, at, reason)

    def split(self, project, source, *, at, reason):
        self._edit(project, "split", source, source, at, reason)

    def undo(self, project, *, at, reason):
        self._edit(project, "undo", None, None, at, reason)

    def _edit(self, project, action, source, target, at, reason):
        at = utc(at)
        if not reason.strip():
            raise ValueError("Укажите основание")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM event_edits WHERE project=? AND rtrim(at,'Z')>?",
                               (project, at.rstrip("Z"))).fetchone():
                raise ValueError("Нельзя менять прошлое")
            report = self.timeline(project, at=at)
            items = {i["fact_id"]: change for change in report["changes"] for i in change["evidence"]}
            undoes = None
            if action == "undo":
                previous = active(report["history"])
                if not previous:
                    raise ValueError("Нет решения для отмены")
                record = previous[-1]
                undoes = record["id"]
                source, target = record["subject_fact"], record["target_fact"]
                start, end = record["to_change"], record["from_change"]
            else:
                if source not in items or target not in items:
                    raise ValueError("Факт недоступен")
                start, end = items[source]["change_id"], items[target]["change_id"]
                if action == "merge" and start == end:
                    raise ValueError("Факты уже объединены")
                if action == "split":
                    if len({i["fact_id"] for i in items[source]["evidence"]}) == 1:
                        raise ValueError("Факт уже отделён")
                    end = digest([project, source, start, "split"])
            edit = self.db.execute("""
                INSERT INTO event_edits(project,at,action,reason,from_change,to_change,subject_fact,target_fact,undoes)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (project, at, action, reason, start, end, source, target, undoes)).lastrowid
            self.db.executemany("INSERT OR IGNORE INTO event_inputs VALUES (?,?,?,?,?)",
                                [(edit, project, i["source"], i["observation_id"], i["fact_id"])
                                 for key in (source, target) for i in items[key]["evidence"]])
