"""External model calls for trusted processing stages. No client-supplied prompts."""
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPSConnection, HTTPException
import json
import math
from pathlib import Path
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .archive import digest, encode, utc

# The owner's day: the daily limit starts again at midnight here.
ZONE = ZoneInfo("Europe/Moscow")


@dataclass(frozen=True)
class Route:
    url: str
    model: str
    key: str = field(repr=False)
    input_price: int | None = None
    output_price: int | None = None
    max_tokens: int = 256
    timeout: float = 30
    temperature: float | None = None
    parallelism: int = 2
    delay: float = 0
    dimensions: int = 0
    options: dict = field(default_factory=dict)
    keep: int = 0       # money of the day this route leaves for urgent calls

    def __post_init__(self):
        parts = urlsplit(self.url)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment or not self.model.strip() or not self.key.strip()
                or any(c.isspace() for c in self.url + self.key)
                or not self.key.isascii() or not self.url.isascii()):
            raise ValueError("Нужны адрес HTTPS, модель и ключ")
        if (type(self.dimensions) is not int or not 0 <= self.dimensions <= 65536
                or self.dimensions and self.temperature is not None
                or not 0 < self.timeout <= 600 or not 0 <= self.delay <= 86400
                or self.temperature is not None and not 0 <= self.temperature <= 2
                or any(type(n) is not int or n <= 0 for n in (self.max_tokens, self.parallelism))
                or type(self.keep) is not int or self.keep < 0
                or any(p is not None and (type(p) is not int or p < 0)
                       for p in (self.input_price, self.output_price))):
            raise ValueError("Неверные параметры маршрута")

    def ceiling(self, body):
        if self.dimensions and self.input_price is not None:
            return len(encode(body).encode()) * self.input_price
        if self.input_price is None or self.output_price is None:
            return None
        return len(encode(body).encode()) * self.input_price + self.max_tokens * self.output_price


class Rejected(Exception):
    """Confirmed rejection before processing. Other failures keep the reservation."""
    def __init__(self, delay=0):
        self.delay = delay


def post(route, body):
    parts = urlsplit(route.url)
    connection = HTTPSConnection(parts.netloc, timeout=route.timeout)
    try:
        try:
            connection.connect()
        except OSError:
            raise Rejected() from None
        path = "/embeddings" if route.dimensions else "/chat/completions"
        connection.request("POST", parts.path.rstrip("/") + path,
                           body=encode(body).encode(), headers={
                               "Content-Type": "application/json", "Authorization": "Bearer " + route.key})
        response = connection.getresponse()
        if response.status == 429:
            retry = response.getheader("Retry-After", "60")
            try:
                delay = int(retry) if retry.isdecimal() else parsedate_to_datetime(retry).timestamp()-time.time()
            except (TypeError, ValueError, OverflowError):
                delay = 60
            raise Rejected(max(1, delay))
        if response.status in {503, 529}:
            raise Rejected(60)
        if response.status in {400, 401, 402, 403, 404, 413, 422}:
            raise Rejected()
        if response.status != 200:
            raise HTTPException
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise HTTPException
        return json.loads(raw)
    finally:
        connection.close()


def metering(data, route):
    usage = data["usage"]
    prompt, output = usage["prompt_tokens"], 0 if route.dimensions else usage["completion_tokens"]
    total = usage["total_tokens"]
    if (not all(type(n) is int and 0 <= n < 2**31 for n in (prompt, output, total))
            or total != prompt+output):
        raise ValueError
    # A reseller names the sum it charged. With prices per token in millionths of a ruble it is exact.
    charged = usage.get("cost_rub")
    if type(charged) in (int, float) and math.isfinite(charged) and charged >= 0:
        return math.ceil(charged * 1e6), total
    return prompt*route.input_price + output*(route.output_price or 0), total


def counted(data):
    """Tokens of the request, how many of them came from the cache of the provider, and tokens of the answer."""
    usage = data["usage"]
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    return usage["prompt_tokens"], cached if type(cached) is int and 0 <= cached <= usage["prompt_tokens"] else 0, usage.get("completion_tokens") or 0


