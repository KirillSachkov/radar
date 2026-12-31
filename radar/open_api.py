"""Anonymous JSON lists of ai-news-bot that Horizon does not collect.

Horizon does read the Hacker News front page, but asks for every story and comment
one by one: 25 stories did not fit into its time limit. One list replaces them.
"""
from base64 import b64decode
from datetime import datetime, timedelta
from html import unescape
import json
import re
from urllib.parse import quote, urlencode, urlsplit

from .archive import encode, utc
from .source_transport import Transport

HF = "https://huggingface.co"
HN = "https://hn.algolia.com/api/v1/"

HN_TAGS = {"hn_front_page": "front_page", "hn_show": "show_hn", "hn_new": "story", "hn_topic": "story"}


def address(entry, at):
    kind, limit = entry["type"], entry.get("limit", 25)
    if kind in {"github_org", "hf_spaces"}:
        return entry["url"]
    if kind in HN_TAGS:
        query = {"tags": HN_TAGS[kind], "hitsPerPage": limit}
        if kind == "hn_topic":
            query["query"] = entry["query"]
        return HN + ("search?" if kind == "hn_front_page" else "search_by_date?") + urlencode(query)
    if kind == "hf_daily_papers":
        return f"{HF}/api/daily_papers?limit={limit}"
    if kind == "hf_trending_models":
        return f"{HF}/api/models?sort=trendingScore&direction=-1&limit={limit}"
    since = (datetime.fromisoformat(at.replace("Z", "+00:00")) - timedelta(days=entry.get("days", 7))).date()
    search = f"created:>{since} stars:>={entry.get('min_stars', 150)}"
    if entry.get("query"):
        search += " " + entry["query"]
    return (f"https://api.github.com/search/repositories?q={quote(search)}"
            f"&sort=stars&order=desc&per_page={limit}")


def plain(text):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def item(key, title, url, published, *, text="", kind="rss", discussion=None, **metadata):
    links = [discussion] if discussion else []
    return dict(external_id=key, horizon_id=key, source_type=kind, source_url=url, title=plain(title),
                text=plain(text), original_url=None if url == discussion else url,
                discussion_url=discussion, links=links, metadata=dict(metadata, discussion_url=discussion),
                time_kind="publisher", published_at=utc(published))


def story(row):
    key = str(row["objectID"])
    discussion = "https://news.ycombinator.com/item?id=" + key
    return item(key, row["title"], row.get("url") or discussion, row["created_at"],
                text=row.get("story_text"), kind="hackernews", discussion=discussion,
                score=row.get("points") or 0, descendants=row.get("num_comments") or 0)


def paper(row):
    data = row["paper"]
    # The page on Hugging Face is the publication here, the paper itself can be older.
    return item(data["id"], data["title"], f"{HF}/papers/{data['id']}",
                data.get("submittedOnDailyAt") or data["publishedAt"], text=data.get("summary"))


def model(row):
    return item(row["id"], "Модель " + row["id"], f"{HF}/{row['id']}", row["createdAt"],
                text=row.get("pipeline_tag"))


def space(row):
    return item(row["id"], "Hugging Face Space " + row["id"], f"{HF}/spaces/{row['id']}", row["createdAt"])


def repository(row):
    name, about = row["full_name"], row.get("description") or ""
    return item(name.lower(), f"{name}: {about}" if about else name, row["html_url"], row["created_at"],
                text=about, kind="github", repository_created=True)


KINDS = {
    **dict.fromkeys(HN_TAGS, ("hits", story)),
    "hf_daily_papers": (None, paper), "hf_trending_models": (None, model), "hf_spaces": (None, space),
    "github_org": (None, repository), "github_rising": ("items", repository),
}


def collect(entry, *, source, run, start, end, fixtures=None):
    url = address(entry, end)
    host = urlsplit(url).hostname
    packet = dict(schema=1, source=source, run=run, mode="live", start=start, end=end, observed_at=end,
                  next_cursor=end, adapter_revision="radar:open-api:1", items=[],
                  access="network" if fixtures is None else "fixture")
    transport = Transport(dict(kind="open_api", settings={}, allow_hosts=[host]), fixtures, source, start, None, "live")
    urls = [url]
    if entry["type"] == "github_rising" and entry.get("tools"):
        tools = entry["tools"]
        urls.append(address(dict(entry, min_stars=tools["min_stars"], query=tools["query"]), end))
        packet["adapter_revision"] = "radar:open-api:2"
    field, parse = KINDS[entry["type"]]
    rows = []
    complete = False
    for url in urls:
        parts = urlsplit(url)
        reply = transport(dict(url=url, path=f"{parts.path}?{parts.query}", method="GET", body="",
                               headers={"user-agent": "Radar/1", "accept": "application/json"}))
        if reply.get("status_code") != 200:
            break
        try:
            data = json.loads(b64decode(reply["body"]))
            page = data[field] if field else data
            if not isinstance(page, list):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            break
        rows.extend(page)
    else:
        complete = True
    broken = 0
    for row in rows:
        try:
            if row.get("fork") or row.get("archived") or row.get("private"):
                continue
            found = parse(row)
        except (ValueError, KeyError, TypeError, AttributeError):
            broken += 1
            continue
        if moment(start) <= moment(found["published_at"]) <= moment(end):
            packet["items"].append(found)
    if len(urls) > 1:
        # Keep different versions of the same project for the archive.
        packet["items"] = list({encode(row): row for row in packet["items"]}.values())
    if not complete:
        packet.update(status="partial_failure" if packet["items"] else "failure", **transport.diagnostic)
    if broken:
        packet["reasons"] = {"invalid_entry": broken}
    return packet


def moment(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
