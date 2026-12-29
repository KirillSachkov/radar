"""Radar in one private Telegram chat."""
import secrets

from . import bot_views as views
from .audience import Audience
from .feedback import Feedback
from .delivery import Delivery, Rejected
from .models import Models
from .scheduler import Scheduler
from .telegram import Telegram
from .events import moment

MENU = {"Подборка": "current", "Срочное": "urgent", "Инструменты": "tools", "Инфоповоды": "telegram",
        "Архив": "archive", "Избранное": "favorites", "Источники": "sources", "Настройки": "settings"}
MARKS = {"Сохранить": "save", "Напишу пост": "write", "Мимо": "miss", "Повтор": "repeat",
         "Уже знал": "known", "Старое": "late", "Ошибка": "error", "Интересно": "like"}
ACTIONS = {"Открыть источник": "source", "Почему здесь": "why", "Похожие": "similar", **MARKS}


class Bot(Delivery):
    def __init__(self, archive, project, user_id, transport, *, own_source=None, **settings):
        super().__init__(archive, project, user_id, transport, **settings)
        self.pages = {}
        self.audience = Audience(archive, own_source)
        self.feedback = Feedback(archive)
        self.models = Models(archive)
        self.actor = (project, str(user_id))

    def _reply(self, text, buttons=None, *, urgent=False):
        items = [dict(text=label, callback_data=data) for label, data in (buttons or {}).items()]
        keyboard = [items[i:i+2] for i in range(0, len(items), 2)]
        if buttons != MENU:
            keyboard.append([dict(text="Меню", callback_data="menu")])
        # Respect Telegram's limit even with supplementary Unicode characters.
        body = text.encode("utf-16-le")[:8192].decode("utf-16-le", errors="ignore")
        return dict(chat_id=self.user_id, text=body, disable_notification=not urgent,
                    link_preview_options={"is_disabled": True}, reply_markup=dict(inline_keyboard=keyboard))

    def message(self, cards, *, urgent=False):
        self.require_access()
        text = views.card_text(self, cards, urgent)
        target = next((c for c in cards if c["purpose"] == "telegram"), cards[0])
        key = target["assessment_id"][:32]
        return self._reply(text, {k: f"{v} {key}" for k, v in ACTIONS.items()}, urgent=urgent)

    def poll(self, *, at):
        self.require_access()
        offset = self._settings()["next_update"]
        updates = self.transport("getUpdates", dict(offset=offset, timeout=10,
                                                   allowed_updates=["message", "callback_query"]))
        for update in updates:
            if update["update_id"] < offset:
                continue
            offset = update["update_id"]+1
            try:
                self.handle(update, at=at)
            finally:
                # A reply may already have reached the chat. Never replay a command automatically.
                with self.db:
                    self.db.execute("""UPDATE bot_settings SET next_update=max(next_update,?)
                                       WHERE project=? AND recipient=?""", (offset, *self.scope))

    def handle(self, update, *, at):
        callback = update.get("callback_query")
        message = (callback or update).get("message", {})
        sender = (callback or message).get("from", {})
        chat = message.get("chat", {})
        if (sender.get("id") != self.user_id or chat.get("id") != self.user_id or chat.get("type") != "private"
                or sender.get("is_bot") or not self.authorized(*self.scope)):
            return
        command = callback.get("data") if callback else message.get("text")
        if not isinstance(command, str):
            return
        try:
            reply = self._route(command, callback, at)
        except (ValueError, PermissionError):
            reply = self._reply("Действие недоступно. Откройте меню.")
        if callback:
            try:
                self.transport("answerCallbackQuery", {"callback_query_id": callback["id"]})
            except (Rejected, OSError):
                pass
        if self.authorized(*self.scope):
            self.note(self.transport("sendMessage", reply), at)

    def note(self, response, at):
        """A place to remember what else the bot has sent."""

    def _route(self, command, callback, at):
        action, _, args = command.strip().lstrip("/").partition(" ")
        if action in ("start", "menu"):
            return self._reply("Личная лента Radar", MENU)
        key = "tg:" + str(callback["id"]) if callback else None
        if action in ("learn", "ignore") and key:
            self.feedback.set_learning(*self.actor, action == "learn", key=key, at=at)
            return self._settings_message(at)
        if action == "sources":
            return self._sources(at, int(args or "0"))
        if action == "schedule":
            try:
                if not args.strip():
                    raise ValueError("Укажите время через пробел, например /schedule 10:00 18:00")
                self.configure(slots=sorted(args.split()))
            except ValueError as wrong:
                return self._reply(str(wrong))
            return self._settings_message(at)
        if action in ("pause", "resume"):
            self.pause(action == "pause")
            if action == "resume":
                return self._browse("current", "", at)
        if action in ("settings", "pause"):
            return self._settings_message(at)
        if action in ("favorites", "archive", "current", "urgent", "telegram", "tools"):
            return self._browse(action, args, at)
        if action == "page" and args in self.pages:
            return self._browse(*self.pages[args])
        if action in ("assessment", "open", "group"):
            job = views.lookup(self, args, at)
            if action == "group":
                others = [j for j in views.visible(self, at) if j["status"] == "selected"
                          and j["change_id"] == job["change_id"] and j["mode"] == "live" and j["at"] == job["at"]]
                if not others:
                    raise PermissionError
                return self.message(list(reversed(others)))
            if action == "open" and job["status"] == "selected":
                return self.message([job])
            return self._reply(views.why(self, job), {"Открыть источник": "source "+args[:32],
                                                     "Похожие": "similar "+args[:32]})
        if key:
            return self._action(action, args, at, key)
        raise ValueError

    def _browse(self, section, args, at, offset=0):
        jobs = list(views.selection(self, section, args, at))
        grouped = section in ("current", "urgent")
        urgent = set()
        if grouped:
            seen = set()
            unique = []
            for job in jobs:
                if job["change_id"] not in seen:
                    unique.append(job)
                    seen.add(job["change_id"])
            jobs = unique
            urgent = {r[0] for r in self.db.execute("""
                SELECT change_id FROM bot_delivery WHERE project=? AND recipient=? AND status='sent' AND urgent
                """, self.scope)}
        if not jobs:
            return self._reply("Нет подходящих материалов")
        buttons, lines = {}, []
        if section == "archive":
            lines.append("Фильтры /archive from=2026-12-28 to=2026-12-29 topic=ИИ profile=tools source=rss")
        for i, job in enumerate(jobs[offset:offset+5], 1):
            buttons[str(i)] = ("group " if grouped else "open ")+job["assessment_id"][:32]
            note = f'{job["profile"]} · {job["status"]}'
            if grouped:
                note = "Уже отправлено срочно" if job["change_id"] in urgent else "Подборка"
            lines.append(f'{i}. {job["change"]["summary"][:150]} · {note}')
        for label, page in (("Дальше", offset+5), ("Назад", offset-5)):
            if 0 <= page < len(jobs):
                if len(self.pages) >= 128:
                    self.pages.pop(next(iter(self.pages)))
                token = secrets.token_hex(10)
                self.pages[token] = section, args, at, page
                buttons[label] = "page "+token
        if section in ("telegram", "tools") and len(jobs) == 1:
            return self.message(jobs)
        return self._reply("\n".join(lines), buttons)

    def _settings_message(self, at):
        enabled = self.feedback.learning(*self.actor, at=at)
        buttons = {"Отключить обучение": "ignore"} if enabled else {"Включить обучение": "learn"}
        state = self.status(at=at)
        buttons.update({"Возобновить": "resume"} if state["paused"] else {"Пауза": "pause"})
        usage = self.models.usage(self.project)
        lines = ["Пауза" if state["paused"] else "Доставка включена",
                 f'Ближайшая подборка – {state["next_at"] or "нет"} ({state["timezone"]})',
                 f'Расписание – {", ".join(state["slots"])}, до {state["digest_limit"]} карточек',
                 f'Тишина – {"–".join(state["quiet"])}',
                 f'Срочных осталось – {state["urgent_left"]} из {state["urgent_limit"]}',
                 f'Очередь. Ожидают доставки – {state["delivery"].get("pending", 0)}, '
                 f'самая ранняя заявка ждёт {state["queue_age"]} с',
                 f'Ожидают оценки – {sum(1 for job in views.visible(self, at) if job["status"] == "pending")}',
                 f'Требуют сверки – {state["unknown"] or "нет"}. Ошибки – {state["failed"] or "нет"}',
                 f'Бюджет проекта, остаток – {usage["remaining"]}, резерв – {usage["held"]}',
                 "Для смены расписания пришлите /schedule 10:00 18:00"]
        return self._reply("\n".join(lines), buttons)

    def _sources(self, at, offset):
        stream = Scheduler(self.archive, clock=lambda: moment(at).timestamp())
        latest = {(r["source"], r["mode"]): r for r in self.archive.reports(self.project)}
        latest.update({(r["source"], r["mode"]): r for r in stream.health(self.project)})
        rows = [f'{name} ({mode}) – {r["status"]}, принято {r["accepted"]} из {r["received"]}, '
                f'последняя попытка {r.get("last_attempt") or r.get("observed_at") or "нет"}, '
                f'следующая {r.get("next_at") or "нет"}'
                for (name, mode), r in latest.items()]
        buttons = {label: f"sources {page}" for label, page in (("Дальше", offset+10), ("Назад", offset-10))
                   if 0 <= page < len(rows)}
        return self._reply("\n".join(rows[offset:offset+10]) or "Нет сведений об источниках", buttons)

    def _action(self, action, prefix, at, key):
        job = views.lookup(self, prefix, at)
        if action == "source":
            return self._reply(views.sources(self, job, at))
        if action in ("why", "similar"):
            intro = views.why(self, job)+"\n" if action == "why" else ""
            return self._reply(intro + views.similar(self, job))
        if action == "miss":
            return self._reply("Почему мимо?", {"Не моя тема": "topic "+prefix, "Другое": "other "+prefix})
        undo = action.startswith("undo-")
        mark = action.removeprefix("undo-")
        reason = None
        if mark in ("topic", "other"):
            mark, reason = "miss", mark
        if mark not in MARKS.values():
            raise ValueError
        changed = self.feedback.record(*self.actor, job["assessment_id"], mark, key=key,
                                       at=at, undo=undo, reason=reason)
        if not changed:
            return self._reply("Уже учтено")
        if undo:
            return self._reply("Отметка отменена")
        return self._reply("Отметка сохранена", {"Отменить": f"undo-{mark} {prefix}"})


