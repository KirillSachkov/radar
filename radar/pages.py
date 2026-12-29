"""Public pages without a feed: newsrooms, a changelog, price tables and Telegram previews."""
from base64 import b64decode
from datetime import datetime, timedelta
from html.parser import HTMLParser
from itertools import islice
import re
from urllib.parse import urljoin, urlsplit

from .archive import digest, utc
from .open_api import moment
from .source_transport import Transport

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
HEADINGS = {"h1", "h2", "h3", "h4"}
HEADERS = {"user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0 Safari/537.36",
           "accept": "text/html", "accept-language": "en-US,en;q=0.8"}
DAY = timedelta(days=1)
AD = re.compile(r"\berid\b|#(реклама|промо|ad)\b|^реклама\.", re.I | re.M)
CARD, CLIMB, DATES = 2000, 15, 200     # the largest card in nodes and lines, steps up from a date, dates of one page


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent, self.children = tag, attrs, parent, []

    def walk(self):
        stack = [self]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(child for child in reversed(node.children) if isinstance(child, Node))

    def strings(self, skip=()):
        """Visible pieces of text in the order of the page."""
        stack = [self]
        while stack:
            node = stack.pop()
            if isinstance(node, str):
                yield node
            elif node.tag == "br":
                yield "\n"
            elif node.tag not in ("script", "style", *skip):
                stack.extend(reversed(node.children))

    def text(self, skip=()):
        lines = (" ".join(line.split()) for line in "".join(self.strings(skip)).split("\n"))
        return "\n".join(line for line in lines if line)

    def has(self, name):
        return name in (self.attrs.get("class") or "").split()

    def find(self, name):
        return next((node for node in self.walk() if node.has(name)), None)


class Tree(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.root = self.here = Node("", {}, None)
        self.depth = 0
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs), self.here)
        self.here.children.append(node)
        if tag not in VOID and self.depth < 500:
            self.here, self.depth = node, self.depth + 1

    def handle_startendtag(self, tag, attrs):
        self.here.children.append(Node(tag, dict(attrs), self.here))

    def handle_endtag(self, tag):
        node, up = self.here, 1
        while node.parent and node.tag != tag:
            node, up = node.parent, up + 1
        if node.parent:
            self.here, self.depth = node.parent, self.depth - up

    def handle_data(self, data):
        self.here.children.append(data)


def item(key, title, url, published, *, text="", links=(), **metadata):
    return dict(external_id=key, horizon_id=key, source_type="page", source_url=url, title=title[:300], text=text,
                original_url=url, discussion_url=None, links=list(links), metadata=metadata,
                time_kind="publisher", published_at=published)


def day(text):
    """Midnight of a date without a time. The caller treats it as 'some time that day'."""
    found = re.fullmatch(r"([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})", text.strip())
    if found and found[1].lower() in MONTHS:
        return f"{found[3]}-{MONTHS.index(found[1].lower()) + 1:02}-{int(found[2]):02}"
    return text.strip() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text.strip()) else None


def dated(key, title, url, stamp, **fields):
    whole = day(stamp)
    if not whole and not re.search(r"(Z|[+-]\d\d:?\d\d)$", stamp):
        stamp += "Z"
    published = utc(whole + "T00:00:00Z" if whole else stamp)
    midnight = published[11:19] == "00:00:00"
    return item(key, title, url, published, **fields, **({"whole_day": True} if midnight else {}))


def stamps(tree):
    """Every date of a page and where it stands."""
    for node in tree.walk():
        if node.tag == "time":
            stamp = node.attrs.get("datetime") or node.text()
        else:
            stamp = next((c for c in node.children if isinstance(c, str) and day(c)), "")
        if day(stamp) or re.match(r"\d{4}-\d{2}-\d{2}T", stamp):
            yield node, stamp


