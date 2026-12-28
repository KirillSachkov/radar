"""Offline, project-scoped retrieval. Only index() may request new embeddings."""
from collections import Counter
from heapq import nlargest
import json
import math
from pathlib import Path
import re

from .archive import digest, utc
from .models import document, vector_body, vector_request


def cutoff(at):
    return utc(at).removesuffix("Z")


# Restrict candidate postings to the last observed revision as of the cutoff,
# even when the replacement was empty or has yet to reach the index.
VISIBLE = """
    JOIN versions v ON v.id=d.version JOIN publications p ON p.id=v.publication_id
    WHERE d.project=:project AND (d.published IS NULL OR d.published<=:at)
    AND d.source NOT IN (SELECT value FROM json_each(:excluded))
    AND d.version=(
        SELECT edit.id FROM versions edit JOIN observations o ON o.version_id=edit.id
        JOIN batches b ON b.id=o.batch_id
        WHERE edit.publication_id=p.id AND rtrim(b.observed_at,'Z')<=:at
        ORDER BY rtrim(b.observed_at,'Z') DESC, o.id DESC LIMIT 1)
"""
COLUMNS = """d.version AS version_id, p.id AS publication_id,
             p.source, p.external_id, v.content"""


def terms(query):
    return list(dict.fromkeys(re.findall(r"[^\W_]+", query.lower())))[:24]


def result(row):
    values = dict(row)
    return {**json.loads(values.pop("content")), **values}


def bands(vector):
    # Locality-sensitive hash. Small spaces share one bucket for exact reranking.
    n = len(vector)
    if n < 96:
        return [0]
    return [band * 4096 + sum((vector[(i*31) % n] > 0) << (i % 12)
                              for i in range(band*12, band*12+12)) for band in range(8)]


def cosine(left, right):
    norm_a, norm_b = math.hypot(*left), math.hypot(*right)
    score = sum((a/norm_a)*(b/norm_b) for a, b in zip(left, right))
    return max(-1.0, min(1.0, score))


