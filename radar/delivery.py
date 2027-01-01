"""Transactional handoff from the editor to one recipient's outbox."""
import json
import re
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .archive import encode
from .assessments import Assessments
from .comparison import contaminated
from .channels import excluded
from .events import Events, moment


class Rejected(Exception):
    """Telegram explicitly rejected the request before accepting the message."""


class Later(Rejected):
    """The message did not reach Telegram at all. The same card may go out on a later pass."""


DEFAULTS = dict(timezone="Europe/Moscow", slots=["10:00", "18:00"],
                quiet=["23:00", "09:00"], digest_limit=5, urgent_limit=2)


def validate(options, stream=False):
    if (set(options) != set(DEFAULTS) or not options["slots"] or len(options["quiet"]) != 2
            or any(type(options[k]) is not int or options[k] < 0 for k in ("digest_limit", "urgent_limit"))):
        raise ValueError("Проверьте расписание и лимиты")
    if len(set(options["slots"])) != len(options["slots"]) or len(options["slots"]) > 6:
        raise ValueError("Нужно от одного до шести разных времён")
    ZoneInfo(options["timezone"])
    for value in [*options["slots"], *options["quiet"]]:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("Время в формате ЧЧ:ММ")
    for value in options["slots"]:
        if not stream and quiet(options, time.fromisoformat(value)):
            raise ValueError(f'{value} попадает в тишину {"–".join(options["quiet"])}, подборка не придёт')
    return options


def quiet(options, now):
    start, end = options["quiet"]
    clock = now.strftime("%H:%M")
    return start <= clock < end if start <= end else clock >= start or clock < end


def schedule(options, now):
    times = (datetime.combine(now.date()+timedelta(days=d), time.fromisoformat(t), now.tzinfo)
             for d in (-1, 0, 1, 2) for t in options["slots"])
    slots = sorted({slot for slot in times if not quiet(options, slot)})
    return (max((s for s in slots if s <= now), default=None),
            min((s for s in slots if s > now), default=None))


