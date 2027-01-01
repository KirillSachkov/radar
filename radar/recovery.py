"""Operator-only snapshots. Stage privately until integrity and access replay succeed."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from . import Archive
from .assessments import Assessments


def readonly(path):
    return path.resolve().as_uri() + "?mode=ro"


def replay(archive, latest):
    db = archive.db
    db.execute("ATTACH DATABASE ? AS journal", (readonly(latest),))
    original = db.execute("SELECT id, saved FROM installation").fetchone()
    current = db.execute("SELECT id, saved FROM journal.installation").fetchone()
    if not original[1] or current[0] != original[0] or current[1] < original[1]:
        raise ValueError("Нужна свежая копия журнала этой установки")
    tables = {r[0] for r in db.execute("SELECT name FROM journal.sqlite_master WHERE type='table'")}
    old = {r[0] for r in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
    for source, key in db.execute("SELECT * FROM journal.erased EXCEPT SELECT * FROM main.erased").fetchall():
        archive.erase(source, key)
    # A changed policy or channel role needs an operator's new grant.
    for table in ("grants", "model_policy", "channel_subscriptions"):
        if table in old:
            rows = db.execute(f"SELECT * FROM main.{table} EXCEPT SELECT * FROM journal.{table}").fetchall()
            for row in rows:
                archive.revoke(row[0], row[1])
    Assessments(archive)
    for name in ("delivery", "outputs", "desk", "pulse", "buzz"):
        db.executescript(Path(__file__).with_name(name+".sql").read_text())
    with db:
        if "api_clients" in old:
            db.execute("DELETE FROM api_clients")
        # These ledgers contain no publication bodies. Keep paid reservations and send keys,
        # even when the publication itself postdates the restored snapshot.
        logs = ("model_limits", "model_calls", "model_days", "model_usage", "model_profile_calls", "model_delay", "model_slots", "desk_slots",
                "output_log", "output_claims", "output_readers", "bot_settings", "bot_delivery", "bot_replies")
        for table in reversed(logs):
            db.execute(f"DELETE FROM main.{table}")
        for table in logs:
            if table in tables:
                db.execute(f"INSERT INTO main.{table} SELECT * FROM journal.{table}")
        if "bot_outages" in tables:
            db.execute("DELETE FROM main.bot_outages")
            db.execute("""INSERT INTO main.bot_outages SELECT o.* FROM journal.bot_outages o
                          JOIN main.grants USING(project,source)""")
        if "bot_cards" in tables:
            db.execute("""INSERT INTO main.bot_cards SELECT c.* FROM journal.bot_cards c
                          JOIN main.assessments USING(assessment_id)""")
        db.execute("DELETE FROM bot_recipients")
        db.execute("UPDATE bot_settings SET paused=1")
        db.execute("UPDATE bot_delivery SET status='unknown' WHERE status='sending'")
        db.execute("UPDATE bot_delivery SET status='paused' WHERE status IN ('pending','awaiting_assessment')")
        db.execute("UPDATE model_limits SET ceiling=0")
        db.execute("UPDATE installation SET saved=0,policy=NULL")
    db.execute("DETACH DATABASE journal")


def copy_database(source, destination, journal=None):
    if any(Path(str(destination)+suffix).exists() for suffix in ("", "-wal", "-shm", "-journal", ".outputs")):
        raise FileExistsError("Нужен новый путь для копии")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        path = Path(temp) / "copy.db"
        path.touch(mode=0o600)
        with closing(sqlite3.connect(readonly(source), uri=True)) as src, closing(sqlite3.connect(path)) as out:
            src.backup(out)
        with Archive(path) as archive:
            db = archive.db
            if journal:
                replay(archive, journal)
            else:
                with db:
                    if not db.execute("UPDATE installation SET saved=? WHERE saved=0", (time.time_ns(),)).rowcount:
                        raise ValueError("Для новой резервной копии нужен рабочий архив")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("Не пройдена проверка целостности")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        os.link(path, destination)
    return dict(integrity="ok", restored=journal is not None, bytes=destination.stat().st_size)