class Search:
    def __init__(self, models):
        self.models = models
        self.db = models.db
        self.db.executescript(Path(__file__).with_suffix(".sql").read_text())

        # Legacy indexes have no trustworthy completion date for historical recommendations.
        for table in ("search_docs", "search_links"):
            if "ready_at" not in {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    if "ready_at" not in {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN ready_at TEXT")

    def _documents(self, project, at, after=0, limit=-1, excluded=(), mode=None, *, pending=False,
                   through=None):
        params = dict(project=project, after=after, excluded=json.dumps(list(excluded)),
                      mode=mode, at=cutoff(at), limit=limit, through=through)
        upper_bound = "AND v.id<=:through" if through is not None else ""
        unfinished = ""
        if pending:
            params["providers"] = json.dumps([r.url for r in self.models.vectors])
            params["spaces"] = json.dumps([digest([project, r.url, r.model, r.dimensions])
                                          for r in self.models.vectors])
            unfinished = """
                AND trim(coalesce(json_extract(v.content,'$.title'),'') ||
                         coalesce(json_extract(v.content,'$.text'),'')) != ''
                AND coalesce(julianday(json_extract(v.content,'$.published_at')),0) <= julianday(:at)
                AND NOT EXISTS (
                    SELECT 1 FROM search_docs d WHERE d.project=m.project AND d.version=v.id
                    AND d.ready_at IS NOT NULL AND (
                        NOT EXISTS (SELECT 1 FROM json_each(m.providers) p JOIN json_each(:providers) USING(value))
                        OR EXISTS (SELECT 1 FROM search_links l WHERE l.doc=d.id AND l.ready_at IS NOT NULL
                                   AND l.space IN (SELECT value FROM json_each(:spaces)))))
                """
        return self.db.execute(f"""
            SELECT v.id, p.source, v.content, m.providers
            FROM versions v CROSS JOIN publications p ON v.publication_id=p.id
            CROSS JOIN model_policy m ON p.source=m.source
            WHERE m.project=:project AND v.id>:after {upper_bound} AND m.can_index=1
            AND p.source NOT IN (SELECT value FROM json_each(:excluded)) AND (
                SELECT :mode IS NULL OR b.mode=:mode FROM observations o JOIN batches b ON b.id=o.batch_id
                WHERE o.version_id=v.id AND rtrim(b.observed_at,'Z')<=:at
                ORDER BY rtrim(b.observed_at,'Z'),o.id LIMIT 1)
            {unfinished}
            ORDER BY v.id LIMIT :limit """, params)

    def estimate(self, project, *, at):
        """One pass over unique texts. Include the maximum cost of the full fallback chain."""
        unique = set()
        total, requests, blocked, documents = 0, 0, 0, 0
        for row in self._documents(project, at):
            text = document(row["content"])
            if not text.strip():
                continue
            published = json.loads(row["content"])["published_at"]
            if published and cutoff(published) > cutoff(at):
                continue
            documents += 1
            request = vector_request(project, row["providers"], text)
            if request in unique:
                continue
            unique.add(request)
            providers = json.loads(row["providers"])
            chain = []
            for route in self.models.vectors:
                if route.url not in providers:
                    continue
                body = vector_body(route, text)
                key = digest([request, route.url, body])
                if self.db.execute("SELECT 1 FROM model_cache WHERE key=? AND value IS NOT NULL",
                                   (key,)).fetchone():
                    chain = []
                    break
                chain.append(route.ceiling(body))
            else:
                if not chain:
                    blocked += 1
            requests += len(chain)
            total = None if total is None or None in chain else total+sum(chain)
        return {"documents": documents, "requests": requests, "ceiling": total, "blocked": blocked}

    def _batch(self, project, at, excluded, lane, size):
        # Rotate past failed requests. Once we reach the end, revisit unfinished versions.
        row = self.db.execute("SELECT version FROM search_progress WHERE project=? AND mode=?",
                              (project, lane)).fetchone()
        after = row[0] if row else 0
        rows = list(self._documents(project, at, after, size, excluded, lane, pending=True))
        if after and len(rows) < size:
            rows.extend(self._documents(project, at, 0, size - len(rows), excluded, lane,
                                        pending=True, through=after))
        return rows

    def _postings(self, project, rows, stamp):
        count = 0
        for row in rows:
            text = document(row["content"])
            if not text.strip():
                continue
            published = json.loads(row["content"])["published_at"]
            doc = self.db.execute("""
                INSERT OR IGNORE INTO search_docs(project,source,version,published,ready_at)
                VALUES (?,?,?,?,?)""", (project, row["source"], row["id"],
                                      cutoff(published) if published else None, stamp))
            if doc.rowcount:
                self.db.execute("INSERT INTO search_words(rowid,body) VALUES (?,?)",
                                (doc.lastrowid, text))
                count += 1
            else:
                self.db.execute("""UPDATE search_docs SET ready_at=? WHERE project=? AND version=?
                                   AND ready_at IS NULL""", (stamp, project, row["id"]))
        return count

    def index(self, project, *, at, mode=None, exclude_sources=(), clock=None, batch_size=None):
        def ready():
            return cutoff(clock() if clock else at)

        vectors = Counter()

        def embed(rows, lane):
            for row in rows:
                response = self.models.embed(project, row["id"], at=at, mode="archive" if mode == "archive" else lane)
                vectors[response["status"]] += 1
                if response["status"] == "ok":
                    self._link(project, row["id"], response, ready())

        count = 0
        if batch_size is not None:
            if type(batch_size) is not int or batch_size < 1:
                raise ValueError("Нужен положительный размер пакета")
            for lane in ("live", "archive"):
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    rows = self._batch(project, at, exclude_sources, lane, batch_size)
                    count += self._postings(project, rows, ready())
                if self.models.vectors:
                    embed(rows, lane)
                if rows:
                    with self.db:
                        self.db.execute("INSERT OR REPLACE INTO search_progress VALUES (?,?,?)",
                                        (project, lane, rows[-1]["id"]))
                    batch_size -= len(rows)
                    if not batch_size:
                        break
        else:
            # Explicit bulk indexing commits all lexical postings before any external request.
            after = 0
            while True:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    rows = list(self._documents(project, at, after, 256, exclude_sources))
                    if not rows:
                        break
                    after = rows[-1]["id"]
                    count += self._postings(project, rows, ready())
            if self.models.vectors:
                for lane in ("live", "archive"):
                    after = 0
                    while rows := list(self._documents(project, at, after, 256, exclude_sources, lane)):
                        after = rows[-1]["id"]
                        embed(rows, lane)
        return {"indexed": count, "vectors": dict(vectors)}

    def _link(self, project, version, response, stamp):
        key = response["key"]
        vector = response["value"]
        space = digest([project, response["provider"], response["model"], len(vector)])
        with self.db:
            # The original or policy could have disappeared while waiting for the API.
            link = self.db.execute("""
                INSERT OR IGNORE INTO search_links(doc,space,key,ready_at)
                SELECT d.id,?,i.key,? FROM search_docs d JOIN model_inputs i
                ON d.project=i.project AND d.version=i.version
                WHERE i.project=? AND i.version=? AND i.key=?
                ON CONFLICT(doc,space) DO UPDATE SET ready_at=excluded.ready_at
                    WHERE search_links.ready_at IS NULL""", (space, stamp, project, version, key))
            if link.rowcount:
                self.db.executemany("INSERT OR IGNORE INTO search_bands VALUES (?,?,?)",
                                    [(space, band, key) for band in bands(vector)])

    def _lexical(self, project, query, at, limit, excluded, *, exclude=0, joiner=" AND "):
        tokens = terms(query)
        if not tokens:
            return []
        rows = self.db.execute(f"""
            SELECT {COLUMNS} FROM search_words CROSS JOIN search_docs d ON d.id=search_words.rowid
            {VISIBLE} AND search_words MATCH :query AND p.id!=:exclude
            AND (:exclude=0 OR d.ready_at<=:at) LIMIT :limit""",
            {"project": project, "at": cutoff(at), "limit": limit, "exclude": exclude, "excluded": excluded,
             "query": joiner.join(f'"{token}"' for token in tokens)})
        return [result(row) for row in rows]

    def search(self, project, query, *, at, limit=20, exclude_sources=()):
        return self._lexical(project, query, at, min(max(limit, 1), 100), json.dumps(list(exclude_sources)))

    def similar(self, project, version_id, *, at, limit=5, exclude_sources=()):
        excluded = json.dumps(list(exclude_sources))
        row = self.db.execute(f"""
            SELECT {COLUMNS} FROM search_docs d {VISIBLE} AND d.version=:version AND d.ready_at<=:at""",
            {"project": project, "at": cutoff(at), "version": version_id, "excluded": excluded}).fetchone()
        if not row:
            return []
        limit = min(max(limit, 1), 100)
        lexical = self._lexical(project, document(row["content"]), at, limit, excluded,
                                exclude=row["publication_id"], joiner=" OR ")
        hits = {r["version_id"]: {**r, "lexical": True} for r in lexical}
        # Offline readers need no API key. Use the latest available space of the anchor.
        anchors = dict(self.db.execute("""
            SELECT l.space,c.value FROM search_docs d JOIN search_links l ON l.doc=d.id
            JOIN model_cache c ON c.key=l.key WHERE d.project=? AND d.version=? AND l.ready_at<=?
            ORDER BY l.ready_at DESC,l.rowid DESC""", (project, version_id, cutoff(at))))
        spaces = [digest([project, r.url, r.model, r.dimensions]) for r in self.models.vectors]
        for space in spaces or anchors:
            if space in anchors:
                candidates = self._neighbors(project, space, json.loads(anchors[space]), row["publication_id"], at, excluded)
                for candidate in nlargest(limit, candidates, key=lambda r: r["cosine"]):
                    key = candidate["version_id"]
                    hits[key] = {**candidate, "lexical": key in hits}
                break
        return sorted(hits.values(), key=lambda r: r.get("cosine", 0), reverse=True)[:limit]

    def _neighbors(self, project, space, vector, exclude, at, excluded):
        buckets = bands(vector)
        rows = self.db.execute(f"""
            SELECT {COLUMNS}, c.value
            FROM (SELECT DISTINCT key FROM search_bands WHERE space=:space
                  AND band IN ({','.join(str(b) for b in buckets)})) candidates
            CROSS JOIN search_links l ON l.key=candidates.key
            JOIN model_cache c ON c.key=l.key JOIN search_docs d ON d.id=l.doc
            {VISIBLE} AND p.id!=:exclude AND l.space=:space AND l.ready_at<=:at AND d.ready_at<=:at""",
            {"project": project, "at": cutoff(at), "space": space, "exclude": exclude, "excluded": excluded})
        for row in rows:
            candidate = result(row)
            score = cosine(vector, json.loads(candidate.pop("value")))
            if score > 0:
                yield {**candidate, "cosine": score}
