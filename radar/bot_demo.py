"""Private in-process Telegram fixture, no real token or connection."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .archive import Archive
from .editor import Editor
from .editor_demo import prepare


def demonstrate(bot_type):
    project, user = "news", 123456
    release = "2026-12-28T09:12:00+03:00"
    digest = "2026-12-28T10:00:00+03:00"
    sent = []

    def fixture(method, payload):
        if method == "answerCallbackQuery":
            return True
        if method != "sendMessage" or payload["chat_id"] != user:
            raise ValueError("Неверное назначение")
        sent.append(payload)
        return {"message_id": len(sent)}

    with TemporaryDirectory() as directory:
        path = Path(directory) / "demo.sqlite"
        with Archive(path) as archive:
            models = prepare(archive, project, release)
            config = json.loads((Path(__file__).parents[1] / "examples/editor.json").read_text())
            bot = bot_type(archive, project, user, fixture)
            Editor(archive, models, config).run(project, at=release, on_saved=bot.on_saved)
            bot.tick(at=digest)
            card, = sent
        with Archive(path) as archive:
            bot = bot_type(archive, project, user, fixture)
            bot.tick(at=digest)
            message = {"chat": {"type": "private", "id": user}, "text": "/favorites", "from": {"id": user}}
            buttons = {b["text"]: b["callback_data"]
                       for row in card["reply_markup"]["inline_keyboard"] for b in row}

            def press(label, sender):
                query = {"message": message, "from": {"id": sender}, "id": label, "data": buttons[label]}
                bot.handle({"callback_query": query}, at=digest)

            press("Сохранить", user+1)
            blocked = len(sent) == 1
            press("Почему здесь", user)
            why = sent[-1]["text"]
            press("Напишу пост", user)
            bot.handle({"message": message}, at=digest)
            return dict(transport="fixture", card=card["text"], why=why, favorites=sent[-1]["text"],
                        blocked=blocked, delivery=bot.status(at=digest)["delivery"])
