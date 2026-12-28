"""Optional clients stay outside the Horizon process and return raw records."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from src.scrapers.base import FetchResult
from src.scrapers.openbb import OpenBBScraper
from src.scrapers.twitter_playwright import TwitterPlaywrightScraper


@contextmanager
def adapters(options, exchange, precision):
    def records(method, **params):
        request = httpx.Request("POST", options["gateway"], json={"method": method, "params": params})
        response = exchange(request)
        response.request = request
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, list):
            raise ValueError("Invalid gateway response")
        return data

    def sdk(method):
        def read(**kwargs):
            rows = records(method, **kwargs)
            for row in rows:
                date = row.get("filing_date") or row.get("date")
                url = row.get("report_url") or row.get("url")
                precision[url] = "day" if len(str(date)) == 10 else "second"
            return SimpleNamespace(results=[SimpleNamespace(**row) for row in rows])
        return read

    async def browser(scraper, since):
        username, = scraper.twitter_config.users
        limit = scraper.twitter_config.fetch_limit
        tweets = records("playwright", username=username, since=since.isoformat(), limit=limit)
        items = [item for row in tweets[:limit] if (item := scraper._parse_tweet(row, username))
                 and item.published_at >= since]
        return FetchResult(items=items, successful=1)

    obb = SimpleNamespace(
        news=SimpleNamespace(company=sdk("news.company")),
        equity=SimpleNamespace(fundamental=SimpleNamespace(filings=sdk("equity.fundamental.filings"))))
    with (patch.object(OpenBBScraper, "_try_import_obb", return_value=obb),
          patch.object(TwitterPlaywrightScraper, "fetch", browser)):
        yield
