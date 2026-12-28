"""Owner-reviewed public Telegram sources. No discovery, account or network calls."""
import hashlib
import json
from pathlib import Path
import re

from .archive import encode, utc


_PUBLIC = re.compile(
    r"(?:(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?|@)"
    r"([a-z][a-z0-9_]{3,31})(?:/([1-9][0-9]*))?/?(?:[?#].*)?", re.I | re.ASCII)


def _address(line):
    match = _PUBLIC.fullmatch(line.strip())
    if not match or match[1].lower() in {"joinchat", "share", "proxy", "login", "addlist"}:
        return None, None
    handle = match[1].lower()
    return handle, f"https://t.me/{handle}/{match[2]}" if match[2] else None


def review(groups):
    """A screenshot group contains the operator's line-by-line transcription."""
    rows = []
    for group in groups:
        if not group["origin"].strip() or not isinstance(group["lines"], list):
            raise ValueError("Нужны происхождение и список строк")
        checksum = None
        if "screenshot" in group:
            checksum = hashlib.sha256(Path(group["screenshot"]).read_bytes()).hexdigest()
        for number, line in enumerate(group["lines"], 1):
            handle, post = _address(line)
            rows.append(dict(row=len(rows) + 1, line=number, original=line, origin=group["origin"],
                             screenshot_sha256=checksum, handle=handle, post=post,
                             warning="Нужно подтверждение ID" if handle else "Нет публичного адреса",
                             matches=[], possible_titles=[]))
    for row in rows:
        for other in rows:
            if row is other:
                continue
            if row["handle"] and row["handle"] == other["handle"]:
                row["matches"].append(other["row"])
            elif row["original"].strip().casefold() == other["original"].strip().casefold():
                row["possible_titles"].append(other["row"])
    return rows


def _setup(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS channel_subscriptions(
            project TEXT, source TEXT, handle TEXT, config TEXT,
            PRIMARY KEY(project,source), UNIQUE(project,handle),
            FOREIGN KEY(project,source) REFERENCES grants(project,source) ON DELETE CASCADE
        )""")


def subscriptions(archive, project):
    if not archive.db.execute("SELECT 1 FROM sqlite_master WHERE name='channel_subscriptions'").fetchone():
        return {}
    rows = archive.db.execute(
        "SELECT source, config FROM channel_subscriptions WHERE project=?", (project,))
    return {row["source"]: json.loads(row["config"]) for row in rows}


def source_id(channel_id):
    if type(channel_id) is not int or channel_id < 1:
        raise ValueError("Нужен постоянный числовой ID канала")
    return f"telegram:{channel_id}"


def confirm(archive, project, config):
    """Trusted operator attests a public post, permanent ID and local permissions."""
    source = source_id(config.get("id"))
    handle, post = _address(config.get("evidence", ""))
    roles = config.get("roles")
    if (not post or not project.strip() or not config.get("reason", "").strip()
            or not isinstance(roles, list) or not roles or not set(roles) <= {"news", "reference"}
            or type(config.get("control")) is not bool
            or not all(config.get(key) is True for key in ("public", "collect", "store", "read"))):
        raise ValueError("Проверьте ссылку на пост, роли и права на сбор, хранение и чтение")
    db = archive.db
    with db:
        db.execute("BEGIN IMMEDIATE")
        _setup(db)
        current = subscriptions(archive, project)
        if any(s != source and c["handle"] == handle for s, c in current.items()):
            raise ValueError("Адрес уже связан с другим ID")
        handles = sorted(set(current.get(source, {}).get("handles", [])) | {handle})
        db.execute("INSERT OR IGNORE INTO grants VALUES (?,?)", (project, source))
        db.execute("""
            INSERT INTO channel_subscriptions VALUES (?,?,?,?)
            ON CONFLICT(project,source) DO UPDATE SET handle=excluded.handle, config=excluded.config
        """, (project, source, handle, encode({**config, "handle": handle, "handles": handles, "evidence": post})))
    return source


def excluded(archive, project, *, role=None):
    held = {s: c for s, c in subscriptions(archive, project).items()
            if c["control"] or role and role not in c["roles"]}
    handles = {handle for config in held.values() for handle in config["handles"]}
    return set(held) | _previews(archive, project, handles)


def selected(archive, project, role):
    return {s for s, c in subscriptions(archive, project).items() if not c["control"] and role in c["roles"]}


def _previews(archive, project, handles):
    rows = archive.db.execute("""
        SELECT source FROM grants WHERE project=? AND source GLOB 'telegram:preview:*:*'
    """, (project,))
    return {row[0] for row in rows if row[0].split(":")[2].lower() in handles}


def aliases(archive, project, source, *, at=None):
    """Compare visible observations only. Never copy or reassign a preview."""
    config = subscriptions(archive, project).get(source)
    if not config:
        return {}
    previews = _previews(archive, project, config["handles"])
    if not previews:
        return {}

    def evidence(row):
        return utc(row["published_at"]), row["text"].strip()

    known = {}
    for row in archive.observations(project, source=source, at=at):
        if row.get("published_at") and (row.get("text") or "").strip():
            known.setdefault(row["external_id"], set()).add(evidence(row))
    result = {}
    for preview in previews:
        state = "unverified"
        for row in archive.observations(project, source=preview, at=at):
            versions = known.get(row["external_id"])
            if not versions or not row.get("published_at") or not (row.get("text") or "").strip():
                continue
            if evidence(row) not in versions:
                state = "conflict"
                break
            state = "matched"
        result[preview] = state
    return result
