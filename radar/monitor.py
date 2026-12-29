"""Local monitor administration. Configuration and diagnostics never include credentials."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import shutil
import signal
from threading import Event
import time

from . import Archive
from .archive import utc
from .horizon import rss_packet
from .scheduler import Scheduler, iso


def timestamp(text):
    return int(datetime.fromisoformat(utc(text).replace("Z", "+00:00")).timestamp())


def configure(queue, path, projects):
    inputs = {}
    for entry in json.loads(path.read_text(encoding="utf-8")):
        source, mode = entry["source"], entry.get("mode", "live")
        key = source, mode
        if key in inputs:
            raise ValueError("Повторная цель")
        if "feed" in entry:
            inputs[key] = path.parent / entry.pop("feed")
        else:
            filename, name = entry.pop("input").split("#")
            inputs[key] = json.loads((path.parent / filename).read_text(encoding="utf-8"))[name]
        for field in ("start", "until"):
            if field in entry:
                entry[field] = timestamp(entry[field])
        queue.schedule(**entry)
        for project in projects:
            queue.archive.grant(project, source)
    if not inputs:
        raise ValueError("Нет целей")
    return inputs


def collect(inputs, job, archive, glance=None):
    options = inputs[job.source, job.mode]
    if isinstance(options, dict) and "entry" in options:
        from . import day
        start = job.start
        if options["entry"].get("role") == "own":
            # What the reader published in a month tells his subjects, so the window is wider than that of news.
            start = min(start, iso(datetime.fromisoformat(job.end.replace("Z", "+00:00")).timestamp() - 30 * 86400))
        packet = day.read(options["entry"], run=job.run, start=start, end=job.end, fixtures=options.get("fixtures"),
                          glance=glance)
        packet = {**packet, "source": job.source, "observed_at": job.observed_at, "compact": True}
        if options["entry"]["type"] == "telegram_web":
            from . import pulse
            pulse.save(archive, packet)
        return packet
    if isinstance(options, Path):
        packet = rss_packet(source=job.source, run=job.run, start=job.start, end=job.end,
                            url="https://demo.invalid/rss", body=options.read_text(encoding="utf-8"))
    else:
        from .sources import fetch
        packet = fetch(job, options, archive=archive)
    return {**packet, "mode": job.mode, "observed_at": job.observed_at}


def emit(data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def once(queue, inputs):
    remaining = set(inputs)
    queue.targets = remaining

    def fetch(job):
        remaining.remove((job.source, job.mode))
        return collect(inputs, job, queue.archive)

    while queue.step(fetch):
        pass


def serve(path, inputs, observer, *, consumers=(), lanes=2):
    from .day import Glance

    stop, glance = Event(), Glance()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    def worker(mode):
        with Archive(path) as archive:
            queue = Scheduler(archive, targets=inputs, brief=True)
            while not stop.is_set():
                if not queue.step(lambda job: collect(inputs, job, archive, glance), mode=mode):
                    stop.wait(0.25)

    # Live reads have dedicated slots, even while a history window is in flight.
    lanes = [mode for mode in (*["live"] * lanes, "archive") if any(k[1] == mode for k in inputs)]
    with ThreadPoolExecutor(max_workers=len(lanes)+len(consumers)) as workers:
        running = [workers.submit(worker, mode) for mode in lanes]
        running.extend(workers.submit(consume, stop) for consume in consumers)
        warnings = set()
        try:
            while not stop.is_set():
                for future in running:
                    if future.done():
                        future.result()
                for target in observer.health():
                    key = target["source"], target["mode"]
                    if key not in inputs:
                        continue
                    if target["warning"] and key not in warnings:
                        emit({"event": "lagging", "target": target})
                        warnings.add(key)
                    elif key in warnings and not target["missed"]:
                        emit({"event": "recovered", "target": target})
                        warnings.remove(key)
                stop.wait(0.5)
        finally:
            stop.set()


def main():
    parser = argparse.ArgumentParser(description="Сбор и диагностика Radar")
    parser.add_argument("--db", type=Path, default=Path(".local/monitor.sqlite"))
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("once", "run", "status"):
        sub = commands.add_parser(name)
        if name != "run":
            sub.add_argument("--at")
        if name != "status":
            sub.add_argument("--config", type=Path, required=True)
            sub.add_argument("--grant-project", action="append", default=[])
    for name in ("pause", "resume", "retry"):
        sub = commands.add_parser(name)
        sub.add_argument("source")
        sub.add_argument("--mode", choices=["live", "archive"], default="live")
    args = parser.parse_args()
    args.db.parent.mkdir(exist_ok=True, parents=True)
    clock = time.time
    if getattr(args, "at", None):
        at = timestamp(args.at)
        clock = lambda: at
    with Archive(args.db) as archive:
        queue = Scheduler(archive, clock=clock)
        if args.command in {"run", "once"}:
            inputs = configure(queue, args.config, args.grant_project)
            if args.command == "run":
                return serve(args.db, inputs, queue)
            once(queue, inputs)
        elif args.command != "status":
            if not getattr(queue, args.command)(args.source, args.mode):
                raise ValueError("Изменения невозможны")
        emit({"targets": queue.health(), "free_bytes": shutil.disk_usage(args.db.parent).free})


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Ошибка мониторинга. Проверьте конфигурацию, базу и состояние целей.") from None
