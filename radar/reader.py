"""The owner's Telegram chat over the desk: short cards, marks in place, plain answers why."""
from datetime import timedelta
from html import escape
import json
import re
from statistics import median
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .archive import utc
from .bot import Bot
from .buzz import Buzz, allowed, loud, parts, told
from .delivery import Later, Rejected
from .events import moment
from .scheduler import Scheduler

MARKS = {"like": "👍 Нравится", "miss": "👎 Не нравится", "repeat": "Повтор", "late": "Старое",
         "known": "Уже знал", "write": "Напишу пост"}      # the last two only under older cards
TOAST = {"like": "Учту: такого побольше", "miss": "Учту: такого поменьше", "repeat": "Учту: это уже было",
         "late": "Учту: новость опоздала", "known": "Учту: эту новость ты уже знал"}
LEVELS = {"urgent": "🚨 Срочно", "strong": "🔥 Важное", "news": "📰 Новость"}
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
LATE = 1800         # seconds after which urgent news is not urgent: it comes in its turn and without a sound
HEARD = 2 * 86400   # seconds after which a card no longer follows the channels
PROBES = 10         # numbers without a message after which an unconfirmed card is not looked for further


def safe(url):
    return isinstance(url, str) and urlsplit(url).scheme in ("https", "http") and bool(urlsplit(url).hostname)


def anchor(url, label):
    return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>' if safe(url) else escape(label)