def main():
    import argparse
    from datetime import datetime, timezone
    import json
    import os
    from pathlib import Path
    import time
    from .archive import Archive

    parser = argparse.ArgumentParser(description="Личный Telegram-бот Radar")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="Без сети на временной базе")
    mode.add_argument("--serve", action="store_true", help="Включить получение команд и отправку в Telegram")
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--reconcile", type=int, help="Сверить отправку по ID")
    parser.add_argument("--outcome", choices=("received", "absent"))
    parser.add_argument("--db", type=Path)
    parser.add_argument("--project")
    parser.add_argument("--user", type=int)
    parser.add_argument("--settings", type=Path)
    parser.add_argument("--own-source")
    parser.add_argument("--desk", action="store_true", help="Чат живой ленты, которую собирает radar.desk")
    args = parser.parse_args()
    if args.demo:
        from .bot_demo import demonstrate
        print(json.dumps(demonstrate(Bot), ensure_ascii=False, indent=2))
        return
    if not (args.db and args.db.is_file() and args.project and args.user):
        parser.error("Нужны существующий архив --db, --project и --user")
    if args.reconcile is not None and not args.outcome:
        parser.error("Укажите подтверждённый результат --outcome")
    settings = json.loads(args.settings.read_text()) if args.settings else {}

    def now():
        return datetime.now(timezone.utc).isoformat()

    with Archive(args.db) as archive:
        if args.serve:
            if not archive.db.execute("SELECT 1 FROM sqlite_master WHERE name='installation'").fetchone():
                parser.error("Нужна установка с настроенным получателем")
            state = archive.db.execute("SELECT fixture,saved,policy FROM installation").fetchone()
            if state["fixture"] or state["saved"] or not state["policy"]:
                parser.error("Доставка из демонстрации, копии или непроверенной установки запрещена")
        transport = Telegram(os.environ.get("RADAR_BOT_TOKEN", "")) if args.serve else None
        kind = Bot
        if args.desk:
            from .reader import Reader as kind
        bot = kind(archive, args.project, args.user, transport, own_source=args.own_source, **settings)
        if not bot.authorized(*bot.scope):
            parser.error("Получатель не разрешён")
        if args.reconcile is not None:
            bot.reconcile(args.reconcile, received=args.outcome == "received")
        if not args.serve:
            print(json.dumps(bot.status(at=now()), ensure_ascii=False, indent=2))
            return
        while True:
            try:
                bot.poll(at=now())
            except (Rejected, OSError):
                time.sleep(2)
            bot.tick(at=now())


if __name__ == "__main__":
    main()
