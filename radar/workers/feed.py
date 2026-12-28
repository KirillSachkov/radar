"""Preserve original GUIDs and distinguish full, extracted and fallback text."""
import hashlib
import io
import os

from bs4 import BeautifulSoup
import feedparser
from src.extractors import ExtractorRegistry


def registry(config, name, extracted):
    engines = ExtractorRegistry(config.extractors)
    if name:
        engine = engines.get(name)
        if engine is None:
            raise ValueError("extractor")
        # A marker satisfies the provider's interface. The actual authorization
        # header, if allowed, is added to the validated endpoint in the parent.
        os.environ[name.upper() + "_API_KEY"] = "placeholder"
        extract = engine.extract

        async def tracked(link, client):
            result = await extract(link, client)
            if result:
                extracted.add(link)
            return result

        engine.extract = tracked
    return engines


def restore(items, response, extractor, extracted):
    feed = feedparser.parse(io.BytesIO(response.content), response_headers=dict(response.headers))
    entries = {}
    for entry in feed.entries:
        key = entry.get("id") or entry.get("link")
        if key:
            entries[hashlib.sha256(key.encode()).hexdigest()[:16]] = entry
    for item in items:
        entry = entries.get(item["external_id"], {})
        item["external_id"] = entry.get("id") or item["horizon_id"]
        item["extractor"] = extractor
        item["incomplete"] = (item["source_url"] not in extracted if extractor
                              else not entry.get("content") or not item["text"])
        for part in [entry.get("summary", ""), *(p.get("value", "") for p in entry.get("content", []))]:
            if "<" in part:
                for link in BeautifulSoup(part, "html.parser").select("a[href]"):
                    if link["href"].startswith(("https://", "http://")) and link["href"] not in item["links"]:
                        item["links"].append(link["href"])