class Reader(Bot):
    stream = True
    max_age = timedelta(days=2)
    gap = 900           # seconds between messages when several cards are ready
    listened = None

    def hidden(self):
        return set()

    def pause(self, paused):
        super().pause(paused)
        if not paused:
            with self.db:
                self.db.execute("UPDATE bot_delivery SET status='pending' WHERE project=? AND recipient=? AND status='paused'", self.scope)

    def tick(self, *, at):
        with self.db:
            # What an outage held back is no longer urgent. It comes without a sound.
            self.db.execute("""UPDATE bot_delivery SET urgent=0 WHERE project=? AND recipient=? AND urgent
                               AND status='pending' AND queued<?""", (*self.scope, moment(at).timestamp() - LATE))
            # Separate ideas came before the stream.
            self.db.execute("""UPDATE bot_delivery SET status='expired' WHERE project=? AND recipient=? AND status='pending' AND id IN (
                               SELECT delivery FROM bot_cards JOIN assessments USING(assessment_id)
                               WHERE json_extract(snapshot,'$.profile')='ideas')""", self.scope)
        if self.authorized(*self.scope) and self.settle(at):
            super().tick(at=at)
            self.listen(at)
            self.warn(at)

    def line(self, rows, at):
        """Fresh urgent cards leave at once. Of all the others one leaves at a time, `gap` after the last message.

        Whatever held the queue back – the money, a failure, a pause – it comes evenly and not as a pile."""
        now = moment(at).timestamp()
        cards = {row["id"]: job for row in rows for job in self._cards(row["id"])[:1]}
        places = {job["assessment_id"]: place for place, job in cards.items()}

        def story(place):
            """The waiting cards of a story up to this one: it opens before its continuation."""
            found = []
            while place and place not in found:
                found.insert(0, place)
                place = places.get(cards[place].get("card", {}).get("before"))
            return found

        # `urgent` of the queue is about the sound and goes out with time. The place in the queue stays.
        order = sorted(cards, key=lambda place: (not cards[place]["change"]["urgent"], place))
        ahead = [one for row in rows if row["urgent"] and row["id"] in cards
                 and now - moment(cards[row["id"]]["change"]["first_seen_at"]).timestamp() < LATE for one in story(row["id"])]
        last, = self.db.execute("""SELECT max(attempted) FROM bot_delivery WHERE project=? AND recipient=?
                                   AND status IN ('sent','sending','unknown')""", self.scope).fetchone()
        if order and not ahead and (last is None or now - last >= self.gap):
            ahead = story(order[0])[:1]
        found = {row["id"]: row for row in rows}
        # A withdrawn card is closed without a message, so it does not wait.
        return [found[place] for place in dict.fromkeys(ahead)] + [row for row in rows if row["id"] not in cards]

    warned_at = None

    def warn(self, at):
        now = moment(at)
        if self._settings()["paused"] or self.warned_at and now - self.warned_at < timedelta(minutes=1):
            return
        self.warned_at = now
        if self.db.execute("""SELECT 1 FROM bot_delivery WHERE project=? AND recipient=?
                              AND status IN ('sending','unknown') AND attempted>?""",
                           (*self.scope, now.timestamp() - 900)).fetchone():
            return
        health = Scheduler(self.archive, clock=now.timestamp).health(self.project)
        broken = [r for r in health if r["mode"] == "live" and r["warning"] and r["lag"] >= 1800]
        if not broken:
            return
        # Reserve before transport. A lost Telegram response must not start a flood.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not self.authorized(*self.scope) or self._settings()["paused"]:
                return
            failed = []
            for row in broken:
                if self.db.execute("""INSERT INTO bot_outages
                        SELECT ?,?,?,? WHERE EXISTS(SELECT 1 FROM grants WHERE project=? AND source=?)
                        ON CONFLICT(project,recipient,source) DO UPDATE SET gap=excluded.gap
                        WHERE gap!=excluded.gap""",
                        (*self.scope, row["source"], row["gap_since"], self.project, row["source"])).rowcount:
                    failed.append(row)
        if not failed:
            return
        names = ", ".join(escape(r["source"].removeprefix("feed:")) for r in failed[:12])
        more = f" и ещё {len(failed)-12}" if len(failed) > 12 else ""
        try:
            response = self.transport("sendMessage", self._reply(
                f"Радар не может прочитать источники уже полчаса или дольше – {names}{more}."))
        except Rejected:
            with self.db:
                self.db.executemany("""DELETE FROM bot_outages
                    WHERE project=? AND recipient=? AND source=? AND gap=?""",
                    [(*self.scope, r["source"], r["gap_since"]) for r in failed])
            return
        except OSError:
            return
        self.note(response, at)

    def listen(self, at):
        """Channels write and details come after the news. The card itself then tells of them, without a new message."""
        if self.listened and moment(at) - self.listened < timedelta(minutes=1) or self._settings()["paused"]:
            return
        self.listened = moment(at)
        view = Buzz(self.db, self.project).look(at)
        rows = self.db.execute("""SELECT id,message_id FROM bot_delivery WHERE project=? AND recipient=? AND status='sent'
                                  AND message_id>0 AND attempted>=? ORDER BY id""",
                               (*self.scope, moment(at).timestamp() - HEARD)).fetchall()
        jobs = [(row, job) for row in rows for job in self._cards(row["id"])[:1] if job["profile"] == "desk" and "card" in job]
        bounds = parts([job for _, job in jobs])
        for row, job in jobs:
            key, card = job["assessment_id"], job["card"]
            voices = view.about([job.get("event")], {key}, **bounds[key])
            known = allowed(self.db, self.project, card["buzz"])["channels"] if card.get("buzz") else ()
            louder = loud(voices) and len(voices["channels"]) > len(known)
            more = len(card.get("more", []))
            if not louder and more <= card.get("shown", 0):
                continue
            if louder:
                card["buzz"] = voices
            message = self.message([job], at=at)
            try:
                self.transport("editMessageText", {name: message[name] for name in message if name in (
                    "chat_id", "text", "parse_mode", "reply_markup", "link_preview_options", "disable_web_page_preview")}
                    | dict(message_id=row["message_id"]))
            except Later:
                return
            except Rejected:
                pass                # Deleted or too old: asking again changes nothing
            except OSError:
                return
            with self.db:
                if louder:
                    self.db.execute("UPDATE assessments SET snapshot=json_set(snapshot,'$.card.buzz',json(?)) WHERE assessment_id=?",
                                    (json.dumps(voices, ensure_ascii=False), job["assessment_id"]))
                if more:
                    self.db.execute("UPDATE assessments SET snapshot=json_set(snapshot,'$.card.shown',?) WHERE assessment_id=?",
                                    (more, job["assessment_id"]))

    def settle(self, at):
        """Find out whether a card without an answer has reached the chat: neither lost nor sent twice.

        Nothing else leaves until that is known, or until the search has failed for a quarter of an hour."""
        now = moment(at).timestamp()
        for row in self.db.execute("""
                SELECT * FROM bot_delivery WHERE project=? AND recipient=? AND attempted>? AND status IN ('unknown','sending')
                ORDER BY id""", (*self.scope, now - self.max_age.total_seconds())).fetchall():
            if not self.db.execute("SELECT 1 FROM bot_delivery WHERE id=? AND status IN ('unknown','sending')", (row["id"],)).fetchone():
                continue        # The search for another card has met it
            age = now - row["attempted"]
            if age < (60 if row["status"] == "unknown" else 120):
                return False
            cards = self._cards(row["id"])
            found = self.locate(row, cards[0], at) if cards else 0
            if found is None:
                if age < 900:
                    return False
                continue        # The card stays in the settings as unconfirmed
            with self.db:
                self.db.execute("UPDATE bot_delivery SET status=?,message_id=? WHERE id=? AND status IN ('unknown','sending')",
                                ("sent" if found else "pending", found or None, row["id"]))
        return True

    def locate(self, row, job, at):
        """The number of a card in the chat, 0 when it is not there, None when Telegram does not tell.

        Telegram numbers the messages of a chat in order. The buttons of the card are set again on the numbers after
        the last one known before it. Telegram returns the message it changed, and its text tells whose it is:
        this card, another one without an answer, or something else."""
        known = """SELECT message_id,at FROM bot_replies WHERE project=? AND recipient=?
                   UNION SELECT message_id,attempted FROM bot_delivery WHERE project=? AND recipient=? AND message_id>0"""
        numbers = self.db.execute(known, self.scope * 2).fetchall()
        taken = {n for n, _ in numbers}
        number, missing = max((n for n, when in numbers if when <= row["attempted"]), default=0), 0
        rows = self.keyboard(job["assessment_id"][:32], at)
        others = {other: cards[0] for other, in self.db.execute("""
            SELECT id FROM bot_delivery WHERE project=? AND recipient=? AND status IN ('unknown','sending') AND id<>?""",
            (*self.scope, row["id"])).fetchall() if (cards := self._cards(other))}

        def shows(text, job):
            # A list of news has the title too, but not at the top and without the story.
            return job["card"]["title"] in text.split("\n")[:2] and job["card"]["what"] in text

        def put(rows):
            return self.transport("editMessageReplyMarkup", dict(
                chat_id=self.user_id, message_id=number, reply_markup=dict(inline_keyboard=rows)))

        for number in range(number + 1, number + 200):
            if missing == PROBES:
                return 0
            if number in taken:
                continue
            try:
                try:
                    answer = put(rows)
                except Rejected as refusal:
                    if "not modified" not in str(refusal):
                        raise
                    # The buttons are there, perhaps since a search that broke off. Only the text tells whose message it is.
                    answer = put(rows[:1])
                    put(rows)
                if not isinstance(answer, dict):
                    return None
                text = answer.get("text") or ""
                if shows(text, job):
                    return number
                other = next((key for key, card in others.items() if shows(text, card)), None)
                # Marks under another message must not go to this card.
                put(self.keyboard(others[other]["assessment_id"][:32], at) if other else [])
                if other:
                    with self.db:
                        self.db.execute("UPDATE bot_delivery SET status='sent',message_id=? WHERE id=?", (number, other))
                else:
                    self.note(dict(message_id=number), at)
            except Later:
                return None
            except Rejected as refusal:
                if "not found" in str(refusal):
                    missing += 1
                elif "can't be edited" not in str(refusal):
                    return None         # An answer nobody expected proves nothing
            except OSError:
                return None
        return None

    def note(self, response, at):
        """Remember the number of a reply, so that it is not taken for a lost card."""
        if isinstance(response, dict) and type(response.get("message_id")) is int:
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO bot_replies VALUES (?,?,?,?)",
                                (*self.scope, response["message_id"], moment(at).timestamp()))

    def delays(self, at):
        """Seconds from the moment Radar saw a story to the moment its message left, over a day."""
        found = sorted(row[0] - moment(row[1]).timestamp() for row in self.db.execute("""
            SELECT d.attempted,json_extract(a.snapshot,'$.change.first_seen_at') FROM bot_delivery d
            JOIN bot_cards c ON c.delivery=d.id JOIN assessments a USING(assessment_id)
            WHERE d.project=? AND d.recipient=? AND d.status='sent' AND d.attempted>=? AND json_extract(a.snapshot,'$.profile')='desk'""",
            (*self.scope, moment(at).timestamp() - 86400)))
        return dict(sent=len(found), median=round(median(found)), worst=round(found[-1])) if found else dict(sent=0)

    def changes(self, rows, at):
        # A withdrawn source removes the card itself, so the card is the evidence.
        return {row["change_id"]: cards[0]["change"] for row in rows if (cards := self._cards(row["id"]))}

    # Text

    def zone(self):
        return ZoneInfo(json.loads(self._settings()["settings"])["timezone"])

    def happened(self, job):
        main = job["change"]["evidence"][0]
        return self.when(main["published_at"], main.get("whole_day"))

    def when(self, stamp, whole_day=False):
        local = moment(stamp) if whole_day else moment(stamp).astimezone(self.zone())
        return f"{local.day} {MONTHS[local.month-1]}" + ("" if whole_day else f", {local:%H:%M}")

    def _reply(self, text, *, urgent=False, rows=None):
        return dict(chat_id=self.user_id, text=text, parse_mode="HTML", disable_notification=not urgent,
                    link_preview_options={"is_disabled": True}, reply_markup=dict(inline_keyboard=rows or []))

    def active(self, key, at):
        return {m["action"] for m in self.feedback.list(*self.actor, at=at) if m["assessment_id"].startswith(key)}

    def keyboard(self, key, at):
        active = self.active(key, at)
        if "write" in active:
            active.add("like")

        def button(mark):
            on = mark in active
            return dict(text=("✓ " if on else "") + MARKS[mark], callback_data=("undo-" if on else "") + f"{mark} {key}")

        return [[button("like"), button("miss")], [button("repeat"), button("late"), dict(text="Почему здесь", callback_data="why " + key)]]

    def heading(self, job):
        """What kind of news it is, before a word of it is read."""
        card, tool = job["card"], job["purpose"] == "tools"
        level = job.get("level") or ("urgent" if job["urgent"] else "news")
        if card.get("article"):
            marks = ([LEVELS[level]] if level != "news" else []) + ["📝 Главное из статьи"]
        elif tool:
            marks = ["🛠 Инструмент"] if level == "news" else [LEVELS[level], "Инструмент"]
        else:
            marks = [LEVELS[level]]
        return " · ".join(marks + ["Продолжение"] * bool(card.get("before")) + ["⚠️ Не подтверждено"] * bool(card.get("doubt")))

    def card(self, job):
        card, evidence = job["card"], job["change"]["evidence"]
        others = len({e["source_url"] for e in evidence}) - 1
        tool = job["purpose"] == "tools"
        lines = [f'{self.heading(job)}\n<b>{escape(card["title"])}</b>']
        if card.get("before") and not self.first(job) and (old := self.store.get(self.project, card["before"])):
            lines.append(f'Раньше приходило: «{escape(old["card"]["title"])}»')
        if card.get("finding"):
            lines.append(f'<b>Почему сейчас:</b> {escape(card["finding"])}')
        if card["what"]:
            lines.append(escape(card["what"]))
        for more in card.get("more", []):
            lines.append(f'<b>Дополнено {moment(more["at"]).astimezone(self.zone()):%H:%M}:</b> {escape(more["text"])} {anchor(more["url"], "Источник")}')
        lines.append(f'<b>{"Задача" if tool else "Чем полезно"}:</b> {escape(card["why"])}')
        if card.get("try"):
            lines.append(f'<b>Как проверить:</b> {escape(card["try"])}')
        if card.get("buzz") and loud(voices := allowed(self.db, self.project, card["buzz"])):
            stir = card.get("stir", "")
            stir += "" if not stir or stir[-1] in ".!?…" else "."
            lines.append(f'<b>Почему шумят:</b> {escape(f"{stir} {told(voices)}".strip())}')
        if card.get("angle"):
            lines.append(f'<b>{"Для видео" if card["angle"]["for"] == "video" else "Для поста"}:</b> {escape(card["angle"]["text"])}')
        if card.get("doubt"):
            lines.append(f'<b>Не подтверждено:</b> {escape(card["doubt"])}')
        # The whole address: a link behind a word is lost when the text is copied.
        lines.append(f'{anchor(card["url"], card["url"])} · {self.happened(job)}'
                     + (f" · ещё публикаций: {others}" if others else ""))
        return "\n\n".join(lines)

    def message(self, cards, *, urgent=False, at=None):
        self.require_access()
        job = cards[0]
        reply = self._reply(self.card(job), urgent=urgent, rows=self.keyboard(job["assessment_id"][:32], at or job["at"]))
        if first := self.first(job):
            reply["reply_parameters"] = dict(message_id=first, allow_sending_without_reply=True)
        return reply

    def first(self, job):
        """The message that opened the story. Later ones answer it, so the whole story is in one place."""
        found, seen = None, set()
        while (key := job["card"].get("before")) and key not in seen:
            seen.add(key)
            if not (job := self.store.get(self.project, key)) or "card" not in job:
                break
            row = self.db.execute("""
                SELECT message_id FROM bot_cards JOIN bot_delivery d ON d.id=delivery WHERE assessment_id=? AND project=?
                AND recipient=? AND status='sent'""", (key, *self.scope)).fetchone()
            found = row and row[0] or found
        return found

    # Lookups. The archive grows by hundreds of rows a day, so ask the database, not a list.

    def find(self, prefix, at):
        if not re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{64}", prefix):
            raise ValueError
        found = self.db.execute("""
            SELECT snapshot FROM assessments WHERE project=? AND at<=? AND assessment_id>=? AND assessment_id<?""",
            (self.project, utc(at).rstrip("Z"), prefix, prefix + "g")).fetchall()
        if len(found) != 1:
            raise PermissionError
        return json.loads(found[0][0])

    def handle(self, update, *, at):
        callback = update.get("callback_query")
        command = callback.get("data") if callback else None
        action, _, key = command.partition(" ") if isinstance(command, str) else ("", "", "")
        mark = action.removeprefix("undo-")
        if mark not in MARKS:
            return super().handle(update, at=at)
        message = callback.get("message", {})
        chat = message.get("chat", {})
        if (callback.get("from", {}).get("id") != self.user_id or chat.get("id") != self.user_id
                or chat.get("type") != "private" or not self.authorized(*self.scope)):
            return
        undo = action.startswith("undo-")
        if mark == "write":         # a button of older cards
            mark = "like"
        try:
            job = self.find(key, at)
            changed = self.feedback.record(*self.actor, job["assessment_id"], mark, key="tg:" + str(callback["id"]),
                                           at=at, undo=undo)
            # A like and a dislike do not stand together. The former "write" counts as a like.
            against = {("like", False): {"miss"}, ("like", True): {"write"}, ("miss", False): {"like", "write"}}.get((mark, undo), set())
            for other in sorted(against & self.active(key, at)) if changed else ():
                self.feedback.record(*self.actor, job["assessment_id"], other, key=f'tg:{callback["id"]}:{other}', at=at, undo=True)
            toast = ("Отметка снята" if undo else TOAST[mark]) if changed else "Уже учтено"
        except (ValueError, PermissionError):
            changed, toast = False, "Эта новость больше недоступна"
        try:
            self.transport("answerCallbackQuery", {"callback_query_id": callback["id"], "text": toast})
            if changed and message.get("message_id"):
                # The mark shows on the card itself, without another message in the chat.
                self.transport("editMessageReplyMarkup", dict(
                    chat_id=self.user_id, message_id=message["message_id"],
                    reply_markup=dict(inline_keyboard=self.keyboard(key, at))))
        except (Rejected, OSError):
            pass

    def _route(self, command, callback, at):
        action, _, key = command.partition(" ")
        if callback and action == "why":
            try:
                return self.why(self.find(key, at))
            except (ValueError, PermissionError):
                return self._reply("Эта новость больше недоступна.")
        if action in ("/pause", "/resume"):
            self.pause(action == "/pause")
            return self._reply("Лента остановлена." if action == "/pause" else "Лента возобновлена.")
        return self._reply("Новости приходят сюда автоматически.")

    def why(self, job):
        lines = [f'<b>{escape(job["change"]["summary"])}</b>',
                 f'Оценка {job["score"]} из 10. {escape(job["reason"])}']
        if job["card"].get("event"):
            lines.append(f'Событие {job["card"]["event"]} – {escape(job["card"]["basis"])}')
        evidence = sorted(job["change"]["evidence"], key=lambda e: moment(e["published_at"]))
        seen = [f'{self.when(e["published_at"], e.get("whole_day"))} · {anchor(e["source_url"], e["title"][:90])}' for e in evidence[:8]]
        lines.append(f"<b>Публикации: {len(evidence)}</b>\n" + "\n".join(seen))
        lines.append(f'Radar увидел: {self.when(job.get("noticed_at") or job["change"]["first_seen_at"])}')
        return self._reply("\n\n".join(lines))
