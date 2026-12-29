"""One owner-controlled installation. Sending requires a separate bot process."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import shutil
import json
import os
from pathlib import Path
import time

from . import Archive, channels
from .search import Search
from .archive import digest, encode, utc
from .audience import Audience
from .bot import Bot
from .delivery import quiet, schedule as current_slot
from .desk import GRACE, Desk, Paused
from .events import moment
from .horizon import selected
from .editor import Editor, search_gateway
from .editor_demo import fixture
from .models import Models, Route
from .reader import Reader
from .pulse import Pulse
from .monitor import configure, once, emit, serve, timestamp
from .scheduler import Scheduler, iso


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def profiles(folder, options):
    config = read(folder / options["editor"])
    if "only" in options:
        config["profiles"] = {p: config["profiles"][p] for p in options["only"]}
        config["digest"] = {**config.get("digest", {}), "profile_order": options["only"]}
    return config


def expand(settings, folder):
    """A project of the desk names a file of feeds. Its sources and rights follow from that file."""
    from . import day

    for options in settings["projects"].values():
        if "recipient_env" in options:
            options["recipient"] = int(os.environ[options.pop("recipient_env")])
        if "feeds" not in options:
            continue
        entries = [e for e in read(folder / options["feeds"])["sources"] if not day.refusal(e)]
        urls = sorted({r["url"] for stage in ("reader", "editor") for r in options["desk"][stage]})
        options["entries"] = {"feed:" + e["name"]: e for e in entries}
        if len(options["entries"]) != len(entries):
            raise ValueError("Имена источников повторяются")
        options["sources"] = {name: dict(providers=urls) for name in options["entries"]}
    return settings


def schedule_feeds(queue, settings, inputs):
    for options in settings["projects"].values():
        for name, entry in options.get("entries", {}).items():
            # Feeds publish late, so each pass looks back. An unattended source is retried forever.
            queue.schedule(name, interval=entry.get("interval", options.get("feed_interval", 1800)),
                           overlap=36 * 3600, attempts=1_000_000)
            inputs[name, "live"] = dict(entry=entry)
    return inputs


def policies(settings):
    return {"shared": settings["shared"], "daily": settings.get("daily"), "projects": {
        name: {k: options.get(k) for k in ("sources", "budget", "recipient", "similarity", "vectors")}
        for name, options in settings["projects"].items()}}


def apply(archive, settings, *, new):
    db = archive.db
    projects = settings["projects"]
    recipients = [(name, p["recipient"]) for name, p in projects.items() if p.get("recipient") is not None]
    if any(type(user) is not int or not 0 < user < 2**63 for _, user in recipients):
        raise ValueError("Нужен числовой ID получателя")
    if new:
        db.execute("""CREATE TABLE installation(id TEXT PRIMARY KEY, fixture INTEGER, saved INTEGER,
                      policy TEXT, managed TEXT)""")
        db.execute("CREATE TABLE daily(project TEXT PRIMARY KEY, day TEXT)")
        with db:
            db.execute("INSERT INTO installation VALUES(hex(randomblob(16)),?,0,NULL,'[]')",
                       (int(settings["fixture"]),))
    db.executescript(Path(__file__).with_name("delivery.sql").read_text())
    previous = db.execute("SELECT managed FROM installation").fetchone()[0]
    managed = {(name, source) for name, p in projects.items() for source in p["sources"]}
    models = Models(archive)
    with db:
        db.execute("UPDATE installation SET policy=NULL")
    for name, source in json.loads(previous):
        if (name, source) not in managed:
            archive.revoke(name, source)
    for name, source in sorted(managed):
        archive.grant(name, source)
        models.allow(name, source, **projects[name]["sources"][source])
    models.budgets(settings["shared"], {name: p["budget"] for name, p in projects.items()},
                   daily=settings.get("daily"))
    with db:
        db.execute("DELETE FROM bot_recipients")
        db.executemany("INSERT INTO bot_recipients VALUES (?,?)", recipients)
        db.execute("""UPDATE bot_delivery SET status='revoked'
                      WHERE status IN ('pending','awaiting_assessment') AND NOT EXISTS
                      (SELECT 1 FROM bot_recipients r WHERE r.project=bot_delivery.project
                       AND r.recipient=bot_delivery.recipient)""")
        db.execute("UPDATE installation SET policy=?,managed=?",
                   (digest(policies(settings)), encode(sorted(managed))))


def update_index(archive, name, models, at, clock):
    return Search(models).index(name, at=at, exclude_sources=channels.excluded(archive, name),
                                clock=clock, batch_size=4 if models.vectors else 256)


def edit(archive, name, models, config, at, recipient=None, web_search=None, *, similarity=False, clock=None):
    editor = Editor(archive, models, config, web_search=web_search)
    bot = Bot(archive, name, recipient, None) if recipient is not None else None
    result = editor.run(name, at=at, on_saved=bot.on_saved if bot else None)
    if similarity is True:
        result["index"] = update_index(archive, name, models, at, clock)
        result["usage"] = models.usage(name)
    return result


def publish_preview(archive, name, options, folder, offline, at, schedule_index=None):
    config = profiles(folder, options)
    search = None
    vectors = []
    if offline:
        routes = [Route("https://demo.invalid/v1", "fixture", "fixture", 1, 1)]
    else:
        def route(settings):
            values = dict(settings)
            return Route(key=os.environ[values.pop("key_env")], **values)

        routes = [route(r) for r in options["routes"]]
        if options.get("similarity") is True:
            vectors = [route(r) for r in options.get("vectors", [])]
        if web := config.get("web"):
            search = search_gateway(web, os.environ[web["key_env"]])
    models = Models(archive, text=routes, vectors=vectors, transport=fixture if offline else None)
    result = edit(archive, name, models, config, at, options.get("recipient"), search,
                  similarity=options.get("similarity") is True and schedule_index is None,
                  clock=None if offline else lambda: iso(time.time()))
    if options.get("similarity") is True and schedule_index:
        schedule_index(vectors, at)
    result["daily"] = daily(archive, name, options, config, at)
    return result


def daily(archive, project, options, config, at):
    """Compare the last closed UTC day. Keep only a watermark, never copies of private examples."""
    profiles = [key for key, p in config["profiles"].items() if p.get("purpose") == "telegram"]
    day = moment(at).replace(hour=0, minute=0, second=0, microsecond=0)
    stamp = day.date().isoformat()
    db = archive.db
    if not profiles or db.execute("SELECT 1 FROM daily WHERE project=? AND day>=?", (project, stamp)).fetchone():
        return {}
    audience = Audience(archive, options.get("own_source"))
    result = {}
    for profile in profiles:
        result[profile] = audience.compare(
            project, str(options.get("recipient", "preview")), profile=profile,
            start=(day-timedelta(days=1)).isoformat(), at=(day-timedelta(microseconds=1)).isoformat(),
            limit=options.get("compare_limit", 5))
    with db:
        db.execute("INSERT OR REPLACE INTO daily VALUES (?,?)", (project, stamp))
    return result


def status(archive, path):
    db = archive.db
    models = Models(archive)
    today = models.today()
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    projects = {}

    def counts(table, name):
        if table not in tables:
            return {}
        return dict(db.execute(f"SELECT status,count(*) FROM {table} WHERE project=? GROUP BY status", (name,)))

    for name, in db.execute("SELECT DISTINCT project FROM grants"):
        projects[name] = dict(usage=models.usage(name), assessments=counts("assessments", name),
                              delivery=counts("bot_delivery", name))
    return dict(today=today, projects=projects, targets=Scheduler(archive).health(), horizon=selected()["commit"],
                free_bytes=shutil.disk_usage(path.parent).free, schema=db.execute("PRAGMA user_version").fetchone()[0],
                quarantine=db.execute("SELECT count(*) FROM quarantine").fetchone()[0])


def desk(archive, name, options, folder, **replace):
    def models(stage):
        routes = [Route(key=os.environ[r["key_env"]], **{k: v for k, v in r.items() if k != "key_env"})
                  for r in options["desk"][stage]]
        return Models(archive, text=routes)

    return Desk(archive, name, options["recipient"], reader=models("reader"), editor=models("editor"),
                interests=(folder / options["desk"]["interests"]).read_text(encoding="utf-8"), **replace)


def urgent_now(bot, settings, row, at, hold):
    """A message out of turn makes sense when it can be sent at once and no digest is near."""
    now = moment(at).astimezone(bot.zone())
    upcoming = current_slot(settings, now)[1]
    return (not hold and not row["paused"] and not quiet(settings, now) and bot._left(settings, now, True) > 0
            and (upcoming is None or upcoming - now > timedelta(minutes=40)))


def desk_step(editor, bot, at, *, hold=False, ideas=2):
    """Review what came and edit the digest when its time has come. A pause also stops the spending on digests."""
    row = bot._settings()
    settings = json.loads(row["settings"])
    slot = None if row["paused"] or hold else current_slot(settings, moment(at).astimezone(bot.zone()))[0]
    report = editor.step(at, slot=slot and utc(slot.isoformat()), limit=settings["digest_limit"], on_saved=bot.on_saved)
    if editor.idle_until:
        return report
    if urgent_now(bot, settings, row, at, hold):
        try:
            report["urgent"] = editor.alarm(at, bot.on_saved)
        except Paused as stop:
            report["urgent"] = str(stop)
    pulse = Pulse(editor)
    done = slot and editor.slot(utc(slot.isoformat()))
    try:
        if done and done["state"] == "done" and moment(at) - slot < GRACE:
            # The first digest of a day brings the ideas for its posts.
            found = pulse.step(at, slot.date().isoformat(), limit=ideas, on_saved=bot.on_saved)
            report["ideas"] = found and len(found)
    except Paused as stop:
        report["ideas"] = str(stop)
    try:
        report["sorted"] = pulse.sort(at)
    except Paused as stop:
        report["sorted"] = str(stop)
    return report


WARMUP = 300    # after a start the feeds are read first, then a digest may use up its slot


def desk_consumer(path, name, options, folder):
    def run(stop):
        with Archive(path) as archive:
            editor, bot = desk(archive, name, options, folder), Reader(archive, name, options["recipient"], None)
            started = time.monotonic()
            while not stop.is_set():
                try:
                    report = desk_step(editor, bot, iso(time.time()), hold=time.monotonic() - started < WARMUP)
                except Exception as exc:
                    editor.rest(iso(time.time()))
                    # Collection must go on. The type is enough to find the place, the text may quote a source.
                    emit(dict(event="desk_error", project=name, kind=type(exc).__name__))
                else:
                    if any(report.values()):
                        emit(dict(event="desk", project=name, **report))
                stop.wait(options.get("interval", 60))
    return run


def consumer(path, name, options, folder, offline):
    if "desk" in options:
        return desk_consumer(path, name, options, folder)
    interval = options.get("interval", 60)
    if type(interval) is not int or interval < 1:
        raise ValueError("Нужен положительный интервал редактора")

    def index(vectors, at):
        try:
            with Archive(path) as archive:
                update_index(archive, name, Models(archive, vectors=vectors), at, lambda: iso(time.time()))
        except Exception:
            emit(dict(event="index_error", project=name))

    def run(stop):
        # One outstanding batch per project. A slow vector provider cannot delay
        # the editor or build up a second, unbounded queue of old snapshots.
        with Archive(path) as archive, ThreadPoolExecutor(max_workers=1) as pool:
            current = None

            def schedule_index(vectors, at):
                nonlocal current
                if not stop.is_set() and (current is None or current.done()):
                    current = pool.submit(index, vectors, at)

            while not stop.is_set():
                try:
                    result = publish_preview(archive, name, options, folder, offline, iso(time.time()), schedule_index)
                except Exception:
                    # An invalid response or provider timeout must not halt ingestion.
                    emit(dict(event="editor_error", project=name))
                else:
                    orders = {k: [day["orders"] for day in v["days"]] for k, v in result["daily"].items()}
                    emit(dict(event="editor", project=name, assessments=len(result["assessments"]),
                              editions=len(result["editions"]), daily=orders))
                stop.wait(interval)
    return run


def execute(archive, args):
    if args.command == "status":
        return status(archive, args.db)
    folder, settings = args.config.parent, args.settings
    offline = settings["fixture"]
    if args.command != "init":
        row = archive.db.execute("SELECT * FROM installation").fetchone()
        if row["fixture"] != offline or row["saved"]:
            raise ValueError("Нужен рабочий архив соответствующего режима")
    if args.command in {"init", "apply"}:
        apply(archive, settings, new=args.command == "init")
        return {"projects": list(settings["projects"])}
    if row["policy"] != digest(policies(settings)):
        raise ValueError("Проверьте права и лимиты перед явным применением настроек")
    at = utc(args.at) if args.at else iso(time.time())
    queue = Scheduler(archive, clock=(lambda: timestamp(at)) if args.at else time.time)
    inputs = configure(queue, folder / settings["monitor"], []) if settings.get("monitor") else {}
    schedule_feeds(queue, settings, inputs)
    if offline and any(isinstance(v, dict) and v.get("fixtures") is None for v in inputs.values()):
        raise ValueError("Нет записи ответа для автономной проверки")
    if args.command == "run":
        consumers = [consumer(args.db, name, options, folder, offline)
                     for name, options in settings["projects"].items()]
        return serve(args.db, inputs, queue, consumers=consumers)
    once(queue, inputs)
    return {name: desk_step(desk(archive, name, options, folder), Reader(archive, name, options["recipient"], None), at)
            if "desk" in options else publish_preview(archive, name, options, folder, offline, at)
            for name, options in settings["projects"].items()}


def main():
    parser = argparse.ArgumentParser(description="Сбор и подготовка выпусков Radar")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("command", choices=["init", "apply", "once", "status", "run", "backup", "restore"])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--external", action="store_true")
    parser.add_argument("--at")
    parser.add_argument("--to", type=Path)
    parser.add_argument("--journal", type=Path)
    args = parser.parse_args()
    if args.command in {"backup", "restore"}:
        from .recovery import copy_database
        if not args.to or bool(args.journal) != (args.command == "restore"):
            parser.error("Нужен --to, для восстановления также --journal")
        return emit(copy_database(args.db, args.to, args.journal))
    if args.command != "status":
        if not args.config:
            parser.error("Нужна конфигурация --config")
        args.settings = read(args.config)
        if type(args.settings.get("fixture")) is not bool or args.settings["fixture"] == args.external:
            parser.error("Укажите fixture=true для демонстрации или fixture=false с --external")
        if not args.settings.get("projects"):
            parser.error("Нет проектов")
        expand(args.settings, args.config.parent)
    if args.at and (args.command != "once" or args.external):
        parser.error("Управляемые часы доступны только в автономном режиме once")
    if args.command == "init":
        args.db.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        args.db.touch(mode=0o600, exist_ok=False)
    elif not args.db.is_file():
        parser.error("Архив не найден")
    with Archive(args.db) as archive:
        result = execute(archive, args)
        if result is not None:
            emit(result)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"Операция не выполнена ({type(exc).__name__}). Проверьте конфигурацию, "
                         "режим, бюджеты и пути установки.") from None
