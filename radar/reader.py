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
from .buzz import Buzz, allowed, began, loud, told
from .delivery import Later, Rejected
from .events import moment
from .pulse import Pulse, solid, times
from .scheduler import Scheduler

MENU = {"За сутки": "current", "Инструменты": "tools", "Инфоповоды": "ideas", "Каналы": "channels", "Не вошло": "archive", "Избранное": "favorites",
        "Источники": "sources", "Настройки": "settings"}
MARKS = {"like": "👍 Нравится", "miss": "👎 Не нравится", "repeat": "Повтор",
         "known": "Уже знал", "write": "Напишу пост"}      # the last two only under older cards
TOAST = {"like": "Учту: такого побольше", "miss": "Учту: такого поменьше", "repeat": "Учту: это уже было",
         "known": "Учту: эту новость ты уже знал"}
LEVELS = {"urgent": "🚨 Срочно", "strong": "🔥 Важное", "news": "📰 Новость"}
STAGES = {"triage": "разбор", "choice": "выбор", "card": "карточки",
          "urgent": "срочное", "topics": "темы каналов", "ideas": "инфоповоды"}
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
STATES = {"failure": "не ответил", "blocked": "закрыл доступ", "partial_failure": "ответил не полностью",
          "adapter_error": "сбой при чтении", "invalid_packet": "ответ не разобран", "pending": "ещё не читался"}
PAGE = 8
LATE = 1800         # seconds after which an unsent message comes without its sound
HEARD = 2 * 86400   # seconds after which a card no longer follows the channels
PROBES = 10         # numbers without a message after which an unconfirmed card is not looked for further


def rubles(amount):
    return f"{amount / 1e6:.2f}".replace(".", ",") + " ₽"


def minutes(seconds):
    return "меньше минуты" if seconds < 60 else f"{round(seconds / 60)} мин" if seconds < 5400 else f"{seconds / 3600:.1f} ч".replace(".", ",")


def safe(url):
    return isinstance(url, str) and urlsplit(url).scheme in ("https", "http") and bool(urlsplit(url).hostname)


def anchor(url, label):
    return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>' if safe(url) else escape(label)


