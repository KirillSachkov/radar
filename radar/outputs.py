"""Operator-only destinations for a prepared edition."""
from dataclasses import dataclass, field
import json
from pathlib import Path

from .archive import digest, encode
from . import output_files
from .assessments import Assessments
from .horizon import call, job
from .output_transport import Broker


@dataclass(frozen=True)
class Destination:
    kind: str
    address: str = field(repr=False)
    sources: list[str]
    settings: dict = field(default_factory=dict, repr=False)
    network: bool = False


class Outputs:
    def __init__(self, archive, project, *, public_sources=(), destination=None, receiver=None):
        self.db = archive.db
        self.store = Assessments(archive)
        self.project = project
        self.public_sources = set(public_sources)
        self.route, self.receiver = destination, receiver
        self.db.executescript(Path(__file__).with_suffix(".sql").read_text())

    def _edition(self, key, permitted=None):
        row = self.db.execute("SELECT snapshot FROM editions WHERE project=? AND edition_id=?",
                              (self.project, key)).fetchone()
        if not row:
            raise PermissionError("Выпуск недоступен")
        if permitted is not None:
            versions = self.store.edition_versions(self.project, [key])
            if not versions or not set(versions.values()) <= permitted:
                raise PermissionError("Источники не разрешены для этого выхода")
            for version in versions:
                if any(json.loads(r[0]).get("visibility", "public") != "public" for r in self.db.execute(
                        "SELECT details FROM observations WHERE version_id=?", (version,))):
                    raise PermissionError("Закрытая публикация")
        return json.loads(row[0])

    def save(self, key, *, site=False):
        allowed = self.public_sources if site else None
        edition = self._edition(key, allowed)
        files = call("outputs", kind="archive", date=edition["at"][:10],
                     markdown=edition["markdown"], site=site)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._edition(key, allowed)
            folder = output_files.directory(self.db, self.project)
            self.db.execute("""
                CREATE TRIGGER IF NOT EXISTS expire_local_outputs AFTER DELETE ON editions
                BEGIN SELECT expire_output(OLD.project, OLD.edition_id); END""")
            self.db.execute("""
                CREATE TRIGGER IF NOT EXISTS expire_private_outputs AFTER INSERT ON observations
                WHEN instr(NEW.details,'"visibility"') AND json_extract(NEW.details,'$.visibility') IS NOT 'public'
                BEGIN
                    SELECT expire_output(project, edition_id) FROM (
                        SELECT DISTINCT project, edition_id FROM assessment_inputs
                        JOIN edition_inputs USING(assessment_id) WHERE version=NEW.version_id
                    );
                END""")
            jobs = [self.store.get(self.project, a) for a in edition["assessment_ids"]] if site else None
            output_files.save(folder, edition, files, jobs)
            return folder

    def journal(self):
        rows = self.db.execute("SELECT * FROM output_log WHERE project=? ORDER BY id", (self.project,))
        attempts = []
        for row in rows:
            data = dict(row)
            data.update(json.loads(data.pop("outcome")))
            attempts.append(data)
        return attempts

    def subscriptions(self):
        from .output_mail import inbox, mailbox
        route, access = self._destination()
        if route.kind != "email":
            raise ValueError("Нужен почтовый выход")
        identity = mailbox(route, access, self.project, digest(route.address.casefold()))
        with inbox(route, self.receiver) as messages:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                subscribed = bool(self.db.execute("""
                    SELECT 1 FROM output_readers WHERE project=? AND mailbox=? AND recipient=? AND access=?
                    """, identity).fetchone())
                if not messages:
                    return subscribed
                subscribed = call("outputs", kind="email", address=route.address, settings=route.settings,
                                  messages=messages, subscribed=subscribed, date=None)
                if subscribed:
                    self.db.execute("INSERT OR IGNORE INTO output_readers VALUES (?,?,?,?)", identity)
                else:
                    self.db.execute("""
                        DELETE FROM output_readers WHERE project=? AND mailbox=? AND recipient=? AND access=?
                        """, identity)
                return subscribed

    def _destination(self):
        route = self.route
        if not isinstance(route, Destination) or not route.address or (
                self.receiver is None and route.network is not True):
            raise PermissionError("Выход выключен")
        if route.kind not in {"email", "wechat", "generic", "feishu", "lark", "slack", "discord", "dingtalk", "wecom"}:
            raise ValueError("Неизвестный выход")
        return route, "fixture" if self.receiver is not None else "network"

    @job()
    def deliver(self, key, language, *, failure=False):
        route, access = self._destination()
        allowed = set(route.sources)
        if route.kind == "email" and failure:
            raise ValueError("Уведомления о сбое доступны по вебхуку и в WeChat")
        purpose = "failure" if failure else "digest"
        recipient = digest(route.address.casefold() if route.kind == "email" else route.address)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            edition = self._edition(key, allowed)
            if edition["mode"] != "live" or language not in edition["markdown"]:
                raise PermissionError("Архивный выпуск или неверный язык")
            jobs = [self.store.get(self.project, a) for a in edition["assessment_ids"]]
            changes = {j["change_id"] for j in jobs}
            tokens = [digest([self.project, access, recipient, change, language, purpose]) for change in changes]
            if any(self.db.execute("SELECT 1 FROM output_claims WHERE token=?", (t,)).fetchone() for t in tokens):
                return {"status": "duplicate"}
            attempt = self.db.execute("""
                INSERT INTO output_log(project,edition_id,kind,recipient,language,purpose,access)
                VALUES (?,?,?,?,?,?,?)""",
                (self.project, key, route.kind, recipient, language, purpose, access)).lastrowid
            # Reserve before I/O. A crash or timeout leaves unknown, never an automatic retry.
            self.db.executemany("INSERT INTO output_claims VALUES (?,?)", [(t, attempt) for t in tokens])
        result = self._send(edition, jobs, language, failure, allowed)
        with self.db:
            self.db.execute("UPDATE output_log SET outcome=? WHERE id=?", (encode(result), attempt))
            if result["status"] in {"skipped", "failed"}:
                self.db.execute("DELETE FROM output_claims WHERE attempt=?", (attempt,))
        return result

    def _send(self, edition, jobs, language, failure, allowed):
        if self.route.kind == "email":
            try:
                if not self.subscriptions():
                    return dict(status="skipped", reason="unsubscribed")
            except Exception:
                return dict(status="failed", reason="imap")
        broker = Broker(self.route, self.receiver, lambda: self._edition(edition["edition_id"], allowed))
        try:
            return broker.send(
                date=edition["at"][:10], lang=language, failure=failure,
                summary=edition["markdown"][language], overview=edition["overview"][language],
                jobs=[dict(id=j["assessment_id"], url=j["source_url"], profile=j["profile"],
                           score=j["score"], artifact=j["artifacts"][language], card=j["cards"][language])
                      for j in jobs])
        except (OSError, RuntimeError, KeyError, ValueError):
            return {"status": "unknown"}


