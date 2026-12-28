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

    def _documents(self, project, at, after=0, limit=-1):
        return self.db.execute("""
            SELECT v.id, p.source, v.content, m.providers
            FROM versions v CROSS JOIN publications p ON v.publication_id=p.id
            CROSS JOIN model_policy m ON p.source=m.source
            WHERE m.project=? AND v.id>? AND m.can_index=1 AND EXISTS (
                SELECT 1 FROM observations o JOIN batches b ON b.id=o.batch_id
                WHERE o.version_id=v.id AND rtrim(b.observed_at,'Z')<=?)
            ORDER BY v.id LIMIT ? """, (project, after, cutoff(at), limit))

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

    def index(self, project, *, at, mode="live"):
        # Commit lexical postings before any potentially blocking call. Limit write lock duration.
        count, after = 0, 0
        while True:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                rows = list(self._documents(project, at, after, 256))
                if not rows:
                    break
                after = rows[-1]["id"]
                for row in rows:
                    text = document(row["content"])
                    if not text.strip():
                        continue
                    published = json.loads(row["content"])["published_at"]
                    doc = self.db.execute("""
                        INSERT OR IGNORE INTO search_docs(project,source,version,published)
                        VALUES (?,?,?,?)""", (project, row["source"], row["id"],
                                              cutoff(published) if published else None))
                    if doc.rowcount:
                        self.db.execute("INSERT INTO search_words(rowid,body) VALUES (?,?)",
                                        (doc.lastrowid, text))
                        count += 1
        vectors = Counter()
        if self.models.vectors:
            after = 0
            while rows := list(self._documents(project, at, after, 256)):
                after = rows[-1]["id"]
                for row in rows:
                    response = self.models.embed(project, row["id"], at=at, mode=mode)
                    vectors[response["status"]] += 1
                    if response["status"] == "ok":
                        self._link(project, row["id"], response)
        return {"indexed": count, "vectors": dict(vectors)}

    def _link(self, project, version, response):
        key = response["key"]
        vector = response["value"]
        space = digest([project, response["provider"], response["model"], len(vector)])
        with self.db:
            # The original or policy could have disappeared while waiting for the API.
            link = self.db.execute("""
                INSERT OR IGNORE INTO search_links(doc,space,key)
                SELECT d.id,?,i.key FROM search_docs d JOIN model_inputs i
                ON d.project=i.project AND d.version=i.version
                WHERE i.project=? AND i.version=? AND i.key=?""", (space, project, version, key))
            if link.rowcount:
                self.db.executemany("INSERT OR IGNORE INTO search_bands VALUES (?,?,?)",
                                    [(space, band, key) for band in bands(vector)])

    def _lexical(self, project, query, at, limit, excluded, *, exclude=0, joiner=" AND "):
        tokens = terms(query)
        if not tokens:
            return []
        rows = self.db.execute(f"""
            SELECT {COLUMNS} FROM search_words CROSS JOIN search_docs d ON d.id=search_words.rowid
            {VISIBLE} AND search_words MATCH :query AND p.id!=:exclude LIMIT :limit""",
            {"project": project, "at": cutoff(at), "limit": limit, "exclude": exclude, "excluded": excluded,
             "query": joiner.join(f'"{token}"' for token in tokens)})
        return [result(row) for row in rows]

    def search(self, project, query, *, at, limit=20, exclude_sources=()):
        return self._lexical(project, query, at, min(max(limit, 1), 100), json.dumps(list(exclude_sources)))

    def similar(self, project, version_id, *, at, limit=5, exclude_sources=()):
        excluded = json.dumps(list(exclude_sources))
        row = self.db.execute(f"""
            SELECT {COLUMNS} FROM search_docs d {VISIBLE} AND d.version=:version""",
            {"project": project, "at": cutoff(at), "version": version_id, "excluded": excluded}).fetchone()
        if not row:
            return []
        limit = min(max(limit, 1), 100)
        lexical = self._lexical(project, document(row["content"]), at, limit, excluded,
                                exclude=row["publication_id"], joiner=" OR ")
        hits = {r["version_id"]: {**r, "lexical": True} for r in lexical}
        for route in self.models.vectors:
            space = digest([project, route.url, route.model, route.dimensions])
            anchor = self.db.execute("""
                SELECT c.value FROM search_docs d JOIN search_links l ON l.doc=d.id
                JOIN model_cache c ON c.key=l.key WHERE d.project=? AND d.version=? AND l.space=?
                """, (project, version_id, space)).fetchone()
            if anchor:
                candidates = self._neighbors(project, space, json.loads(anchor[0]), row["publication_id"], at, excluded)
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
            {VISIBLE} AND p.id!=:exclude AND l.space=:space""",
            {"project": project, "at": cutoff(at), "space": space, "exclude": exclude, "excluded": excluded})
        for row in rows:
            candidate = result(row)
            score = cosine(vector, json.loads(candidate.pop("value")))
            if score > 0:
                yield {**candidate, "cosine": score}
