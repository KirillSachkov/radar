"""Authenticated local archive API. Clients cannot supply a user or an archive path."""
from datetime import datetime, timezone
import hmac
import secrets

from .archive import digest, encode, utc
from .audience import Audience
from .comparison import contaminated
from .events import moment
from .api_views import View


def now():
    return datetime.now(timezone.utc).isoformat()


READ = {"project", "at", "start", "topic", "source", "profile", "limit", "cursor"}
FIELDS = {"search_events": READ, "explain_event": READ | {"event_id", "assessment_id"},
          "list_ideas": READ, "list_editions": READ, "compare_sources": READ,
          "source_health": READ - {"profile", "topic"}, "list_feedback": READ,
          "feedback": {"project", "key", "assessment_id", "action", "undo", "reason"},
          "set_learning": {"project", "key", "enabled"}}
WRITES = {"feedback": {"project", "key", "assessment_id", "action"}, "set_learning": FIELDS["set_learning"]}


def validate(operation, args):
    if operation not in FIELDS or not isinstance(args, dict) or args.keys() - FIELDS[operation]:
        raise ValueError("Неизвестный запрос")
    if not WRITES.get(operation, {"project"}) <= args.keys():
        raise ValueError("Отсутствуют обязательные поля")
    if operation == "explain_event" and not args.keys() & {"event_id", "assessment_id"}:
        raise ValueError("Укажите ID события или оценки")
    for key, value in args.items():
        if key in ("undo", "enabled"):
            if type(value) is not bool:
                raise ValueError("Нужно логическое значение")
        elif key == "limit":
            if type(value) is not int or not 1 <= value <= 100:
                raise ValueError("Лимит от 1 до 100")
        elif not isinstance(value, str) or not value.strip() or len(value) > 500:
            raise ValueError("Нужна непустая строка")


class API:
    def __init__(self, archive, clock=now):
        self.archive = archive
        self.db = archive.db
        self.clock = clock
        self.audience = Audience(archive)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS api_clients (
                token_hash TEXT PRIMARY KEY, project TEXT NOT NULL, user TEXT NOT NULL,
                writable INTEGER NOT NULL, signing_key BLOB NOT NULL
            )""")

        self.db.execute("""
            CREATE TRIGGER IF NOT EXISTS expire_api_cursors AFTER DELETE ON grants
            BEGIN
                UPDATE api_clients SET signing_key=randomblob(32) WHERE project=OLD.project;
            END""")

    def revoke(self, project, user):
        with self.db:
            self.db.execute("DELETE FROM api_clients WHERE project=? AND user=?", (project, user))

    def issue(self, project, user, *, write=False):
        if not project.strip() or not user.strip() or type(write) is not bool:
            raise ValueError("Проверьте проект, пользователя и право записи")
        token = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("INSERT INTO api_clients VALUES (?,?,?,?,randomblob(32))",
                            (digest(token), project, user, write))
        return token

    def call(self, token, operation, args):
        validate(operation, args)
        with self.db:
            if operation not in WRITES:
                self.db.execute("BEGIN")
            client = self.db.execute("SELECT * FROM api_clients WHERE token_hash=?", (digest(token),)).fetchone()
            if not client or args.get("project") != client["project"]:
                raise PermissionError("Нет доступа")
            current = utc(self.clock())
            if operation in WRITES:
                if not client["writable"]:
                    raise PermissionError("Только чтение")
                actor = client["project"], client["user"]
                feedback = self.audience.feedback
                if operation == "set_learning":
                    applied = feedback.set_learning(*actor, args["enabled"], key=args["key"], at=current)
                else:
                    if args["assessment_id"] in contaminated(self.archive, client["project"]):
                        raise PermissionError("Оценка недоступна")
                    applied = feedback.record(*actor, args["assessment_id"], args["action"], at=current,
                                              key=args["key"], undo=args.get("undo", False),
                                              reason=args.get("reason"))
                return dict(schema=1, at=current, applied=applied)
            offset = 0
            at = utc(args.get("at", current))
            if "cursor" in args:
                pinned, position, _ = args["cursor"].split("|")
                offset = int(position)
                if offset <= 0 or ("at" in args and at != pinned):
                    raise ValueError("Неверный курсор")
                at = utc(pinned)
            if moment(at) > moment(current) or "start" in args and moment(args["start"]) > moment(at):
                raise ValueError("Неверный период")
            view = View(self.audience, client["user"], args, at)
            items = view.rows(operation)
            filters = {k: v for k, v in args.items() if k not in ("at", "cursor")}
            end = offset + args.get("limit", 20)
            if offset or end < len(items):
                identity = digest([operation, filters, at, [digest(row) for row in items], view.health, view.meta])

            def cursor(index):
                message = encode([identity, index]).encode()
                mac = hmac.digest(client["signing_key"], message, "sha256").hex()
                return f"{at}|{index}|{mac}"

            if offset and not hmac.compare_digest(cursor(offset).encode(), args["cursor"].encode()):
                raise ValueError("Срез изменился, начните заново")
            page = view.page(operation, items[offset:end])
            return dict(schema=1, at=at, items=page, incomplete=view.incomplete, **view.meta,
                        next_cursor=cursor(end) if end < len(items) else None)


def serve(api, port):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass  # Never log request targets, credentials or feedback.

        def reply(self, status, value):
            data = encode(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if not self.path.startswith("/v1/"):
                return self.reply(404, {"error": "unknown_version"})
            auth = self.headers.get("Authorization", "")
            if not auth.startswith("Bearer "):
                return self.reply(403, {"error": "forbidden"})
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 16384 or self.headers.get_content_type() != "application/json":
                    raise ValueError
                args = json.loads(self.rfile.read(size).decode())
                result = api.call(auth[7:], self.path[4:], args)
                self.reply(200, result)
            except PermissionError:
                self.reply(403, {"error": "forbidden"})
            except (ValueError, RecursionError, OverflowError):
                self.reply(400, {"error": "invalid_request_or_expired_cursor"})

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        print(server.server_port, flush=True)
        server.serve_forever()


def main():
    import argparse
    from pathlib import Path
    from .archive import Archive

    parser = argparse.ArgumentParser(description="Локальный API Radar")
    parser.add_argument("--db", type=Path, required=True)
    actions = parser.add_subparsers(dest="command", required=True)
    for action in ("issue", "revoke"):
        sub = actions.add_parser(action)
        sub.add_argument("project")
        sub.add_argument("user")
        if action == "issue":
            sub.add_argument("--write", action="store_true")
    actions.add_parser("serve").add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Архив не найден")
    with Archive(args.db) as archive:
        api = API(archive)
        if args.command == "issue":
            print(api.issue(args.project, args.user, write=args.write))
        elif args.command == "revoke":
            api.revoke(args.project, args.user)
        else:
            serve(api, args.port)


if __name__ == "__main__":
    main()
