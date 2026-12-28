"""Feed a recorded HTTP response into Horizon's pre-merge collector."""
from datetime import datetime
import io
import socket
from unittest.mock import patch

import httpx
from rich.console import Console
from src.models import Config
from src.scrapers.collector import SourceCollector

from . import feed
from .sources import observation


async def run(request):
    url = request["url"]
    extractor = request.get("extractor")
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

    extracted = set()
    registry = feed.registry(config, extractor, extracted)
    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
    with (patch.object(httpx, "AsyncClient", return_value=client),
          patch("socket.getaddrinfo", return_value=dns),
          patch("src.scrapers.collector.ExtractorRegistry", return_value=registry)):
        report = await collector.fetch(datetime.fromisoformat(request["start"]))
    outcome, = report.outcomes
    end = datetime.fromisoformat(request["end"])
    items = [observation(row) for row in outcome.items if row.published_at <= end]
    feed.restore(items, response, extractor, extracted)
    errors = sum("/entry:" in name for name in outcome.failures)
    status = outcome.status
    if response.status_code in {401, 403, 429}:
        status = "blocked"
    elif status == "success" and not items:
        status = "empty"
    return {"items": items, "status": status, "http_status": response.status_code,
            "reasons": {"invalid_entry": errors} if errors else {}}
