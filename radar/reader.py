"""The owner's Telegram chat over the desk: short cards, marks in place, plain answers why."""
from datetime import timedelta
from html import escape
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .archive import utc
from .bot import Bot
from .delivery import Rejected
from .desk import GRACE
from .events import moment
from .pulse import Pulse, solid, times
from .scheduler import Scheduler

MENU = {"Подборка": "current", "Инструменты": "tools", "Инфоповоды": "ideas", "Каналы": "channels", "Не вошло": "archive", "Избранное": "favorites",
        "Источники": "sources", "Настройки": "settings"}
MARKS = {"like": "Интересно", "miss": "Мимо", "repeat": "Повтор", "known": "Уже знал", "write": "Напишу пост"}
TOAST = {"like": "Учту: такого побольше", "miss": "Учту: такого поменьше", "repeat": "Учту: это уже было",
         "known": "Учту: эту новость ты уже знал", "write": "Сохранил в избранное"}
STAGES = {"triage": "разбор", "choice": "выбор", "card": "карточки",
          "urgent": "срочное", "topics": "темы каналов", "ideas": "инфоповоды"}
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
STATES = {"failure": "не ответил", "blocked": "закрыл доступ", "partial_failure": "ответил не полностью",
          "adapter_error": "сбой при чтении", "invalid_packet": "ответ не разобран", "pending": "ещё не читался"}
PAGE = 8
LATE = 1800         # seconds after which an unsent urgent message is not urgent


def rubles(amount):
    return f"{amount / 1e6:.2f}".replace(".", ",") + " ₽"


def site(url):
    return (urlsplit(url).hostname or url).removeprefix("www.")


def safe(url):
    return isinstance(url, str) and urlsplit(url).scheme in ("https", "http") and bool(urlsplit(url).hostname)


def anchor(url, label):
    return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>' if safe(url) else escape(label)


