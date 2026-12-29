"""Offline load fixture for scripts/load.py. Does not read an existing archive."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
from multiprocessing import Process
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time

from . import Archive
from .bot import Bot
from .editor_demo import fixture
from .horizon import PIN
from .models import Models, Rejected, Route
from .scheduler import Scheduler, iso
from .search import Search
from .service import edit

START = 1798416000
OUTAGE = 12
ROUTE = Route("https://demo.invalid/v1", "fixture", "fixture", 1, 1)
PROFILE = {"profiles": {"tech-news": {"threshold": 7, "topic_dedup": False}},
           "digest": {"max_items": 100}}
SOURCES = [f"telegram:{10000+i}" for i in range(100)]


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def setup(path):
    with Archive(path) as archive:
        queue = Scheduler(archive, clock=lambda: START)
        models = Models(archive)
        models.budgets(10000000, {"news": 10000000})
        for source in SOURCES:
            queue.schedule(source, mode="archive", start=START-86400, until=START, interval=86400)
            archive.grant("history", source)
            models.allow("history", source, index=True)
            archive.grant("news", source)
        archive.grant("news", "wire")
        models.allow("news", "wire", providers=[ROUTE.url])
        queue.schedule("wire", interval=3600)
        Bot(archive, "news", 1, None, timezone="UTC", quiet=["00:00", "00:00"],
            slots=[f"{h:02d}:00" for h in range(24)], digest_limit=100, urgent_limit=1000)


def packet(job):
    if job.mode == "archive":
        items = [dict(external_id=str(i), source_url=f"https://example.org/{job.source}/{i}",
                      published_at=job.start, text=f"Поиск повторов, заметка {i} о канале {job.source}")
                 for i in range(2000)]
    else:
        hour = int(job.observed_at[11:13])
        items = []
        for i in range(hour*1000//24, (hour+1)*1000//24):
            stamp = START+hour*3600
            if i == 500:
                stamp -= 41400  # Fresh at observation. Too late for urgent delivery after recovery.
            items.append(dict(external_id=str(i), source_url=f"https://example.org/live/{i}",
                              published_at=iso(stamp), primary=True, text=f"Atlas v{i}.0 доступен"))
    return dict(schema=1, mode=job.mode, source=job.source, run=job.run, items=items,
                observed_at=job.observed_at, adapter_revision="load:1", next_cursor=job.end)


def backfill(path, hour):
    start = time.monotonic()
    with Archive(path) as archive:
        queue = Scheduler(archive, clock=lambda: START+hour*3600)
        for _ in range((hour+1)*100//24 - hour*100//24):
            require(queue.step(packet, mode="archive")["status"] == "success", "Ошибка импорта")
    return time.monotonic() - start


def unavailable(route, body):
    raise Rejected()


def phase(path, first, last, started, realtime):
    with Archive(path) as archive, ThreadPoolExecutor(max_workers=1) as pool:
        for hour in range(first, last):
            if realtime:
                time.sleep(max(0, started+hour*3600-time.monotonic()))
            stamp = START+hour*3600
            queue = Scheduler(archive, clock=lambda: stamp)
            at = iso(stamp)
            if hour == OUTAGE+1:
                require(any(t["lease_until"] for t in queue.health()), "Нет прерванного импорта")
            task = pool.submit(backfill, path, hour)
            if hour == 23:
                task.result()
            clock = time.monotonic()
            require(queue.step(packet, mode="live")["status"] == "success", "Пропуск потока")
            models = Models(archive, text=[ROUTE], transport=unavailable if hour == OUTAGE else fixture)
            result = edit(archive, "news", models, PROFILE, at, recipient=1)
            elapsed = time.monotonic()-clock
            jobs = result["assessments"]
            pending = sum(j["status"] == "pending" for j in jobs)
            if hour == OUTAGE:
                require(pending == len(jobs) > 0 and not result["editions"], "Нет очереди при отказе")
            else:
                require(not pending and jobs and all(j.get("cards") for j in jobs), "Нет карточек")
            deliveries = []

            def send(method, payload):
                lines = payload["text"].splitlines()
                require(method == "sendMessage" and lines[4].startswith("https://example.org/live/"),
                        "Доставка из архива")
                deliveries.append([lines[4], not payload["disable_notification"]])
                return {"message_id": len(deliveries)}

            bot = Bot(archive, "news", 1, send)
            bot.tick(at=at)
            bot.tick(at=at)
            record = dict(hour=hour, elapsed=elapsed, pending=pending, imports=task.result(),
                          shown=deliveries, delays=[hour-int(j["change"]["first_seen_at"][11:13])
                                                     for j in jobs if j.get("cards")])
            with path.with_suffix(".jsonl").open("a") as out:
                print(json.dumps(record), file=out)
            print(f"{hour+1}/24 · {len(jobs)} решений · {pending} в очереди · {elapsed:.3f} с", file=sys.stderr,
                  flush=True)
            if hour == OUTAGE:
                require(queue.claim(mode="archive") is not None, "Нет работы")
                os._exit(19)


def stats(times):
    return {"median": statistics.median(times), "p90": sorted(times)[math.ceil(.9*len(times))-1]}


def measure(path):
    rows = [json.loads(line) for line in path.with_suffix(".jsonl").read_text().splitlines()]
    sent = [s for row in rows for s in row["shown"]]
    require(len(sent) == len({s[0] for s in sent}) == 1000, "Потеря или повтор доставки")
    require(["https://example.org/live/500", False] in sent, "Устаревшее срочное")
    normal = [r["elapsed"] for r in rows for lag in r["delays"] if not lag]
    delay = [lag*3600 for r in rows for lag in r["delays"]]
    imports = sum(row["imports"] for row in rows)
    with Archive(path) as archive:
        pending = [t for t in Scheduler(archive, clock=lambda: START+86400).health()
                   if t["mode"] == "archive" and not t["finished"]]
        require(not pending, "Есть незавершённые архивы")
        for project, mode, n in [("news", "live", 1000), ("history", "archive", 200000)]:
            accepted = sum(r["accepted"] for r in archive.reports(project) if r["mode"] == mode)
            require(accepted == n, "Потеря принятых записей")
        search = Search(Models(archive))
        at = iso(START+86400)
        before = time.monotonic()
        require(search.index("history", at=at, mode="archive")["indexed"] == 200000, "Ошибка индекса")
        index_time = time.monotonic()-before
        queries = []
        for n in range(100):
            before = time.monotonic()
            hits = search.search("history", f"заметка {n+1000} {n+10000}", at=at)
            queries.append(time.monotonic()-before)
            require(len(hits) == 1 and hits[0]["source"] == SOURCES[n], "Ошибка поиска")
        bot = Bot(archive, "news", 1, None)
        cards = bot.store.list("news", at=at)
        require(len(cards) == 1000 and all(c["status"] == "selected" for c in cards), "Ошибка очереди")
        require(bot.status(at=at)["delivery"] == {"sent": 1000}, "Ошибка журнала")
        usage = bot.models.usage("news")
    return dict(archive=200000, live=1000, cards=len(cards), delivered=len(sent), pending=0,
                outage_pending=rows[OUTAGE]["pending"], recovered=sum(t > 0 for t in delay),
                full_archive_wall_s=rows[-1]["elapsed"], max_virtual_delay_s=max(delay), virtual_delay_s=stats(delay), healthy_wall_s=stats(normal),
                disk_bytes=path.stat().st_size, import_active_s=imports, import_rate=200000/imports,
                index_s=index_time, search_s=stats(queries), usage=usage)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--realtime", action="store_true")
    realtime = parser.parse_args().realtime
    group = Path("/sys/fs/cgroup")
    memory = int((group / "memory.max").read_text())
    quota, period = map(int, (group / "cpu.max").read_text().split())
    require(memory == 4*1024**3 and quota == 2*period, "Нужны 4 ГиБ и два ядра")
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "load.db"
        setup(path)
        start = time.monotonic()
        for first, last, code in [(0, OUTAGE+1, 19), (OUTAGE+1, 24, 0)]:
            process = Process(target=phase, args=(path, first, last, start, realtime))
            process.start()
            process.join()
            require(process.exitcode == code, "Сбой рабочего процесса")
        if realtime:
            time.sleep(max(0, start+86400-time.monotonic()))
        elapsed = time.monotonic()-start
        result = measure(path)
        peak = int((group / "memory.peak").read_text())
        events = dict(line.split() for line in (group / "memory.events").read_text().splitlines())
        result.update(host=platform.platform(), python=platform.python_version(), horizon=PIN["commit"],
                      memory_bytes=memory, cpus=quota/period, peak_bytes=peak, oom=int(events["oom_kill"]),
                      elapsed_s=elapsed, virtual_hours=24, realtime=realtime)
        print(json.dumps(result, indent=2))
        require(not result["oom"] and result["healthy_wall_s"]["p90"] <= 600, "Превышен лимит")


if __name__ == "__main__":
    main()
