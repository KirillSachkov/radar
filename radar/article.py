"""Read the page behind a chosen story: its text, its links and the publisher's address."""
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
import json
import re
import time
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

from .source_transport import Restricted, destination, https

GOOGLE = "news.google.com"
TECHMEME = "www.techmeme.com"
HEADERS = {"user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0 Safari/537.36",
           "accept": "text/html,application/xhtml+xml", "accept-language": "en,ru;q=0.8"}
LIMIT = 3 * 1024 * 1024
LINKS, ADDRESS = 60, 300      # links kept from a page and the longest of them
SKIP = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "template", "button"}
BLOCKS = {"p", "li", "h1", "h2", "h3", "blockquote", "pre", "td"}


def outward(link):
    """The target of a "leaving the site" address like /go/?url=https://…"""
    for name, value in parse_qsl(urlsplit(link).query):
        if name in ("url", "u", "to", "target") and value.startswith("https://") and urlsplit(value).hostname:
            return value
    return link


class Page(HTMLParser):
    def __init__(self, url):
        super().__init__(convert_charrefs=True)
        self.url, self.hidden, self.block = url, [], None
        self.lines, self.links, self.about = [], [], ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("property", attrs.get("name")) in ("og:description", "description"):
            self.about = self.about or (attrs.get("content") or "").strip()
        if tag in SKIP:
            if len(self.hidden) < 100:
                self.hidden.append(tag)
        elif not self.hidden and tag in BLOCKS:
            self.close_block()
            self.block = []
        elif not self.hidden and tag == "a" and len(self.links) < LINKS:
            try:
                link = outward(urljoin(self.url, attrs.get("href") or ""))
                # Programs disagree about the host of an address with a backslash or a space.
                if urlsplit(link).scheme == "https" and not re.search(r"[\\\s\x00-\x1f]", link) and len(link) <= ADDRESS and link not in self.links:
                    self.links.append(link)
            except ValueError:
                pass

    def handle_endtag(self, tag):
        if tag in self.hidden:
            # An unclosed inner tag must not hide the rest of the page.
            while self.hidden.pop() != tag:
                pass
        elif tag in BLOCKS:
            self.close_block()

    def handle_data(self, data):
        if self.block is not None and not self.hidden:
            self.block.append(data)

    def close_block(self):
        text = " ".join("".join(self.block or []).split())
        if len(text) > 30 and text not in self.lines[-3:]:
            self.lines.append(text)
        self.block = None


def request(url, deadline, *, method="GET", body="", headers=HEADERS):
    for _ in range(5):
        host, address = destination(url, None, None, deadline)
        parts = urlsplit(url)
        path = quote((parts.path or "/") + ("?" + parts.query if parts.query else ""), safe="/%:@!$&'()*+,;=~?[]")
        status, answer, data = https(dict(method=method, path=path, body=body, headers=headers),
                                     host, address, deadline - time.monotonic(), LIMIT)
        if status in (301, 302, 303, 307, 308) and answer.get("location"):
            url, method, body = urljoin(url, answer["location"]), "GET", ""
            continue
        if status != 200:
            raise Restricted(f"http_{status}")
        kind = answer.get("content-type", "")
        charset = re.search(r"charset=([\w-]+)", kind)
        try:
            text = data[:LIMIT].decode(charset[1] if charset else "utf-8", "replace")
        except (LookupError, ValueError):
            text = data[:LIMIT].decode("utf-8", "replace")
        # Some encodings yield half of a pair, which no request or database can hold.
        return url, kind, text.encode("utf-8", "replace").decode()
    raise Restricted("request_limit")


def publisher(url, deadline):
    """Google News hides the address behind a signed request of its own web player."""
    _, _, text = request(url, deadline)
    signed = [re.search(rf'data-n-a-{name}="([^"]+)"', text) for name in ("id", "ts", "sg")]
    if not all(signed):
        return None
    key, stamp, signature = (m[1] for m in signed)
    blob = json.dumps(["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None,
                                       None, None, None, 0, 1], "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
                       key, int(stamp), signature])
    _, _, answer = request(f"https://{GOOGLE}/_/DotsSplashUi/data/batchexecute", deadline, method="POST",
                           body=urlencode({"f.req": json.dumps([[["Fbv4je", blob, None, "generic"]]])}),
                           headers={**HEADERS, "content-type": "application/x-www-form-urlencoded;charset=UTF-8"})
    found = re.search(r'"garturlres","(https?://[^"]+)"', answer.replace('\\"', '"'))
    if found:
        link = json.loads('"' + found[1].replace("\\\\", "\\") + '"')
        return None if urlsplit(link).hostname == GOOGLE else link


def headline(url, deadline):
    """A Techmeme page is a headline over someone's article."""
    _, _, text = request(url, deadline)
    # The page holds the whole day, the fragment names the item.
    text = text[max(0, text.find(f'"{urlsplit(url).fragment.removeprefix("a")}"')):]
    link = re.search(r'<a\b(?=[^>]*class="ourh")[^>]*href="(https://[^"]+)"', text, re.I)
    return link and unescape(link[1])


BEHIND = {GOOGLE: publisher, TECHMEME: headline}


LONG = 40000


def read(url, *, timeout=25, limit=LONG):
    """Never raises: a card can still be written from the feed. An empty text means the page was not read."""
    found = dict(url=url, text="", links=[])
    deadline = time.monotonic() + timeout
    try:
        if behind := BEHIND.get(urlsplit(url).hostname):
            url = behind(url, deadline)
            if not url:
                return found
            found["url"] = url
        final, kind, text = request(url, deadline)
        if "html" not in kind:
            return found
        page = Page(final)
        for start in range(0, len(text), 65536):
            if time.monotonic() > deadline:
                break
            page.feed(text[start:start+65536])
        page.close_block()
        body = "\n".join(page.lines)
        found.update(text=(page.about + "\n" + body if page.about else body)[:limit], links=page.links)
    except (OSError, HTTPException, ValueError, AssertionError):
        pass
    return found