class Reader(Bot):
    grace = GRACE
    late = GRACE.total_seconds()
    max_age = timedelta(days=2)

    def hidden(self):
        return set()

    def _left(self, settings, now, urgent):
        # The desk already kept each digest within its size. Cards delayed by an outage come with the next one.
        return super()._left(settings, now, True) if urgent else 1

    def urgent_room(self, settings, now):
        """Urgent news still allowed today. One that waits or lost its urgency in an outage took its place too."""
        start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        raised, = self.db.execute("""
            SELECT count(DISTINCT d.id) FROM bot_delivery d JOIN bot_cards c ON c.delivery=d.id
            JOIN assessments a ON a.assessment_id=c.assessment_id
            WHERE d.project=? AND d.recipient=? AND d.queued>=? AND json_extract(a.snapshot,'$.urgent')""",
            (*self.scope, start)).fetchone()
        return min(self._left(settings, now, True), settings["urgent_limit"] - raised)

    def tick(self, *, at):
        # What could not be sent at once, or is over a lowered limit, is no longer urgent. It comes quietly with the next digest.
        settings = json.loads(self._settings()["settings"])
        full = self._left(settings, moment(at).astimezone(self.zone()), True) == 0
        with self.db:
            self.db.execute("""UPDATE bot_delivery SET urgent=0 WHERE project=? AND recipient=? AND urgent
                               AND status='pending' AND (? OR queued<?)""", (*self.scope, full, moment(at).timestamp() - LATE))
        super().tick(at=at)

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
        if whole_day:
            stamp = moment(stamp)
            return f"{stamp.day} {MONTHS[stamp.month-1]}"
        local = moment(stamp).astimezone(self.zone())
        return f"{local.day} {MONTHS[local.month-1]}, {local:%H:%M}"

    def _reply(self, text, buttons=None, *, urgent=False, rows=None):
        reply = super()._reply("", buttons, urgent=urgent)
        if buttons == MENU:
            reply["reply_markup"]["inline_keyboard"] = reply["reply_markup"]["inline_keyboard"][:-1]
        if rows is not None:
            reply["reply_markup"] = dict(inline_keyboard=rows)
        return dict(reply, text=text, parse_mode="HTML")

    def keyboard(self, key, at):
        active = {m["action"] for m in self.feedback.list(*self.actor, at=at) if m["assessment_id"].startswith(key)}

        def button(mark):
            on = mark in active
            return dict(text=("✓ " if on else "") + MARKS[mark], callback_data=("undo-" if on else "") + f"{mark} {key}")

        return [[button("like"), button("miss")], [button("repeat"), button("known")],
                [button("write"), dict(text="Почему здесь", callback_data="why " + key)]]

    def card(self, job, urgent=False):
        card, evidence = job["card"], job["change"]["evidence"]
        others = len({e["source_url"] for e in evidence}) - 1
        idea, tool = job["profile"] == "ideas", job["purpose"] == "tools"
        lines = [("Срочно\n" if urgent else "Идея поста\n" if idea else "Инструмент\n" if tool else "") + f'<b>{escape(card["title"])}</b>']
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
        if card.get("similar"):
            lines.append("<b>Похожее заходило</b>\n" + "\n".join(map(self.example, card["similar"])))
        lines.append(f'{anchor(card["url"], site(card["url"]))} · {self.happened(job)}'
                     + (f" · ещё публикаций: {others}" if others else ""))
        # A withdrawn source removes its line, not the whole card.
        if more := [line for line in card.get("more", []) if self.store.get(self.project, line["key"])]:
            lines.append("<b>Коротко, что ещё было</b>\n" + "\n".join(
                f'– {anchor(line["url"], line["title"])}' for line in more))
        return "\n\n".join(lines)

    def example(self, post):
        title = post["title"] if len(post["title"]) <= 80 else post["title"][:80].rpartition(" ")[0] + "…"
        views = f'{post["views"]:,}'.replace(",", " ")
        return f'– {anchor(post["url"], title)} · {escape(post["channel"])}, {views} просмотров, {times(post["times"])} к обычному'

    def message(self, cards, *, urgent=False, at=None):
        self.require_access()
        job = cards[0]
        return self._reply(self.card(job, urgent), urgent=urgent,
                           rows=self.keyboard(job["assessment_id"][:32], at or job["at"]))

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
        try:
            job = self.find(key, at)
            changed = self.feedback.record(*self.actor, job["assessment_id"], mark, key="tg:" + str(callback["id"]),
                                           at=at, undo=undo)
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
                               "Подборка приходит сама. Отметки под карточкой меняют следующий отбор.\n"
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
        if action in ("quiet", "limit", "urgent"):
            return self.adjust(action, args, at)
        if action == "marks":
            return self.marked(at)
        if action in ("settings", "sources", "schedule", "pause", "resume", "learn", "ignore"):
            if action == "resume":
                self.pause(False)
                return self._settings_message(at)
            return super()._route(f"{action} {args}".strip(), callback, at)
        raise ValueError

    def adjust(self, name, args, at):
        words = args.split()
        try:
            if name == "quiet":
                if len(words) != 2:
                    raise ValueError("Укажите начало и конец тишины, например /quiet 23:00 09:00")
                self.configure(quiet=words)
            else:
                low, high, key = (1, 10, "digest_limit") if name == "limit" else (0, 5, "urgent_limit")
                if len(words) != 1 or not re.fullmatch(r"\d{1,2}", words[0], re.A) or not low <= int(words[0]) <= high:
                    raise ValueError(f"Нужно одно число от {low} до {high}, например /{name} {high // 2}")
                self.configure(**{key: int(words[0])})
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
            state = {"selected": "Пришла", "pending": "Ждёт подборки"}.get(job["status"], "Не прошла")
            lines.append(f'{state}: {anchor(job["source_url"], job["change"]["summary"][:100])}\n{self.influence(job)}')
        return self._reply("\n\n".join(lines))

    def influence(self, job):
        return f'Повлияла отметка «{escape(job["swayed"]["mark"])}»: {escape(job["swayed"]["title"][:120])}'

    def listing(self, section, at):
        if section == "favorites":
            keys = [m["assessment_id"] for m in self.feedback.list(*self.actor, at=at) if m["action"] in ("write", "save")]
            jobs = [job for key in reversed(keys[-30:]) if (job := self.store.get(self.project, key))]
            title = "Избранное"
        else:
            jobs = [job for job in self.jobs(at, 1 if section == "current" else 14, "selected")
                    if (job["profile"] == "ideas") == (section == "ideas")]
            title = "Инфоповоды за две недели" if section == "ideas" else "Подборка за сутки"
            if section == "tools":
                jobs, title = [job for job in jobs if job["purpose"] == "tools"], "Инструменты за две недели"
        jobs = [job for job in jobs if "card" in job][:10]
        if not jobs:
            state = self.status(at=at)
            return self._reply(f"{title}: пока пусто."
                               + (f'\nСледующая подборка – {self.when(state["next_at"])}' if state["next_at"] else ""))
        lines = [f"<b>{title}</b>"]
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
        for job in self.jobs(at, 14 if wanted else 1, "rejected", "pending", *(["selected"] if wanted else [])):
            text = " ".join([job["change"]["summary"], job.get("item", {}).get("title", ""), job["source"]]).casefold()
            if all(word in text for word in wanted) and (wanted or job["stage"] not in ("repeat", "line")):
                jobs.append(job)
        jobs.sort(key=lambda job: -(job["score"] or 0))
        if not jobs:
            return self._reply("За две недели такой новости в источниках не было." if wanted else "За сутки отказов нет.")
        head = f"<b>{'Нашлось' if wanted else 'Не вошло за сутки'}: {len(jobs)}</b>"
        lines, buttons = [head], {}
        for n, job in enumerate(jobs[offset:offset+PAGE], offset+1):
            grade = "без оценки" if job["score"] is None else f'{job["score"]:g} из 10'
            state = {"selected": "пришла. ", "pending": "ждёт подборки. "}.get(job["status"], "")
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
        elif job["status"] == "pending":
            lines.append(f'Ждёт следующей подборки, оценка {grade}. {escape(job["reason"])}')
        else:
            stage = {"line": "Пришла одной строкой", "triage": "Не прошла первый разбор", "repeat": "Повтор", "choice": "Не вошла в подборку",
                     "room": "Подошла по теме, но в подборках не хватило места"}.get(job["stage"], "Не вошла")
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
            parts.append("лимит почти исчерпан: сбор идёт, отбор ждёт полуночи")
        last = self.db.execute("""SELECT slot,state,progress FROM desk_slots WHERE project=? AND slot GLOB '[0-9]*' ORDER BY slot DESC LIMIT 1""",
                               (self.project,)).fetchone()
        lines = [f'<b>{"Пауза" if state["paused"] else "Подборки приходят сами"}</b>']
        if state["next_at"] and not state["paused"]:
            lines.append(f'Следующая – {self.when(state["next_at"])}')
        if last:
            done = json.loads(last["progress"])
            note = {"done": f'карточек {done.get("cards", 0)} из {done.get("considered", 0)} кандидатов',
                    "failed": "не собралась, модель не ответила"}.get(last["state"], "собирается")
            if last["state"] != "done" and done.get("stopped") == "budget":
                note = "дневной лимит на модели исчерпан"
            lines.append(f'Последняя – {self.when(last["slot"])}: {note}')
        lines += [f'Расписание: {", ".join(state["slots"])}, до {state["digest_limit"]} новостей за раз',
                  f'Тишина: {"–".join(state["quiet"]) if len(set(state["quiet"])) > 1 else "нет"}', f'Срочных: до {state["urgent_limit"]} в день', spent + (f' ({", ".join(parts)})' if parts else "")]
        if state["review"]:
            lines.append(f'Не подтверждена отправка: {len(state["review"])}. Повторно они не придут')
        lines.append("<b>Изменить</b>\n<code>/schedule 10:00 18:00</code> – время подборок\n"
                     "<code>/quiet 23:00 09:00</code> – тишина\n<code>/limit 5</code> – новостей в подборке\n"
                     "<code>/urgent 2</code> – срочных в день, 0 – не присылать")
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
