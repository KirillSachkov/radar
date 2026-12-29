"""Use the pinned SourceCollector without merging or processing results."""
from datetime import datetime
import io
import json
import socket
import os
import re
from base64 import b64decode
from unittest.mock import patch

from bs4 import BeautifulSoup
import httpx
from rich.console import Console
from src.models import Config, SOURCE_REGISTRY
from src.scrapers.collector import SourceCollector
from src.scrapers.twitter import expand_twitter_discussions

from . import feed
from .source_gateway import adapters


def observation(row):
    chart = "trending_period" in row.metadata
    discussion = row.metadata.get("discussion_url")
    url = str(row.url)
    links = re.findall(r"""https?://[^\s<>"']+""", row.content or "")
    original = row.metadata.get("external_url") or (url if url != discussion else None)
    if discussion:
        links.extend([discussion, url])
    return {
        "external_id": row.title if chart else row.id.split(":", 2)[2],
        "horizon_id": row.id, "source_type": row.source_type.value,
        "source_url": url, "title": row.title, "text": row.content,
        "original_url": original, "discussion_url": discussion, "links": list(dict.fromkeys(links)),
        "comments": [c.model_dump(mode="json") for c in row.comments],
        "incomplete": not row.content or row.content.endswith("..."),
        "author": row.author, "metadata": row.metadata, "profile": row.profile,
        "time_kind": "chart" if chart else "publisher",
        "published_at": None if chart else row.published_at.isoformat().replace("+00:00", "Z"),
    }


def telegram_links(items, response):
    soup = BeautifulSoup(response.text, "html.parser")
    messages = {node["data-post"].split("/")[-1]: node
                for node in soup.select("div.tgme_widget_message[data-post]")}
    for item in items:
        key = item["external_id"]
        item["source_url"] = f"https://t.me/{item['metadata']['channel']}/{key}"
        # The first external URL can be a repeated signature, not evidence.
        item["original_url"] = None
        item["preview"] = {"first": next(iter(messages)), "last": next(reversed(messages))}
        item["links"] = [node["href"] for node in messages[key].select(".js-message_text a[href]")
                         if node["href"].startswith(("https://", "http://"))]


async def run(request):
    with socket.socket(fileno=request["channel"]) as sock, sock.makefile("rb") as stream:
        pages = []

        def ask(packet):
            sock.sendall((json.dumps(packet) + "\n").encode())
            return json.loads(stream.readline())

        async def resolve(hostname, port):
            reply = ask(dict(validate=hostname))
            return set(reply.get("addresses", []))

        def exchange(req):
            reply = ask(dict(url=str(req.url), path=req.url.raw_path.decode(), method=req.method,
                             headers=dict(req.headers), body=req.content.decode()))
            if "error" in reply:
                raise httpx.RequestError(reply["error"], request=req)
            response = httpx.Response(reply["status_code"], content=b64decode(reply["body"]),
                                      headers=reply["headers"])
            if response.is_success:
                pages.append(response)
            return response
        with patch("src.common.url_security._resolve_hostname", resolve):
            try:
                return await scrape(request, exchange, pages)
            except (TypeError, KeyError, ValueError):
                return {"items": [], "status": "blocked", "limitation": "invalid_source"}


async def scrape(request, exchange, pages):
    options = request["config"]
    kind = options["kind"]
    settings = options["settings"]
    config = Config(
        ai={"provider": "openai", "model": "offline", "api_key_env": ""},
        sources={"hackernews": {"enabled": False},
                 kind: [settings] if SOURCE_REGISTRY[kind].config_is_list else settings},
    )
    if config.sources.enabled_target_counts() != {kind: 1}:
        return {"items": [], "status": "blocked", "limitation": "one_target_required"}
    collector = SourceCollector(config, Console(file=io.StringIO()), {"fetch": "", "detail": ""})
    client_type = httpx.AsyncClient

    def client(**kwargs):
        return client_type(transport=httpx.MockTransport(exchange), max_redirects=4, **kwargs)

    if kind == "twitter":
        os.environ["APIFY_TOKEN"] = "placeholder"
    end = datetime.fromisoformat(request["end"])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return end.astimezone(tz) if tz else end.replace(tzinfo=None)

    precision = {}
    extracted = set()
    extractor = settings.get("content_extractor") if kind == "rss" else None
    engines = feed.registry(config, extractor, extracted)
    with (patch("src.scrapers.github.datetime", Clock),
          patch("src.scrapers.gdelt.datetime", Clock),
          patch("src.scrapers.google_news.datetime", Clock),
          adapters(options, exchange, precision),
          patch.object(httpx, "AsyncClient", side_effect=client),
          patch("src.scrapers.collector.ExtractorRegistry", return_value=engines)):
        report = await collector.fetch(datetime.fromisoformat(request["start"]))
        if kind == "twitter":
            outcome, = report.outcomes
            tweets = [row for row in outcome.items if row.published_at <= end]
            outcome.items = tweets[:max(0, config.sources.twitter.fetch_limit)]
            await expand_twitter_discussions(outcome.items, config.sources.twitter, icons={})
    outcome, = report.outcomes
    items = [observation(row) for row in outcome.items
             if "trending_period" in row.metadata or row.published_at <= end]
    if options.get("trusted_primary") is True and (
            kind == "rss" or kind == "github" and settings["type"] == "repo_releases"):
        for item in items:
            item["primary"] = True
    if kind == "openbb":
        for item in items:
            item["precision"] = precision.get(item["source_url"], "unknown")
    if kind == "rss" and items:
        feed.restore(items, pages[0], extractor, extracted)
    if kind == "github" and settings["type"] == "user_events" and items:
        events = {str(event["id"]): event for page in pages for event in page.json()}
        for item in items:
            event = events[item["external_id"]]
            item["metadata"].update(repo_id=event["repo"].get("id"),
                                    head=event.get("payload", {}).get("head"))
    if kind == "bluesky":
        for item in items:
            item["matched_by"] = item["metadata"].get("query", item["metadata"]["handle"])
    if kind == "gdelt":
        for item in items:
            item.update(time_kind="indexed", published_at=None, indexed_at=item["published_at"])
    if kind == "google_news":
        async with httpx.AsyncClient(transport=httpx.MockTransport(exchange), max_redirects=4) as resolver:
            for item in items:
                item.update(original_url=None, time_kind="aggregator")
                url = httpx.URL(item["source_url"])
                if options.get("resolve_original") is True and url.host == "news.google.com":
                    try:
                        response = await resolver.get(url, follow_redirects=True)
                        if response.is_success and response.url.host != url.host:
                            item["original_url"] = str(response.url)
                            item["links"].append(str(response.url))
                    except httpx.HTTPError:
                        pass
    if kind == "telegram" and items:
        telegram_links(items, pages[-1])
    errors = sum("/entry:" in name for name in outcome.failures)
    status = "empty" if not items and outcome.status == "success" else outcome.status
    return {"items": items, "status": status, "reasons": {"invalid_entry": errors} if errors else {}}