class Reader(Bot):
    stream = True
    max_age = timedelta(days=2)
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

    def listen(self, at):
        """Channels write after the news has come. The card itself then tells why the story is loud, without a new message."""
        if self.listened and moment(at) - self.listened < timedelta(minutes=1) or self._settings()["paused"]:
            return
        self.listened = moment(at)
        view = Buzz(self.db, self.project).look(at)
        rows = self.db.execute("""SELECT id,message_id FROM bot_delivery WHERE project=? AND recipient=? AND status='sent'
                                  AND message_id>0 AND attempted>=? ORDER BY id""",
                               (*self.scope, moment(at).timestamp() - HEARD)).fetchall()
        jobs = [(row, job) for row in rows for job in self._cards(row["id"])[:1] if job["profile"] == "desk" and "card" in job]
        follow = {}
        for _, job in jobs:
            if before := job["card"].get("before"):
                follow[before] = min(follow.get(before, began(job)), began(job), key=moment)
        for row, job in jobs:
            key, card = job["assessment_id"], job["card"]
            voices = view.about([job.get("event")], {key}, began(job) if card.get("before") else None, follow.get(key))
            known = allowed(self.db, self.project, card["buzz"])["channels"] if card.get("buzz") else ()
            if not loud(voices) or len(voices["channels"]) <= len(known):
                continue
            job["card"]["buzz"] = voices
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
                self.db.execute("UPDATE assessments SET snapshot=json_set(snapshot,'$.card.buzz',json(?)) WHERE assessment_id=?",
                                (json.dumps(voices, ensure_ascii=False), job["assessment_id"]))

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

    def _reply(self, text, buttons=None, *, urgent=False, rows=None):
        reply = super()._reply("", buttons, urgent=urgent)
        if buttons == MENU:
            reply["reply_markup"]["inline_keyboard"] = reply["reply_markup"]["inline_keyboard"][:-1]
        if rows is not None:
            reply["reply_markup"] = dict(inline_keyboard=rows)
        return dict(reply, text=text, parse_mode="HTML")

    def active(self, key, at):
        return {m["action"] for m in self.feedback.list(*self.actor, at=at) if m["assessment_id"].startswith(key)}

    def keyboard(self, key, at):
        active = self.active(key, at)
        if "write" in active:
            active.add("like")

        def button(mark):
            on = mark in active
            return dict(text=("✓ " if on else "") + MARKS[mark], callback_data=("undo-" if on else "") + f"{mark} {key}")

        return [[button("like"), button("miss")], [button("repeat"), dict(text="Почему здесь", callback_data="why " + key)]]

    def heading(self, job):
        """What kind of news it is, before a word of it is read."""
        card, tool = job["card"], job["purpose"] == "tools"
        level = job.get("level") or ("urgent" if job["urgent"] else "news")
        if job["profile"] == "ideas":
            marks = ["💡 Идея поста"]
        elif tool:
            marks = ["🛠 Инструмент"] if level == "news" else [LEVELS[level], "Инструмент"]
        else:
            marks = [LEVELS[level]]
        return " · ".join(marks + ["Продолжение"] * bool(card.get("before")) + ["⚠️ Не подтверждено"] * bool(card.get("doubt")))

    def card(self, job):
        card, evidence = job["card"], job["change"]["evidence"]
        others = len({e["source_url"] for e in evidence}) - 1
        idea, tool = job["profile"] == "ideas", job["purpose"] == "tools"
        lines = [f'{self.heading(job)}\n<b>{escape(card["title"])}</b>']
        if card.get("before") and not self.first(job) and (old := self.store.get(self.project, card["before"])):
            lines.append(f'Раньше приходило: «{escape(old["card"]["title"])}»')
        if card.get("told") and self.db.execute("""
                SELECT 1 FROM bot_cards JOIN bot_delivery d ON d.id=delivery WHERE assessment_id=? AND project=? AND recipient=?
                AND status='sent'""", (card["told"][0], *self.scope)).fetchone():
            # The reader has the facts already, the idea adds only its angle.
            lines.append(f'К новости, которая уже приходила: «{escape(card["told"][1])}»')
        elif card["what"]:
            lines.append(escape(card["what"]))
        lines.append(f'<b>{"Ракурс" if idea else "Задача" if tool else "Чем полезно"}:</b> {escape(card["why"])}')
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
        if card.get("similar"):
            lines.append("<b>Похожее заходило</b>\n" + "\n".join(map(self.example, card["similar"])))
        # The whole address: a link behind a word is lost when the text is copied.
        lines.append(f'{anchor(card["url"], card["url"])} · {self.happened(job)}'
                     + (f" · ещё публикаций: {others}" if others else ""))
        return "\n\n".join(lines)

    def example(self, post):
        title = post["title"] if len(post["title"]) <= 80 else post["title"][:80].rpartition(" ")[0] + "…"
        views = f'{post["views"]:,}'.replace(",", " ")
        return f'– {anchor(post["url"], title)} · {escape(post["channel"])}, {views} просмотров, {times(post["times"])} к обычному'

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

    def jobs(self, at, days, *statuses):
        start = utc((moment(at) - timedelta(days=days)).isoformat()).rstrip("Z")
        marks = ",".join("?" * len(statuses))
        return [json.loads(row[0]) for row in self.db.execute(f"""
            SELECT snapshot FROM assessments WHERE project=? AND at>=? AND at<=? AND status IN ({marks})
            ORDER BY at DESC,rowid""", (self.project, start, utc(at).rstrip("Z"), *statuses))]

    # Commands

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
        action, _, args = command.strip().lstrip("/").partition(" ")
        action = action.partition("@")[0]
        if action in ("start", "menu", "help"):
            return self._reply("<b>Radar</b> – новости, релизы и инструменты, отобранные для тебя.\n\n"
                               "Новость приходит сама и сразу. Отметки под ней меняют следующий отбор, ставить их необязательно.\n"
                               "Почему чего-то нет: <code>/archive слово</code>", MENU)
        if action == "why":
            return self.why(self.find(args, at), at)
        if action == "open":
            job = self.find(args, at)
            return self.message([job], at=at) if job["status"] == "selected" else self.why(job, at)
        if action == "archive":
            return self.archived(args, at)
        if action == "page" and args in self.pages:
            words, offset = self.pages[args]
            return self.archived(words, at, offset)
        if action == "channels":
            return self.channels(at)
        if action in ("current", "tools", "ideas", "favorites"):
            return self.listing(action, at)
        if action == "quiet":
            return self.adjust(args, at)
        if action in ("schedule", "limit", "urgent"):
            return self._reply("Подборок и потолка больше нет: каждая новость приходит сразу. Станет много – скажи, поправим отбор.")
        if action == "marks":
            return self.marked(at)
        if action in ("settings", "sources", "pause", "resume", "learn", "ignore"):
            if action == "resume":
                self.pause(False)
                return self._settings_message(at)
            return super()._route(f"{action} {args}".strip(), callback, at)
        raise ValueError

    def adjust(self, args, at):
        words = args.split()
        try:
            if len(words) != 2:
                raise ValueError("Укажите начало и конец тишины, например /quiet 23:00 09:00")
            self.configure(quiet=words)
        except ValueError as wrong:
            return self._reply(escape(str(wrong)))
        return self._settings_message(at)

    def marked(self, at):
        """Decisions the models explained by a mark of the reader."""
        jobs = [job for job in self.jobs(at, 14, "selected", "rejected", "pending") if job.get("swayed")]
        total = len(self.feedback.list(*self.actor, at=at))
        if not jobs:
            return self._reply(f"Отметок: {total}. За две недели они ещё не изменили ни одного решения."
                               if total else "Отметок пока нет. Они ставятся кнопками под новостью.")
        came = [job for job in jobs if job["status"] == "selected"]
        off = "" if self.feedback.learning(*self.actor, at=at) else "\nСейчас учёт отметок выключен."
        lines = [f"<b>След отметок за две недели</b>\nОтметок: {total}, повлияли на новостей: {len(jobs)}, из них пришло: {len(came)}{off}"]
        for job in [*came[:5], *[job for job in jobs if job["status"] != "selected"][:8]]:
            state = {"selected": "Пришла", "pending": "Проверяется"}.get(job["status"], "Не прошла")
            lines.append(f'{state}: {anchor(job["source_url"], job["change"]["summary"][:100])}\n{self.influence(job)}')
        return self._reply("\n\n".join(lines))

    def influence(self, job):
        return f'Повлияла отметка «{escape(job["swayed"]["mark"])}»: {escape(job["swayed"]["title"][:120])}'

    def listing(self, section, at):
        if section == "favorites":
            keys = [m["assessment_id"] for m in self.feedback.list(*self.actor, at=at) if m["action"] in ("like", "write", "save")]
            jobs = [job for key in reversed(keys[-30:]) if (job := self.store.get(self.project, key))]
            title = "Избранное"
        else:
            jobs = [job for job in self.jobs(at, 1 if section == "current" else 14, "selected")
                    if (job["profile"] == "ideas") == (section == "ideas")]
            title = "Инфоповоды за две недели" if section == "ideas" else "Пришло за сутки"
            if section == "tools":
                jobs, title = [job for job in jobs if job["purpose"] == "tools"], "Инструменты за две недели"
        jobs = [job for job in jobs if "card" in job]
        total, jobs = len(jobs), jobs[:20]
        if not jobs:
            return self._reply(f"{title}: пока пусто.")
        lines = [f"<b>{title}: {total}</b>" + (f"\nПоследние {len(jobs)}" if total > len(jobs) else "")]
        lines += [f'{n}. {anchor(job["card"]["url"], job["card"]["title"])} · {self.happened(job)}'
                  for n, job in enumerate(jobs, 1)]
        return self._reply("\n\n".join(lines), {str(n): "open " + job["assessment_id"][:32]
                                                for n, job in enumerate(jobs, 1)})

    def channels(self, at):
        pulse = Pulse(self)
        posts = pulse.response(at)
        if not posts:
            return self._reply("Каналы читаются, но сравнивать пока нечего: нужно хотя бы пять постов канала старше полутора суток.")
        groups = pulse.topics(posts)
        since = min(post["published_at"] for post in posts)
        lines = [f'<b>Что заходит в каналах</b>\nПостов: {len(posts)}, каналов: {len({p["source"] for p in posts})}, '
                 f'с {self.when(since, True)}. Без рекламы, пост старше полутора суток.',
                 "×1,0 – обычный отклик своего канала: среднее по просмотрам и реакциям."]
        for title, chosen in (("Темы", [t for t in groups if solid(t)]), ("Мало данных", [t for t in groups if not solid(t)])):
            if chosen:
                lines.append(f"<b>{title}</b>\n" + "\n".join(
                    f'{times(t["times"])} {t["topic"]} – постов {t["posts"]}, каналов {t["channels"]}' for t in chosen))
        best, seen = [], set()
        for post in posts:
            # One lucky channel must not fill the list.
            if post["source"] not in seen and post["topic"] != "личное и анонсы":
                seen.add(post["source"])
                best.append(post)
        lines.append("<b>Зашло сильнее всего</b>\n" + "\n".join(map(self.example, best[:8])))
        return self._reply("\n\n".join(lines))

    def archived(self, words, at, offset=0):
        wanted = words.casefold().split()
        jobs = []
        for job in self.jobs(at, 14 if wanted else 1, "rejected", "pending", *(["selected", "carried"] if wanted else [])):
            text = " ".join([job["change"]["summary"], job.get("item", {}).get("title", ""), job["source"]]).casefold()
            if all(word in text for word in wanted) and (wanted or job["stage"] != "repeat"):
                jobs.append(job)
        jobs.sort(key=lambda job: -(job["score"] or 0))
        if not jobs:
            return self._reply("За две недели такой новости в источниках не было." if wanted else "За сутки отказов нет.")
        head = f"<b>{'Нашлось' if wanted else 'Не вошло за сутки'}: {len(jobs)}</b>"
        lines, buttons = [head], {}
        for n, job in enumerate(jobs[offset:offset+PAGE], offset+1):
            grade = "без оценки" if job["score"] is None else f'{job["score"]:g} из 10'
            state = {"selected": "пришла. ", "carried": "прислал прежний бот. ", "pending": "проверяется. "}.get(job["status"], "")
            lines.append(f'{n}. {anchor(job["source_url"], job["change"]["summary"][:120])}\n'
                         f'{grade}: {state}{escape(job["reason"] or "")}')
            buttons[str(n)] = "why " + job["assessment_id"][:32]
        for label, page in (("Назад", offset-PAGE), ("Дальше", offset+PAGE)):
            if 0 <= page < len(jobs):
                if len(self.pages) >= 128:
                    self.pages.pop(next(iter(self.pages)))
                token = f"{self.db.execute('SELECT hex(randomblob(8))').fetchone()[0]}"
                self.pages[token] = words, page
                buttons[label] = "page " + token
        if not wanted:
            lines.append("Найти новость: <code>/archive слово</code>")
        return self._reply("\n\n".join(lines), buttons)

    def why(self, job, at):
        lines = [f'<b>{escape(job["change"]["summary"])}</b>']
        grade = "без оценки" if job["score"] is None else f'{job["score"]:g} из 10'
        if job["status"] == "selected":
            lines.append(f'Пришла, оценка {grade}. {escape(job["reason"])}')
        elif job["status"] == "carried":
            lines.append(f'Прислал прежний бот {self.when(job["at"])}, его оценка {grade}. {escape(job["reason"])}')
        elif job["status"] == "pending":
            lines.append(f'Редактор ещё проверяет её, оценка {grade}. {escape(job["reason"])}')
        else:
            stage = {"triage": "Не прошла первый разбор", "repeat": "Повтор", "choice": "Редактор её не взял",
                     "room": "Подошла по теме, но лента началась позже", "expired": "Модели не ответили вовремя"}.get(job["stage"], "Не вошла")
            lines.append(f'{stage}, оценка {grade}. {escape(job["reason"])}')
        if job.get("swayed"):
            lines.append(self.influence(job))
        evidence = sorted(job["change"]["evidence"], key=lambda e: moment(e["published_at"]))
        seen = [f'{self.when(e["published_at"], e.get("whole_day"))} · {anchor(e["source_url"], e["title"][:90])}' for e in evidence[:8]]
        lines.append(f"<b>Публикации: {len(evidence)}</b>\n" + "\n".join(seen))
        lines.append(f'Radar увидел: {self.when(job.get("noticed_at") or job["change"]["first_seen_at"])}')
        buttons = {"Показать, что прислано": "open " + job["merged_into"][:32]} if job.get("merged_into") else None
        return self._reply("\n\n".join(lines), buttons)

    def _settings_message(self, at):
        state, money = self.status(at=at), self.models.today()
        spent = f'Модели сегодня: {rubles(money["spent"])}' + (f' из {rubles(money["limit"])}' if money["limit"] else "")
        parts = [f'{STAGES.get(name, name)} {rubles(cost)}' for name, cost in money["stages"].items()]
        if money["limit"] and money["left"] < money["limit"] * .05:
            parts.append("лимит почти исчерпан: сбор идёт, новости подождут полуночи")
        day = self.delays(at)
        lines = [f'<b>{"Пауза" if state["paused"] else "Новости приходят сразу"}</b>',
                 f'За сутки пришло: {day["sent"]}' + (f'. От находки до чата обычно {minutes(day["median"])}, дольше всего {minutes(day["worst"])}'
                                                     if day["sent"] else ""),
                 "Со звуком срочное и важное" + (f', с {state["quiet"][0]} до {state["quiet"][1]} всё без звука' if len(set(state["quiet"])) > 1 else ""),
                 spent + (f' ({", ".join(parts)})' if parts else "")]
        if state["review"]:
            lines.append(f'Не подтверждена отправка: {len(state["review"])}. Проверю сам')
        lines.append("Изменить тишину: <code>/quiet 23:00 09:00</code>")
        learning = self.feedback.learning(*self.actor, at=at)
        return self._reply("\n".join(lines), {
            "След отметок": "marks", **({"Возобновить": "resume"} if state["paused"] else {"Пауза": "pause"}),
            **({"Не учитывать отметки": "ignore"} if learning else {"Учитывать отметки": "learn"})})

    def _sources(self, at, offset):
        health = Scheduler(self.archive, clock=lambda: moment(at).timestamp()).health(self.project)
        broken = [r for r in health if r["status"] not in ("success", "empty")]
        began = self.db.execute("SELECT min(observed_at) FROM batches").fetchone()[0]
        days = min(7, (moment(at) - moment(began)).days) if began else 0
        week = (moment(at) - timedelta(days=7)).isoformat()[:19]
        fresh = {row[0] for row in self.db.execute("SELECT DISTINCT source FROM publications WHERE first_seen_at>=?", (week,))}
        silent = [r for r in health if r not in broken and r["source"] not in fresh]
        name = lambda r: escape(r["source"].partition(":")[2])
        lines = [f"<b>Источники: {len(health)}</b>", f"Отвечают: {len(health) - len(broken)}"]
        if broken:
            lines.append("<b>Сейчас не читаются</b>")
            for row in broken:
                code = row["limitation"] or ""
                why = f"ошибка HTTP {code[5:]}" if code.startswith("http_") else STATES.get(row["status"], row["status"])
                since = f', последний раз {self.when(row["last_end"])}' if row["last_end"] else ""
                lines.append(f"{name(row)} – {why}{since}")
        if silent and days:
            lines.append(f"<b>Отвечают, но нового нет (наблюдаем дней: {days})</b>\n" + ", ".join(name(r) for r in silent))
        text = "\n".join(lines)
        return self._reply(text if len(text) < 4000 else text[:3900].rpartition("\n")[0] + "\n…")
