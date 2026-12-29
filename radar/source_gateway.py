"""Optional WSGI endpoint for a separate, egress-restricted OpenBB or browser host."""
import asyncio
from datetime import datetime
import hmac
import json
import os
import re


async def browser(username, since, limit):
    from playwright.async_api import async_playwright
    from src.models import TwitterConfig
    from src.scrapers.twitter_playwright import TwitterPlaywrightScraper, _load_browser_cookies

    session = _load_browser_cookies(os.environ["RADAR_X_COOKIES"])
    if not session:
        raise PermissionError
    config = TwitterConfig(users=[username], mode="playwright", fetch_limit=limit)
    scraper = TwitterPlaywrightScraper(config)
    async with async_playwright() as pw:
        chromium = await pw.chromium.launch(headless=True)
        try:
            context = await chromium.new_context(service_workers="block")
            await context.add_cookies(session)
            rows = await scraper._scrape_user(context, username, datetime.fromisoformat(since))
            if rows is None:
                raise RuntimeError
            return rows
        finally:
            await chromium.close()


def read(method, params):
    if method == "playwright":
        return asyncio.run(browser(**params))
    from openbb import obb
    query = obb.news.company if method == "news.company" else obb.equity.fundamental.filings
    return [row.model_dump(mode="json") for row in query(**params).results or []]


def permitted(rules, method, params):
    if type(params.get("limit")) is not int or params["limit"] <= 0:
        return False
    if method == "playwright":
        if set(params) != {"username", "since", "limit"} or not re.fullmatch(r"\w{1,15}", params["username"]):
            return False
        if not datetime.fromisoformat(params["since"].replace("Z", "+00:00")).tzinfo:
            return False
        keys = ["username"]
    elif method in {"news.company", "equity.fundamental.filings"}:
        if set(params) != {"provider", "symbol", "limit"}:
            return False
        keys = ["provider", "symbol"]
    else:
        return False
    return any(rule["method"] == method and params["limit"] <= rule["limit"]
               and all(rule[key] == params[key] for key in keys) for rule in rules)


class Gateway:
    def __init__(self, token, rules, provider=read):
        self.token, self.rules, self.provider = token, rules, provider

    def __call__(self, environ, start_response):
        def reply(status, body=b"[]"):
            start_response(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store")])
            return [body]

        try:
            if (not self.token or environ["REQUEST_METHOD"] != "POST" or not hmac.compare_digest(
                    environ.get("HTTP_AUTHORIZATION", ""), "Bearer " + self.token)):
                return reply("403 Forbidden")
            size = int(environ["CONTENT_LENGTH"])
            if not 0 < size <= 8192:
                return reply("413 Content Too Large")
            payload = json.loads(environ["wsgi.input"].read(size))
            method, params = payload["method"], payload["params"]
            if not permitted(self.rules, method, params):
                return reply("403 Forbidden")
            data = self.provider(method, params)
            return reply("200 OK", json.dumps(data, allow_nan=False).encode())
        except ImportError:
            return reply("503 Service Unavailable")
        except Exception:
            return reply("502 Bad Gateway")


def application(environ, start_response):
    app = Gateway(os.getenv("RADAR_GATEWAY_KEY"), json.loads(os.getenv("RADAR_GATEWAY_RULES", "[]")))
    return app(environ, start_response)