def newsroom(entry, tree):
    """Go up from a date to the smallest block with a titled link of the same site, but not into the next date."""
    base, found, dates = entry["url"], {}, list(islice(stamps(tree), DATES))
    around, size = {}, {}
    for node in reversed(list(tree.walk())):
        size[id(node)] = size.get(id(node), 0) + 1 + sum(len(c) // 50 for c in node.children if isinstance(c, str))
        if node.parent:
            size[id(node.parent)] = size.get(id(node.parent), 0) + size[id(node)]
    for node, stamp in dates:
        while node:
            around.setdefault(id(node), set()).add(day(stamp) or stamp[:10])
            node = node.parent
    for node, stamp in dates:
        card, steps = node, 0
        while card and len(around[id(card)]) == 1 and size[id(card)] <= CARD and steps < CLIMB:
            steps += 1
            links = [a for a in card.walk() if a.tag == "a" and own(base, a.attrs.get("href"))]
            heading = next((h.text() for h in card.walk() if h.tag in HEADINGS and h.text()), "")
            title = link = None
            if card.tag == "a" and own(base, card.attrs.get("href")):
                link, title = card, heading or card.text(skip=("p", "time"))
            elif heading and links:
                # The link around the heading, else the last one: the first is often a section.
                link, title = next((a for a in links if heading in a.text()), links[-1]), heading
            elif named := [a for a in links if len(a.text().split()) > 2]:
                link, title = named[0], named[0].text()
            if title:
                url = urljoin(base, link.attrs["href"]).partition("#")[0]
                found.setdefault(url, dated(url, title.replace("\n", " "), url, stamp))
                break
            card = card.parent
    return list(found.values())


def own(base, href):
    try:
        url = urlsplit(urljoin(base, href or ""))
        return (url.scheme == "https" and url.hostname == urlsplit(base).hostname
                and url.path.strip("/") not in ("", urlsplit(base).path.strip("/")))
    except ValueError:
        return False


def changelog(entry, tree):
    """Dates in second-level headings, changes under them in third-level ones."""
    found, date, current = [], None, None
    for node in tree.walk():
        if node.tag == "h2":
            stamp = re.search(r"\d{4}-\d{2}-\d{2}", node.text())
            date, current = stamp and stamp[0], None
        elif node.tag == "h3" and date:
            title = node.text().strip(" #\u200b")
            url = f'{entry["url"]}#{node.attrs.get("id") or "date-" + date}'
            current = dated(f"{date}:{title}", title, url, date)
            found.append(current)
        elif node.tag in ("p", "li") and current and len(current["text"]) < 1500:
            current["text"] = (current["text"] + "\n" + node.text()).strip()
    return found


def prices(entry, tree):
    """Only plain monthly quotes next to the name of a plan. One table a day, so that a return to old prices is seen."""
    words = [" ".join(piece.split()) for piece in tree.strings() if piece.strip()]
    found = {}
    for number, word in enumerate(words):
        if word not in entry["plans"] or word in found:
            continue
        for next_word, unit in zip(words[number+1:number+9], words[number+2:number+10]):
            if next_word in entry["plans"]:
                break
            if re.fullmatch(r"\$\d+(\.\d+)?", next_word) and unit.lower() in {"/month", "per month", "if billed monthly."}:
                found[word] = next_word
                break
    if set(found) != set(entry["plans"]):
        raise ValueError("Таблица цен не разобрана")
    title = f'{entry["product"]}: ' + ", ".join(f"{plan} {price}" for plan, price in found.items())
    # The page has no date. The archive knows when a table was first seen, the desk compares two tables.
    return [dict(item(f'prices:{entry["today"]}:{digest(found)[:16]}', title, entry["url"], None, prices=found, product=entry["product"]),
                 time_kind="unknown")]


def number(text):
    """The count at the end of a public counter: 12.3K."""
    found = re.search(r"(\d+(?:\.\d+)?)([KM]?)\s*$", text or "")
    return round(float(found[1]) * {"": 1, "K": 1_000, "M": 1_000_000}[found[2]]) if found else None


def response(post):
    views = post.find("tgme_widget_message_views")
    marks = [number(node.text()) or 0 for node in post.walk() if node.has("tgme_reaction")]
    return dict(views=number(views.text()) if views else None, reactions=sum(marks))


def telegram(entry, tree):
    found, posts, stack = [], [], [tree]
    while stack:
        node = stack.pop()
        if node.attrs.get("data-post"):
            posts.append(node)
        else:
            stack.extend(child for child in reversed(node.children) if isinstance(child, Node))
    name = tree.find("tgme_channel_info_header_title")
    name = name.text() if name else entry["channel"]
    own = {"own": True} if entry.get("role") == "own" else {}
    if not any(node.find("js-message_text") for node in posts):
        raise ValueError("Нет страницы канала")
    for node in posts:
        post = node.attrs["data-post"]
        body = node.find("js-message_text")
        stamp = next((n.attrs["datetime"] for n in node.walk() if n.tag == "time" and n.attrs.get("datetime")), None)
        text = body.text() if body else ""
        if not text or not stamp or node.has("service_message"):
            continue
        links = []
        for a in body.walk():
            href = (a.attrs.get("href") or "").replace("&amp;", "&") if a.tag == "a" else ""
            if href.startswith("https://") and len(href) <= 300 and not re.match(r"https://(t|telegram)\.me/", href):
                links.append(href)
        if AD.search(text) or any("erid=" in link for link in links):
            continue
        # A greeting or an emoji alone says nothing, so the next line joins it.
        title, *rest = text.split("\n")
        while rest and len(title) < 20:
            title += " " + rest.pop(0)
        title = title if len(title) <= 160 else title[:160].rpartition(" ")[0] + "…"
        found.append(item(post.rpartition("/")[2], title, "https://t.me/" + post, utc(stamp), text=text,
                          links=dict.fromkeys(links), post=True, channel=name, **response(node), **own))
    return found


def address(entry):
    return f'https://t.me/s/{entry["channel"]}' if entry["type"] == "telegram_web" else entry["url"]


KINDS = {"listing": newsroom, "pricing": prices, "telegram_web": telegram}


def collect(entry, *, source, run, start, end, fixtures=None):
    url = address(entry)
    packet = dict(schema=1, source=source, run=run, mode="live", start=start, end=end, observed_at=end,
                  next_cursor=end, adapter_revision="radar:pages:1", items=[],
                  access="network" if fixtures is None else "fixture")
    transport = Transport(dict(kind="page", settings={}, allow_hosts=[urlsplit(url).hostname, *entry.get("moved", [])]),
                          fixtures, source, start, None, "live")
    for _ in range(4):
        parts = urlsplit(url)
        reply = transport(dict(url=url, path=(parts.path or "/") + ("?" + parts.query if parts.query else ""),
                               method="GET", body="", headers=HEADERS))
        if reply.get("status_code") not in (301, 302, 307, 308) or not reply["headers"].get("location"):
            break
        url = urljoin(url, reply["headers"]["location"])
    if reply.get("status_code") != 200:
        return dict(packet, status="failure", **transport.diagnostic)
    parse = changelog if urlsplit(entry.get("url", "")).hostname == "api-docs.deepseek.com" else KINDS[entry["type"]]
    try:
        found = parse(dict(entry, today=end[:10]), Tree(b64decode(reply["body"]).decode("utf-8", "replace")).root)
    except (ValueError, KeyError, TypeError, AssertionError):
        found = None
    if not found and (found is None or entry["type"] != "telegram_web"):
        # A page that lost its news is broken, not quiet. A channel may consist of pictures.
        return dict(packet, status="failure")
    for row in found:
        stamp = row["published_at"]
        late = DAY if row["metadata"].get("whole_day") else timedelta()
        # Older posts of a channel are no news, but they show what its readers respond to.
        if stamp is None or row["metadata"].get("post") and moment(stamp) <= moment(end) or moment(start) - late <= moment(stamp) <= moment(end):
            packet["items"].append(row)
    return packet