class Delivery:
    stream = False                   # cards leave at once, at any hour and in any number
    grace = timedelta(minutes=5)     # how late a planned digest may still start
    late = 60                        # seconds after the slot a card may still join it
    max_age = timedelta(days=1)      # since the event was first seen

    def __init__(self, archive, project, user_id, transport, *, authorized=None, **settings):
        if not project or type(user_id) is not int or user_id < 1:
            raise ValueError("Нужны проект и ID пользователя")
        self.archive = archive
        self.project = project
        self.user_id = user_id
        self.scope = (project, user_id)
        self.transport = transport
        self.extra_check = authorized
        self.store = Assessments(archive)
        self.events = Events(archive)
        self.db = archive.db
        self.db.executescript(Path(__file__).with_suffix(".sql").read_text())
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO bot_settings(project,recipient,settings) VALUES (?,?,?)",
                            (*self.scope, encode(DEFAULTS)))
            if settings:
                self.configure(**settings)

    def authorized(self, project, user):
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='installation'").fetchone():
            if not self.db.execute("""
                SELECT 1 FROM installation,bot_recipients WHERE saved=0 AND policy IS NOT NULL
                AND project=? AND recipient=?""", (project, user)).fetchone():
                return False
        return self.extra_check is None or self.extra_check(project, user)

    def require_access(self):
        if not self.authorized(*self.scope):
            raise PermissionError("Получатель не разрешён")

    def _settings(self):
        return self.db.execute("SELECT * FROM bot_settings WHERE project=? AND recipient=?", self.scope).fetchone()

    def configure(self, **settings):
        self.require_access()
        with self.db:
            config = validate({**json.loads(self._settings()["settings"]), **settings}, self.stream)
            self.db.execute("UPDATE bot_settings SET settings=? WHERE project=? AND recipient=?",
                            (encode(config), *self.scope))

    def pause(self, paused):
        self.require_access()
        with self.db:
            self.db.execute("UPDATE bot_settings SET paused=? WHERE project=? AND recipient=?",
                            (paused, *self.scope))
            if paused:
                self.db.execute("UPDATE bot_delivery SET status='paused' WHERE project=? AND recipient=? "
                                "AND status IN ('pending','awaiting_assessment')", self.scope)

    def on_saved(self, edition, selected):
        if edition["project"] != self.project or edition["mode"] != "live":
            return
        if not self.db.in_transaction:
            raise RuntimeError("Нужна транзакция редактора")
        self.require_access()
        state = "paused" if self._settings()["paused"] else "pending"
        for item in selected:
            if item["status"] != "selected" or item["project"] != self.project or item["mode"] != "live":
                continue
            row = self.db.execute("""
                INSERT INTO bot_delivery(project,recipient,change_id,queued,urgent,status)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(project,recipient,change_id) DO UPDATE SET
                    urgent=CASE WHEN status='pending' THEN max(urgent,excluded.urgent) ELSE excluded.urgent END,
                    queued=CASE WHEN status='pending' THEN queued ELSE excluded.queued END,
                    status=excluded.status
                WHERE status IN ('pending','awaiting_assessment') RETURNING id""",
                (*self.scope, item["change_id"], moment(edition["at"]).timestamp(), item["urgent"], state)).fetchone()
            if row:
                self.db.execute("INSERT OR IGNORE INTO bot_cards VALUES (?,?)", (row[0], item["assessment_id"]))

    def hidden(self):
        return contaminated(self.archive, self.project)

    def changes(self, rows, at):
        """The events behind the queue as they are known now."""
        held = excluded(self.archive, self.project, role="news")
        return {c["change_id"]: c for c in self.events.timeline(
            self.project, at=at, exclude_sources=held)["changes"]}

    def _cards(self, key):
        hidden = self.hidden()
        return [json.loads(row[0]) for row in self.db.execute("""
            SELECT snapshot,assessment_id FROM bot_cards JOIN assessments USING(assessment_id)
            WHERE delivery=? AND project=? ORDER BY bot_cards.rowid""", (key, self.project)) if row[1] not in hidden]

    def line(self, rows, at):
        """The part of the queue that leaves now, in its order."""
        return rows

    def status(self, *, at):
        self.require_access()
        row = self._settings()
        settings = json.loads(row["settings"])
        now = moment(at).astimezone(ZoneInfo(settings["timezone"]))
        _, upcoming = schedule(settings, now)
        counts = dict(self.db.execute("""
            SELECT status,count(*) FROM bot_delivery WHERE project=? AND recipient=? GROUP BY status""", self.scope))
        oldest = self.db.execute("""SELECT min(queued) FROM bot_delivery WHERE project=? AND recipient=?
                                    AND status='pending'""", self.scope).fetchone()[0]
        review = []
        for record in self.db.execute("""
                SELECT id,status,attempted FROM bot_delivery WHERE project=? AND recipient=?
                AND status IN ('failed','unknown') ORDER BY id""", self.scope):
            cards = self._cards(record["id"]) if self.authorized(*self.scope) else []
            summary = cards[0]["change"]["summary"][:200] if cards else "Недоступно"
            review.append(dict(id=record["id"], status=record["status"], summary=summary,
                               attempted=datetime.fromtimestamp(record["attempted"], timezone.utc).isoformat()))
        return dict(**settings, unknown=[r["id"] for r in review if r["status"] == "unknown"],
                    failed=[r["id"] for r in review if r["status"] == "failed"],
                    queue_age=max(0, int(now.timestamp()-oldest)) if oldest is not None else 0,
                    review=review, paused=bool(row["paused"]), delivery=counts,
                    next_at=upcoming.isoformat() if upcoming else None,
                    urgent_left=self._left(settings, now, True))

    def _left(self, settings, now, urgent):
        slot, _ = schedule(settings, now)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) if urgent else slot
        used, = self.db.execute("""
            SELECT count(*) FROM bot_delivery WHERE project=? AND recipient=? AND urgent=?
            AND status IN ('sent','sending','unknown') AND attempted>=?""",
            (*self.scope, urgent, start.timestamp())).fetchone()
        return max(0, settings["urgent_limit" if urgent else "digest_limit"] - used)

    def _claim(self, row, change, at):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self._settings()
            settings = json.loads(current["settings"])
            now = moment(at).astimezone(ZoneInfo(settings["timezone"]))
            slot, _ = schedule(settings, now)
            if current["paused"] or not self.stream and quiet(settings, now):
                return
            if not self.stream and not row["urgent"] and (not slot or now-slot >= self.grace
                                      or row["queued"] > slot.timestamp()+self.late):
                return
            cards = self._cards(row["id"])
            if not change:
                status = "revoked"
            elif not cards:
                # Evidence was withdrawn, but the event still has an authorized source.
                status = "awaiting_assessment"
            elif ("superseded_by" in change or change["mode"] != "live" or
                  (row["urgent"] and not change["urgent"]) or
                  moment(at)-moment(change["first_seen_at"]) > self.max_age):
                status = "expired"
            elif not self.stream and not self._left(settings, now, row["urgent"]):
                status = "quota"
            else:
                status = "sending"
            updated = self.db.execute("""
                UPDATE bot_delivery SET status=?, attempted=? WHERE id=? AND status='pending'""",
                (status, now.timestamp(), row["id"]))
            if updated.rowcount and status == "sending":
                return cards

    def reconcile(self, delivery, *, received):
        self.require_access()
        if type(received) is not bool:
            raise ValueError("Укажите подтверждённый результат")
        with self.db:
            changed = self.db.execute("""
                UPDATE bot_delivery SET status=? WHERE id=? AND project=? AND recipient=?
                AND status IN ('unknown','failed')""",
                ("sent" if received else "pending", delivery, *self.scope))
            if not changed.rowcount:
                raise ValueError("Нет такой отправки для сверки")

    def tick(self, *, at):
        if not self.authorized(*self.scope):
            return
        # A dead worker may have submitted the request. Never requeue on lease expiry.
        with self.db:
            self.db.execute("""
                UPDATE bot_delivery SET status='unknown' WHERE project=? AND recipient=?
                AND status='sending' AND attempted<=?""", (*self.scope, moment(at).timestamp()-120))
        current = self._settings()
        settings = json.loads(current["settings"])
        now = moment(at).astimezone(ZoneInfo(settings["timezone"]))
        if current["paused"] or not self.stream and quiet(settings, now):
            return
        slot, _ = schedule(settings, now)
        due = self.stream or slot is not None and now-slot < self.grace
        rows = self.db.execute("""
            SELECT * FROM bot_delivery WHERE project=? AND recipient=? AND status='pending'
            AND queued<=? AND (urgent OR ?) ORDER BY urgent DESC,id""",
            (*self.scope, now.timestamp(), due)).fetchall()
        rows = self.line(rows, at)
        if not rows:
            return
        changes = self.changes(rows, at)
        for row in rows:
            if not self.authorized(*self.scope):
                return
            cards = self._claim(row, changes.get(row["change_id"]), at)
            if cards:
                message_id = None
                try:
                    payload = self.message(cards, urgent=row["urgent"])
                    self.require_access()
                    if self.stream and quiet(settings, now):
                        payload["disable_notification"] = True
                    response = self.transport("sendMessage", payload)
                    message_id = response.get("message_id") if isinstance(response, dict) else None
                    status = "sent" if type(message_id) is int else "unknown"
                except PermissionError:
                    status = "revoked"
                except Later:
                    status = "pending"
                except Rejected:
                    status = "failed"
                except OSError:
                    status = "unknown"
                with self.db:
                    self.db.execute("""
                        UPDATE bot_delivery SET status=?, message_id=? WHERE id=? AND status='sending'""",
                        (status, message_id, row["id"]))
                # In the stream the next card would hide whether this one has arrived.
                if status == "pending" or self.stream and status == "unknown":
                    return