def main():
    import argparse
    from .archive import Archive

    parser = argparse.ArgumentParser(description="Сохранённые выпуски Radar без сети")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--language", default="ru")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--demo", action="store_true", help="Копия сайта и тестовый вебхук для демо редактора")
    action.add_argument("--journal", action="store_true", help="Журнал попыток")
    action.add_argument("--archive", metavar="ID", help="Сохранить Markdown выпуска")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Нужна база редактора")
    with Archive(args.db) as archive:
        if args.demo:
            demo = Destination("generic", "https://demo.invalid/receive", ["demo:video"],
                               {"request_body": {"text": "#{summary}"}})

            def receive(request):
                return {"status": 200 if json.loads(request["body"])["text"] else 400}

            output = Outputs(archive, args.project, public_sources=demo.sources, destination=demo, receiver=receive)
            row = archive.db.execute("""
                SELECT edition_id FROM editions WHERE project=? ORDER BY at DESC,rowid DESC LIMIT 1
                """, (args.project,)).fetchone()
            if not row:
                parser.error("Сначала подготовьте демонстрационный выпуск через radar.editor")
            key = row[0]
            folder = output.save(key, site=True)
            result = dict(edition_id=key, index=str(folder / "site/index.html"), access="fixture",
                          delivery=output.deliver(key, args.language))
        else:
            output = Outputs(archive, args.project)
            result = dict(folder=str(output.save(args.archive))) if args.archive else output.journal()
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