def answer(data, route):
    if data.get("model", route.model) != route.model:
        raise ValueError
    if route.dimensions:
        entry, = data["data"]
        vector = entry["embedding"]
        if (not isinstance(vector, list) or len(vector) != route.dimensions or not any(vector)
                or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e30 for v in vector)):
            raise ValueError
        return vector
    choice, = data["choices"]
    value = choice["message"]["content"]
    if (choice["finish_reason"] != "stop" or not isinstance(value, str) or not value.strip()
            or choice["message"].get("tool_calls") or data["usage"]["completion_tokens"] > route.max_tokens):
        raise ValueError
    value.encode()
    return value


def document(content):
    data = json.loads(content)
    return "\n".join(s for s in (data.get("title"), data.get("text")) if isinstance(s, str))


def vector_request(project, providers, text):
    return digest(["embedding", project, providers, text])


def vector_body(route, text):
    return {"model": route.model, "input": text, "dimensions": route.dimensions}


class Models:
    def __init__(self, archive, *, text=(), vectors=(), transport=None, clock=time.time):
        self.clock = clock
        self.db = archive.db
        self.db.executescript(Path(__file__).with_suffix(".sql").read_text())
        self.text = tuple(text)
        self.vectors = tuple(vectors)
        if any(r.dimensions for r in self.text) or any(not r.dimensions for r in self.vectors):
            raise ValueError("Размерность требуется только для векторного API")
        self.transport = transport or post

    def allow(self, project, source, *, index=False, providers=()):
        """Only for sources already granted in the archive. A change drops derived data."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute("SELECT * FROM model_policy WHERE project=? AND source=?",
                                  (project, source)).fetchone()
            values = (project, source, int(index), encode(sorted(set(providers))))
            if old and tuple(old) == values:
                return
            self.db.execute("DELETE FROM model_policy WHERE project=? AND source=?", (project, source))
            self.db.execute("INSERT INTO model_policy VALUES (?,?,?,?)", values)

    def budgets(self, shared, projects, *, daily=None):
        with self.db:
            self.db.execute("DELETE FROM model_limits WHERE scope='daily'")
            self.db.execute("UPDATE model_limits SET ceiling=0")
            for scope, limit in [("shared", shared), ("daily", daily), *(("project:"+p, v) for p, v in projects.items())]:
                if limit is None:
                    continue
                if type(limit) is not int or not 0 <= limit < 2**63:
                    raise ValueError("Неверный лимит")
                self.db.execute("""
                    INSERT INTO model_limits(scope, ceiling) VALUES (?,?)
                    ON CONFLICT(scope) DO UPDATE SET ceiling=excluded.ceiling""", (scope, limit))

    def _inputs(self, project, versions, at):
        cutoff = utc(at).removesuffix("Z")
        rows = []
        for version in versions:
            row = self.db.execute("""
                SELECT p.source, v.id, v.content, m.providers, m.can_index
                FROM versions v JOIN publications p ON v.publication_id=p.id
                JOIN model_policy m ON m.source=p.source
                WHERE m.project=? AND v.id=? AND EXISTS (
                    SELECT 1 FROM observations o JOIN batches b ON b.id=o.batch_id
                    WHERE o.version_id=v.id AND rtrim(b.observed_at,'Z')<=?)
                """, (project, version, cutoff)).fetchone()
            if not row:
                return []
            published = json.loads(row["content"]).get("published_at")
            if published and utc(published).removesuffix("Z") > cutoff:
                return []
            rows.append(row)
        return rows

    def complete(self, project, version_ids, *, instruction, stage, at, profile="", mode="live",
                 context="", user_prompt=None, temperature=None, budget=None, urgent=False):
        versions = list(dict.fromkeys(version_ids))
        rows = self._inputs(project, versions, at)
        if not rows:
            return {"status": "denied"}
        if user_prompt is None:
            user_prompt = encode([document(r["content"]) for r in rows])
        messages = [{"role": "system", "content": instruction},
                    {"role": "user", "content": user_prompt}]
        request = digest([project, messages, stage, versions, at, profile, context])
        def payload(route):
            body = {**route.options, "model": route.model, "messages": messages, "max_tokens": route.max_tokens}
            setting = temperature if temperature is not None else route.temperature
            if setting is not None:
                body["temperature"] = setting
            return body
        return self._run(project, rows, at, stage, mode, request, self.text, payload, profile, budget, urgent)

    def embed(self, project, version_id, *, at, mode="live"):
        rows = self._inputs(project, [version_id], at)
        if not rows or not rows[0]["can_index"]:
            return {"status": "denied"}
        text = document(rows[0]["content"])
        if not text.strip():
            return {"status": "empty"}
        request = vector_request(project, rows[0]["providers"], text)
        return self._run(project, rows, at, "embedding", mode, request, self.vectors,
                         lambda route: vector_body(route, text))

    def _run(self, project, rows, at, stage, mode, request, routes, payload, profile="", budget=None, urgent=False):
        last = {"status": "denied" if routes else "disabled"}
        allowed = []
        for route in routes:
            if any(route.url not in json.loads(r["providers"]) for r in rows):
                continue
            body = payload(route)
            key = digest([request, route.url, body])
            allowed.append((route, body, key))
        # Prefer an already paid, currently permitted fallback over another primary call.
        for i, (_, _, key) in enumerate(allowed):
            if self.db.execute("SELECT 1 FROM model_cache WHERE key=? AND value IS NOT NULL",
                               (key,)).fetchone():
                allowed.insert(0, allowed.pop(i))
                break
        for route, body, key in allowed:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                if self._inputs(project, [r["id"] for r in rows], at) != rows:
                    return {"status": "denied"}
                hit = self.db.execute("SELECT value FROM model_cache WHERE key=?", (key,)).fetchone()
                if hit and hit[0]:
                    self.db.executemany("INSERT OR IGNORE INTO model_inputs VALUES (?,?,?,?)",
                                        [(key, project, r["source"], r["id"]) for r in rows])
                    return self._result(route, key, json.loads(hit[0]), True)
                ticket = self._reserve(project, route.url, stage, mode, route.ceiling(body), request,
                                       route, profile, budget, urgent)
                if ticket["status"] == "unknown":
                    return ticket
                if ticket["status"] != "reserved":
                    last = ticket
                    continue
                self.db.execute("INSERT OR REPLACE INTO model_cache VALUES (?,NULL)", (key,))
                self.db.executemany("INSERT INTO model_inputs VALUES (?,?,?,?)",
                                    [(key, project, r["source"], r["id"]) for r in rows])
            last = self._attempt(route, body, ticket["id"], key)
            if last["status"] in {"ok", "unknown", "denied"}:
                return last
        return last

    @staticmethod
    def _result(route, key, value, cached):
        return {"status": "ok", "provider": route.url, "model": route.model,
                "value": value, "cached": cached, "key": key}

    def _attempt(self, route, body, call_id, key):
        value = used = None
        delay = 0
        try:
            data = self.transport(route, body)
            cost, tokens = metering(data, route)
            used = counted(data)
            status = "invalid"
            try:
                value = answer(data, route)
            except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
                pass
        except Rejected as exc:
            status, cost, tokens, delay = "retry", 0, 0, exc.delay
        except (OSError, HTTPException, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            cost = None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("DELETE FROM model_slots WHERE id=?", (call_id,))
            if delay:
                self._delay(route, delay)
            if cost is not None:
                self._settle(call_id, cost, tokens)
            if used:
                self.db.execute("INSERT INTO model_usage VALUES (?,?,?,?,?)", (call_id, route.model, *used))
            if value is not None:
                if not self.db.execute("UPDATE model_cache SET value=? WHERE key=?",
                                       (encode(value), key)).rowcount:
                    return {"status": "denied"}
                return dict(self._result(route, key, value, False), cost=cost, tokens=tokens)
            self.db.execute("DELETE FROM model_cache WHERE key=?", (key,))
            if cost is None:
                return {"status": "unknown", "id": call_id}
            return {"status": status}

    def _delay(self, route, seconds):
        self.db.execute("""
            INSERT INTO model_delay VALUES (?,?)
            ON CONFLICT(provider) DO UPDATE SET earliest=max(earliest,excluded.earliest)
            """, (route.url, time.time()+seconds))

    def forget(self, key):
        """Drop a paid answer that turned out to be useless."""
        with self.db:
            self.db.execute("DELETE FROM model_cache WHERE key=?", (key,))

    def outstanding(self, project):
        return [dict(row) for row in self.db.execute("""
            SELECT id,provider,stage,mode,amount FROM model_calls
            WHERE project=? AND cost IS NULL ORDER BY id""", (project,))]

    def usage(self, project):
        def remaining(scope):
            row = self.db.execute("SELECT ceiling-used FROM model_limits WHERE scope=?", (scope,)).fetchone()
            return row[0] if row else None

        stages = self.db.execute("""
            SELECT stage, mode, sum(coalesce(tokens,0)) AS tokens, sum(coalesce(cost,0)) AS cost,
            sum(CASE WHEN cost IS NULL THEN amount ELSE 0 END) AS held
            FROM model_calls WHERE project=? GROUP BY stage,mode ORDER BY stage,mode""", (project,))
        stages = [dict(row) for row in stages]
        return {"remaining": remaining("project:"+project), "shared_remaining": remaining("shared"),
                "stages": stages, "held": sum(row["held"] for row in stages)}

    def _day(self):
        return datetime.fromtimestamp(self.clock(), ZONE).date().isoformat()

    def today(self):
        """Money of the whole installation since midnight. An open call counts in full."""
        stages = {row[0]: row[1] for row in self.db.execute("""
            SELECT stage,sum(coalesce(cost,amount)) FROM model_calls JOIN model_days USING(id)
            WHERE day=? GROUP BY stage ORDER BY stage""", (self._day(),))}
        row = self.db.execute("SELECT ceiling FROM model_limits WHERE scope='daily'").fetchone()
        spent = sum(stages.values())
        return dict(stages=stages, spent=spent, limit=row and row[0], left=row and row[0]-spent)

    def breakdown(self, day=None):
        """Money and tokens of a day by stage and model. `cached` is the share of the requests read from the cache."""
        return [dict(row) for row in self.db.execute("""
            SELECT c.stage,coalesce(u.model,'') AS model,count(*) AS calls,sum(coalesce(c.cost,c.amount)) AS cost,
                round(1.0*sum(u.cached)/max(1,sum(u.prompt)),2) AS cached
            FROM model_calls c JOIN model_days d USING(id) LEFT JOIN model_usage u USING(id)
            WHERE d.day=? GROUP BY c.stage,u.model ORDER BY cost DESC""", (day or self._day(),))]

    def reserve(self, project, source, *, provider, stage, mode, amount, request_id):
        """For fixed-price source processors. Only a 'reserved' result permits one call."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT providers FROM model_policy WHERE project=? AND source=?",
                                  (project, source)).fetchone()
            if not row or provider not in json.loads(row[0]):
                return {"status": "denied"}
            return self._reserve(project, provider, stage, mode, amount, digest([source, stage, request_id]))

    def _reserve(self, project, provider, stage, mode, amount, request, route=None, profile="", budget=None, urgent=False):
        pending = self.db.execute("""
            SELECT id FROM model_calls WHERE project=? AND request=? AND cost IS NULL""",
            (project, request)).fetchone()
        if pending:
            return {"status": "unknown", "id": pending[0]}
        if type(amount) is not int or not 0 <= amount < 2**63:
            return {"status": "unpriced"}
        if route:
            now = time.time()
            self.db.execute("DELETE FROM model_slots WHERE expires<=?", (now,))
            if (self.db.execute("SELECT 1 FROM model_delay WHERE provider=? AND earliest>?",
                                (provider, now)).fetchone() or
                    self.db.execute("SELECT count(*) FROM model_slots WHERE provider=?",
                                    (provider,)).fetchone()[0] >= route.parallelism):
                return {"status": "retry"}
        if budget is not None:
            spent = self.db.execute("""
                SELECT coalesce(sum(coalesce(c.cost,c.amount)),0)
                FROM model_profile_calls p JOIN model_calls c USING(id)
                WHERE p.project=? AND p.profile=?""", (project, profile)).fetchone()[0]
            if type(budget) is not int or budget-spent < amount:
                return {"status": "budget"}
        scopes = ("shared", "project:"+project)
        count = self.db.execute("""
            SELECT count(*) FROM model_limits WHERE scope IN (?,?) AND ceiling-used>=?""",
            (*scopes, amount)).fetchone()[0]
        if count != 2:
            return {"status": "budget"}
        if (left := self.today()["left"]) is not None and left < amount + (route.keep if route and not urgent else 0):
            return {"status": "budget"}
        self.db.execute("UPDATE model_limits SET used=used+? WHERE scope IN (?,?)", (amount, *scopes))
        call = self.db.execute("""
            INSERT INTO model_calls(project, provider, stage, mode, amount, request)
            VALUES (?,?,?,?,?,?)""", (project, provider, stage, mode, amount, request))
        self.db.execute("INSERT INTO model_days VALUES (?,?)", (call.lastrowid, self._day()))
        if profile:
            self.db.execute("INSERT INTO model_profile_calls VALUES (?,?,?)", (call.lastrowid, project, profile))
        if route:
            self.db.execute("INSERT INTO model_slots VALUES (?,?,?)",
                            (call.lastrowid, provider, now+route.timeout))
            self._delay(route, route.delay)
        return {"status": "reserved", "id": call.lastrowid}

    def settle(self, call_id, *, cost, tokens=0):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._settle(call_id, cost, tokens)

    def _settle(self, call_id, cost, tokens):
        if not all(type(v) is int and 0 <= v < 2**63 for v in (cost, tokens)):
            raise ValueError("Неверная стоимость или расход")
        call = self.db.execute("SELECT * FROM model_calls WHERE id=? AND cost IS NULL", (call_id,)).fetchone()
        if not call:
            raise ValueError("Нет открытого резерва")
        self.db.execute("UPDATE model_calls SET tokens=?,cost=? WHERE id=?", (tokens, cost, call_id))
        self.db.execute("UPDATE model_limits SET used=used+? WHERE scope IN ('shared',?)",
                        (cost-call["amount"], "project:"+call["project"]))

    def search_web(self, project, versions, *, provider, price, query, at, mode, search, profile="", budget=None):
        """One fixed-price call to a configured search gateway, including derived inputs."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            rows = self._inputs(project, versions, at)
            if not rows or any(provider not in json.loads(row["providers"]) for row in rows):
                return {"status": "denied"}
            key = digest([project, versions, provider, "web_search", query, at])
            hit = self.db.execute("SELECT value FROM model_cache WHERE key=?", (key,)).fetchone()
            if hit and hit[0]:
                return {"status": "ok", "cached": True, "value": json.loads(hit[0])}
            ticket = self._reserve(project, provider, "web_search", mode, price, key, profile=profile, budget=budget)
            if ticket["status"] != "reserved":
                return ticket
            self.db.execute("INSERT OR REPLACE INTO model_cache VALUES (?,NULL)", (key,))
            self.db.executemany("INSERT INTO model_inputs VALUES (?,?,?,?)",
                                [(key, project, r["source"], r["id"]) for r in rows])
        try:
            values = search(query)
            results = [dict(title=str(v["title"])[:300], url=v["url"], text=str(v["text"])[:1200])
                       for v in values[:3] if urlsplit(v["url"]).scheme in ("https", "http")]
        except (OSError, HTTPException, TypeError, KeyError, ValueError):
            return {"status": "unknown", "id": ticket["id"]}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._settle(ticket["id"], price, 0)
            if not self.db.execute("UPDATE model_cache SET value=? WHERE key=?", (encode(results), key)).rowcount:
                return {"status": "denied"}
        return {"status": "ok", "value": results, "cost": price}
