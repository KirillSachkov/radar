"""Transactional archive. Writers are trusted, reads require a project grant."""
import hashlib
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path


LIMITATIONS = {
    "allow_collect", "allow_store", "allow_network", "allow_hosts", "unsafe_url",
    "host_denied", "encoding", "request_limit", "timeout", "fixture_mismatch",
    "allow_processor", "budget", "denied", "unpriced", "unknown", "invalid_source",
    "missing_openbb", "missing_session", "missing_key", "requires_apify", "retired_ossinsight",
    "network", "size_limit", "one_target_required", "unknown_schema", "truncated",
} | {f"http_{code}" for code in range(400, 600)}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def utc(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Нужен часовой пояс")
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def incompatible(packet):
    return packet.get("schema") != 1 or type(packet["schema"]) is not int or packet.get("truncated")


def valid_item(item):
    if not isinstance(item, dict):
        return False
    key = item.get("external_id")
    if not isinstance(key, str) or not key.strip():
        return False
    try:
        if item.get("published_at") is not None:
            utc(item["published_at"])
    except (AttributeError, ValueError, TypeError):
        return False
    return True


class Archive:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        from .output_files import register_cleanup
        register_cleanup(self.db)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        migrations = sorted(Path(__file__).with_name("migrations").glob("*.sql"))
        current = self.db.execute("PRAGMA user_version").fetchone()[0]
        if current > len(migrations):
            raise RuntimeError("Эта версия Radar не поддерживает схему архива")
        for version, path in enumerate(migrations, 1):
            if version > current:
                self.db.executescript(f"BEGIN IMMEDIATE;\n{path.read_text()}\n"
                                      f"PRAGMA user_version={version}; COMMIT;")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.db.close()

    def grant(self, project, source):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO grants VALUES (?,?)", (project, source))

    def revoke(self, project, source):
        with self.db:
            self.db.execute("DELETE FROM grants WHERE project=? AND source=?", (project, source))

    def deletions(self):
        """Administrative journal for replay after restoring a backup."""
        return [tuple(row) for row in self.db.execute("SELECT source,external_id FROM erased ORDER BY rowid")]

    def erase(self, source, external_id):
        """Remove a publication across all projects, including any dependent model results."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("INSERT OR IGNORE INTO erased VALUES (?,?)", (source, external_id))
            packets = self.db.execute("SELECT digest,payload FROM quarantine WHERE source=?", (source,))
            for checksum, data in packets.fetchall():
                packet = self._redact(json.loads(data))
                self.db.execute("UPDATE quarantine SET payload=? WHERE digest=?", (encode(packet), checksum))
            rows = self.db.execute("""
                SELECT v.id, p.id FROM versions v JOIN publications p ON p.id=v.publication_id
                WHERE p.source=? AND p.external_id=?""", (source, external_id)).fetchall()
            for version, publication in rows:
                self.db.execute("DELETE FROM observations WHERE version_id=?", (version,))
                self.db.execute("DELETE FROM versions WHERE id=?", (version,))
                # Keep empty identifiers so a stale reference cannot point to a later post.
                self.db.execute("INSERT INTO versions VALUES (?,?,?,?)",
                                (version, publication, f"erased-{version}", "{}"))

    def cursor(self, source, mode="live"):
        row = self.db.execute("SELECT position FROM cursors WHERE source=? AND mode=?",
                              (source, mode)).fetchone()
        return json.loads(row[0]) if row else None

    def reports(self, project):
        rows = self.db.execute("""
            SELECT report FROM batches JOIN grants USING(source)
            WHERE project=? ORDER BY batches.id""", (project,))
        return [json.loads(row[0]) for row in rows]

    def observations(self, project, *, at=None, source=None):
        # Compare UTC without a trailing Z so fractions sort after whole seconds.
        if at is not None:
            at = utc(at).removesuffix("Z")
        rows = self.db.execute("""
            SELECT o.id AS observation_id, v.id AS version_id, p.id AS publication_id,
                   p.external_id, p.source, p.first_seen_at, b.mode, b.run,
                   b.observed_at, b.adapter_revision, v.content, o.details
            FROM grants g JOIN publications p USING(source)
            JOIN versions v ON v.publication_id=p.id
            JOIN observations o ON o.version_id=v.id
            JOIN batches b ON b.id=o.batch_id
            WHERE g.project=? AND (? IS NULL OR rtrim(b.observed_at,'Z')<=?)
                AND (? IS NULL OR p.source=?) ORDER BY o.id""", (project, at, at, source, source))
        result = []
        for row in rows:
            values = dict(row)
            content = json.loads(values.pop("content"))
            details = json.loads(values.pop("details"))
            result.append({**content, **details, **values})
        return result

    def _redact(self, packet):
        if not isinstance(packet.get("items"), list):
            return packet
        erased = {row[0] for row in self.db.execute(
            "SELECT external_id FROM erased WHERE source=?", (packet["source"],))}
        return {**packet, "items": [
            item for item in packet["items"]
            if not (isinstance(item, dict) and isinstance(item.get("external_id"), str)
                    and item["external_id"] in erased)]}

    def quarantine(self, project):
        rows = self.db.execute("""
            SELECT payload FROM quarantine JOIN grants USING(source)
            WHERE project=? ORDER BY quarantine.rowid""", (project,))
        return [json.loads(row[0]) for row in rows]

    def ingest(self, packet, *, before_cursor=None):
        if incompatible(packet):
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("INSERT OR IGNORE INTO quarantine VALUES (?,?,?)",
                                (digest(packet), packet["source"], encode(self._redact(packet))))
            reason = "truncated" if packet.get("truncated") else "unknown_schema"
            return {"status": "quarantine", "reason": reason}
        packet = {**packet, "observed_at": utc(packet["observed_at"])}
        if not isinstance(packet["items"], list) or not all(
                isinstance(packet.get(k), str) and packet[k].strip()
                for k in ("source", "mode", "run", "adapter_revision")):
            raise ValueError("Неполный пакет наблюдений")
        key = packet["source"], packet["mode"], packet["run"]
        checksum = digest(packet)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute("""
                SELECT digest, report, adapter_revision FROM batches WHERE source=? AND mode=? AND run=?""", key).fetchone()
            if existing:
                # A rollback may replay identical observations through a different adapter.
                original = dict(packet, adapter_revision=existing["adapter_revision"])
                if existing["digest"] != digest(original):
                    raise ValueError("Повторный запуск с другими данными")
                return json.loads(existing["report"])
            batch = self.db.execute("""
                INSERT INTO batches(source,mode,run,observed_at,adapter_revision,digest)
                VALUES (?,?,?,?,?,?)""", (*key, packet["observed_at"], packet["adapter_revision"], checksum))
            report = {k: packet.get(k) for k in ("source", "mode", "run", "start", "end",
                                                  "observed_at", "adapter_revision", "next_cursor", "http_status")}
            if packet.get("limitation") in LIMITATIONS:
                report["limitation"] = packet["limitation"]
            if packet.get("access") in ("fixture", "network"):
                report["access"] = packet["access"]
            reasons = dict(packet.get("reasons", {}))
            rejected = sum(reasons.values())
            report.update(received=len(packet["items"]) + rejected, accepted=0, unchanged=0,
                          rejected=rejected, reasons=reasons, attempt=packet.get("attempt", 1))
            erased = 0
            for item in packet["items"]:
                if not valid_item(item):
                    reasons["invalid_item"] = reasons.get("invalid_item", 0) + 1
                    report["rejected"] += 1
                    continue
                if self.db.execute("SELECT 1 FROM erased WHERE source=? AND external_id=?",
                                   (packet["source"], item["external_id"])).fetchone():
                    erased += 1
                    reasons["erased"] = reasons.get("erased", 0) + 1
                    report["rejected"] += 1
                    continue
                result = self._observe(batch.lastrowid, packet, item)
                report[result] += 1
            status = packet.get("status", "success" if packet["items"] else "empty")
            if report["rejected"] > erased and status in {"success", "empty"}:
                status = "partial_failure" if report["accepted"] + report["unchanged"] else "failure"
            report["status"] = status
            if status not in {"success", "empty"}:
                report["next_cursor"] = self.cursor(*key[:2])
            self.db.execute("UPDATE batches SET report=? WHERE id=?", (encode(report), batch.lastrowid))
            if packet.get("compact") and not report["accepted"]:
                # A list read every minute mostly brings nothing. Of such passes in a row only the last one stays.
                self.db.execute("""
                    DELETE FROM batches WHERE id=(SELECT max(id) FROM batches WHERE source=? AND mode=? AND id<?)
                    AND json_extract(report,'$.accepted')=0 AND json_extract(report,'$.status')=?
                    AND NOT EXISTS (SELECT 1 FROM observations o WHERE o.batch_id=batches.id)""",
                    (*key[:2], batch.lastrowid, status))
            if status not in {"success", "empty"} or "next_cursor" not in packet:
                return report
            if before_cursor is not None:
                before_cursor()
            self.db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?)",
                            (*key[:2], encode(report["next_cursor"])))
            return report

    def _observe(self, batch_id, packet, item):
        key = packet["source"], item["external_id"]
        self.db.execute("""
            INSERT INTO publications(source,external_id,first_seen_at) VALUES (?,?,?)
            ON CONFLICT(source,external_id) DO UPDATE SET first_seen_at=excluded.first_seen_at
            WHERE rtrim(excluded.first_seen_at,'Z') < rtrim(first_seen_at,'Z')
            """, (*key, packet["observed_at"]))
        publication = self.db.execute("""
            SELECT id FROM publications WHERE source=? AND external_id=?""", key).fetchone()[0]
        content = {name: item.get(name) for name in ("source_url", "title", "text", "published_at")}
        content["links"] = item.get("links", [])
        details = {k: v for k, v in item.items() if k not in content}
        version = publication, digest(content)
        inserted = self.db.execute("""
            INSERT OR IGNORE INTO versions(publication_id,digest,content) VALUES (?,?,?)
            """, (*version, encode(content)))
        version_id = self.db.execute("""
            SELECT id FROM versions WHERE publication_id=? AND digest=?""", version).fetchone()[0]
        if packet.get("compact") and not inserted.rowcount:
            # A list read again every half hour repeats itself. The batch report still counts the item.
            return "unchanged"
        self.db.execute("""
            INSERT OR IGNORE INTO observations(batch_id,version_id,details) VALUES (?,?,?)
            """, (batch_id, version_id, encode(details)))
        return "accepted" if inserted.rowcount else "unchanged"
