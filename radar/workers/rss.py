"""Feed a recorded HTTP response into Horizon's pre-merge collector."""
from datetime import datetime
import hashlib
import io
import os
import socket
from unittest.mock import patch

import feedparser
import httpx
from rich.console import Console
from src.extractors import ExtractorRegistry
from src.models import Config
from src.scrapers.collector import SourceCollector


async def run(request):
    url = request["url"]
    extractor = request.get("extractor")
    if extractor:
        os.environ[extractor.upper() + "_API_KEY"] = "fixture"
    config = Config(
        ai={"provider": "openai", "model": "offline", "api_key_env": ""},
        sources={"hackernews": {"enabled": False}, "rss": [{"name": "feed", "url": url, "content_extractor": extractor}]},
    )
    collector = SourceCollector(config, Console(file=io.StringIO()), {"fetch": "", "detail": ""})
    body = request["body"].encode()
    response = httpx.Response(request.get("http_status", 200), content=body,
                              headers={"content-type": "application/xml", "retry-after": "0"})
    article = request.get("article")

    def transport(req):
        if req.url == httpx.URL(url):
            return response
        if article is None:
            return httpx.Response(503)
        if isinstance(article, str):
            return httpx.Response(200, text=article)
        return httpx.Response(200, json=article)

    # Horizon returns the feed text even when extraction failed. Observe the
    # actual extractor result to record that distinction on each item.
    extracted = set()
    registry = ExtractorRegistry(config.extractors)
    if extractor:
        engine = registry.get(extractor)
        extract = engine.extract

        async def tracked(link, client):
            result = await extract(link, client)
            if result:
                extracted.add(link)
            return result

        engine.extract = tracked

    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with (patch.object(httpx, "AsyncClient", return_value=client),
          patch("socket.getaddrinfo", return_value=dns),
          patch("src.scrapers.collector.ExtractorRegistry", return_value=registry)):
        report = await collector.fetch(datetime.fromisoformat(request["start"]))
    outcome, = report.outcomes
    # Horizon exposes only hashed entry keys. Recover native GUIDs from the same
    # response without relying on ordinals (old or invalid entries are skipped).
    guids = {}
    for entry in feedparser.parse(io.BytesIO(body), response_headers=dict(response.headers)).entries:
        if guid := entry.get("id"):
            guids[hashlib.sha256(guid.encode()).hexdigest()[:16]] = guid
    items = []
    for row in outcome.items:
        if row.published_at > datetime.fromisoformat(request["end"]):
            continue
        items.append({
            "external_id": guids.get(row.id.split(":")[-1], row.id),
            "incomplete": bool(extractor and str(row.url) not in extracted),
            "extractor": extractor,
            "source_url": str(row.url), "title": row.title, "text": row.content,
            "author": row.author, "metadata": row.metadata, "time_kind": "publisher",
            "horizon_id": row.id, "published_at": row.published_at.isoformat().replace("+00:00", "Z"),
        })
    errors = sum("/entry:" in name for name in outcome.failures)
    status = outcome.status
    if response.status_code in {401, 403, 429}:
        status = "blocked"
    elif status == "success" and not items:
        status = "empty"
    return {"items": items, "status": status, "http_status": response.status_code,
            "reasons": {"invalid_entry": errors} if errors else {}}
