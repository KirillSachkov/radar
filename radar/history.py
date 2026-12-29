"""Offline import of an authorized, single public Telegram channel JSON export."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from . import channels
from .archive import Archive, digest, utc

COUNTERS = ("views", "forwards", "reactions", "replies")


def _timestamp(message, field):
    stamp = message.get(field + "_unixtime")
    if stamp is not None:
        return utc(datetime.fromtimestamp(int(stamp), timezone.utc).isoformat())
    return utc(message[field]) if message.get(field) else None


def _counter(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("Ожидается неотрицательный счётчик или null")
    return value


def _metrics(message):
    values = {field: message.get(field) for field in COUNTERS}
    if isinstance(values["reactions"], list):
        counts = [_counter(entry.get("count")) for entry in values["reactions"]]
        values["reactions"] = None if None in counts else sum(counts)
    return {field: _counter(value) for field, value in values.items()}


class Export:
    def __init__(self, data, handle, observed_at):
        self.source = channels.source_id(data.get("id"))
        self.observed_at = utc(observed_at)
        if data.get("type") != "public_channel" or not re.fullmatch(r"[a-z][a-z0-9_]{3,31}", handle.lower()):
            raise ValueError("Нужны экспорт одного открытого канала и его публичное имя")
        self.handle = handle.lower()
        messages = data["messages"]
        ids = [row["id"] for row in messages]
        if (any(type(i) is not int or i < 1 for i in ids) or len(set(ids)) != len(ids)
                or any(row["type"] not in ("message", "service") for row in messages)):
            raise ValueError("Проверьте типы сообщений и уникальность ID в одном срезе")
        ids.sort()
        self.posts = [row for row in messages if row["type"] == "message"]
        self.key = digest([data, self.handle, self.observed_at])
        self.name = data.get("name")
        dates = [d for post in self.posts if (d := _timestamp(post, "date"))]
        seen = _dt(self.observed_at)
        if any(_dt(date) > seen for date in dates):
            raise ValueError("Публикация позже времени выгрузки")
        albums = {str(row["grouped_id"]) for row in self.posts if row.get("grouped_id") is not None}
        gaps = [[a + 1, b - 1] for a, b in zip(ids, ids[1:]) if b > a + 1]
        metrics = [_metrics(row) for row in self.posts]
        self.coverage = dict(
            source=self.source, handle=self.handle, observed_at=self.observed_at,
            albums=len(albums), posts=len(self.posts), service=len(ids) - len(self.posts), external_requests=0,
            first_id=ids[0] if ids else None, last_id=ids[-1] if ids else None,
            start=min(dates, key=_dt, default=None), end=max(dates, key=_dt, default=None),
            undated=len(self.posts) - len(dates), id_gaps=gaps,
            missing_id_fraction=sum(b - a + 1 for a, b in gaps) / (ids[-1] - ids[0] + 1) if ids else None,
            available={field: sum(row[field] is not None for row in metrics) for field in COUNTERS},
        )

    def plan(self, archive, project):
        grant = channels.subscriptions(archive, project).get(self.source, {})
        return {**self.coverage, "allowed": grant.get("handle") == self.handle,
                "permissions": {key: grant.get(key, False) for key in ("collect", "store", "read")}}

    def _offset(self, archive, project, pending=""):
        if not self.plan(archive, project)["allowed"]:
            raise PermissionError("Требуется подтверждение доступа и имени канала")
        # A different export or another archive job can own the latest source cursor.
        row = archive.db.execute("""
            SELECT report FROM batches WHERE source=? AND mode='archive'
            AND run GLOB ? AND run<>? ORDER BY id DESC LIMIT 1
        """, (self.source, f"export-{self.key}:*", pending)).fetchone()
        return json.loads(row[0])["next_cursor"]["offset"] if row else 0

    def ingest(self, archive, project, *, batch_size=100, max_batches=None):
        if not 1 <= batch_size <= 1000 or (max_batches is not None and max_batches < 1):
            raise ValueError("Размер пакета от 1 до 1000, число пакетов положительно")

        def guard():
            # Archive calls this inside its write transaction, before advancing.
            if self._offset(archive, project, run) != offset:
                raise RuntimeError("Позиция импорта изменилась, повторите запуск")

        offset = self._offset(archive, project)
        accepted = unchanged = rejected = 0
        # An empty file gets one diagnostic batch and no observations.
        stop = max(1, len(self.posts))
        if max_batches is not None:
            stop = min(stop, offset + max_batches * batch_size)
        while offset < stop:
            page = self.posts[offset:offset + batch_size]
            end = offset + len(page)
            run = f"export-{self.key}:{offset}:{end}"
            cursor = dict(export=self.key, offset=end)
            if not offset:
                cursor["coverage"] = self.coverage
            report = archive.ingest({
                "schema": 1, "source": self.source, "mode": "archive",
                "run": run, "observed_at": self.observed_at,
                "adapter_revision": "telegram-export-1", "next_cursor": cursor,
                "start": self.coverage["start"], "end": self.coverage["end"],
                "items": [self._item(row) for row in page],
            }, before_cursor=guard)
            if report["status"] not in ("success", "empty"):
                raise ValueError("Проверьте пакет истории")
            offset = end
            if not page:
                break
            accepted += report["accepted"]
            unchanged += report["unchanged"]
            rejected += report["rejected"]
        finished = offset == len(self.posts)
        return dict(offset=offset, imported=accepted + unchanged, rejected=rejected, finished=finished,
                    status=_status(offset, len(self.posts)))

    def _item(self, row):
        text = row.get("text", "")
        entities = list(row.get("text_entities", []))
        if isinstance(text, list):
            entities.extend(part for part in text if isinstance(part, dict))
            text = "".join(part["text"] if isinstance(part, dict) else part for part in text)
        links = re.findall(r"https?://[^\s<>\"«»]+", text, re.I)
        links = [url.rstrip(".,;:!?") for url in links]
        for entity in entities:
            if entity.get("href"):
                links.append(entity["href"])
            elif entity.get("type") == "link":
                links.append(entity["text"])
        media = {k: row[k] for k in ("photo", "file", "media_type", "thumbnail") if row.get(k)}
        return dict(
            external_id=str(row["id"]), source_url=f"https://t.me/{self.handle}/{row['id']}",
            channel=self.handle, channel_title=self.name, text=text,
            links=list(dict.fromkeys(links)), published_at=_timestamp(row, "date"),
            edited_at=_timestamp(row, "edited"), metrics=_metrics(row), media=media,
            media_status="unprocessed" if media else None,
            album_id=str(row["grouped_id"]) if row.get("grouped_id") is not None else None,
            reactions=row.get("reactions"),
        )


def _status(offset, total):
    if not total:
        return "empty"
    return "finished" if offset == total else "partial"


def _dt(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def snapshots(archive, project, source, *, at=None):
    """One reading per post, observation time and measurement source."""
    result = {}
    for row in archive.observations(project, source=source, at=at):
        if row["adapter_revision"] != "telegram-export-1":
            continue
        key = row["publication_id"], row["observed_at"]
        age = None
        if row["published_at"]:
            age = (_dt(row["observed_at"]) - _dt(row["published_at"])).total_seconds() / 3600
        metrics = row["metrics"]
        rates = {}
        for field in ("reactions", "forwards"):
            value = metrics[field]
            rates[field + "_per_1000"] = (
                1000 * value / metrics["views"] if metrics["views"] and value is not None else None)
        result[key] = {k: row[k] for k in ("source", "external_id", "publication_id", "version_id",
                                           "published_at", "observed_at", "adapter_revision", "album_id")}
        result[key].update(age_hours=age, **metrics, **rates)
    return list(result.values())


def groups(archive, project, source, *, at=None):
    """Latest visible versions, grouped by album without losing individual IDs."""
    latest = {}
    for row in archive.observations(project, source=source, at=at):
        if row["adapter_revision"] != "telegram-export-1":
            continue
        key = row["publication_id"]
        if key not in latest or _dt(row["observed_at"]) >= _dt(latest[key]["observed_at"]):
            latest[key] = row
    result = {}
    for row in latest.values():
        key = (row["source"], row["album_id"] or row["publication_id"])
        result.setdefault(key, []).append(row)
    return list(result.values())


def report(archive, project, source):
    coverage = {}
    for batch in archive.reports(project):
        if batch["source"] != source or batch["adapter_revision"] != "telegram-export-1":
            continue
        cursor = batch["next_cursor"]
        if "coverage" in cursor:
            coverage[cursor["export"]] = cursor["coverage"]
        entry = coverage[cursor["export"]]
        for field in ("received", "accepted", "unchanged", "rejected"):
            entry[field] = entry.get(field, 0) + batch[field]
        entry["offset"] = cursor["offset"]
        entry["status"] = _status(entry["offset"], entry["posts"])
    return dict(subscription=channels.subscriptions(archive, project).get(source),
                aliases=channels.aliases(archive, project, source),
                coverage=list(coverage.values()), groups=groups(archive, project, source),
                snapshots=snapshots(archive, project, source))


def main():
    parser = argparse.ArgumentParser(description="Списки и история публичных каналов Telegram")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--project", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("review", "confirm", "plan", "import"):
        sub = commands.add_parser(name)
        sub.add_argument("file", type=Path)
        if name in ("plan", "import"):
            sub.add_argument("--observed-at", required=True)
            sub.add_argument("--handle", required=True)
        if name == "import":
            sub.add_argument("--batch-size", type=int, default=100)
            sub.add_argument("--max-batches", type=int)
    for name in ("report", "revoke"):
        commands.add_parser(name).add_argument("source")
    args = parser.parse_args()
    project = args.project
    try:
        if hasattr(args, "file"):
            data = json.loads(args.file.read_text(encoding="utf-8-sig"))
        if args.command == "review":
            result = channels.review(data)
        else:
            with Archive(args.db) as archive:
                if args.command == "confirm":
                    result = {"source": channels.confirm(archive, project, data)}
                elif args.command == "revoke":
                    if args.source not in channels.subscriptions(archive, project):
                        raise ValueError("Нет подтверждённого канала")
                    archive.revoke(project, args.source)
                    result = {"revoked": args.source}
                elif args.command == "report":
                    result = report(archive, project, args.source)
                else:
                    export = Export(data, args.handle, args.observed_at)
                    if args.command == "plan":
                        result = export.plan(archive, project)
                    else:
                        result = export.ingest(archive, project, batch_size=args.batch_size,
                                               max_batches=args.max_batches)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
