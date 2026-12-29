"""One authorized HTTPS request per worker message, including redirects."""
from base64 import b64encode
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import json
import os
from queue import Empty, Queue
import re
import socket
from threading import Thread, Timer
import time
from urllib.parse import urljoin, urlsplit

from .archive import digest

MiB = 1024 * 1024

API = {
    "apify": ("https://api.apify.com", "APIFY_TOKEN"),
    "firecrawl": ("https://api.firecrawl.dev/v2/scrape", "FIRECRAWL_API_KEY"),
    "outcrawl": ("https://api.outcrawl.ai/v1/scrape", "OUTCRAWL_API_KEY"),
    "specstream": ("https://api.specstream.ai/v1/extract", "SPECSTREAM_API_KEY"),
}


def processor(config):
    settings = config["settings"]
    if config["kind"] == "twitter":
        return settings.get("mode", "apify")
    if config["kind"] == "openbb":
        return "openbb"
    if config["kind"] == "rss" and settings.get("content_extractor") in API:
        return settings["content_extractor"]


class Restricted(ValueError):
    pass


def addresses_for(host, deadline):
    # System resolvers need not honor the HTTPS socket timeout.
    resolved = Queue()

    def lookup():
        try:
            resolved.put([row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)])
        except OSError as exc:
            resolved.put(exc)

    Thread(target=lookup, daemon=True).start()
    try:
        result = resolved.get(timeout=max(0, deadline - time.monotonic()))
    except Empty:
        raise TimeoutError from None
    if isinstance(result, OSError):
        raise result
    return result


def destination(url, hosts, fixture, deadline):
    parts = urlsplit(url)
    host = parts.hostname
    if (parts.scheme != "https" or not host or parts.port not in (443, None)
            or parts.username is not None or host.rstrip(".").endswith(("localhost", ".local"))
            or "%" in host or "\\" in url or any(ord(char) <= 32 for char in url)):
        raise Restricted("unsafe_url")
    if hosts is not None and host not in hosts:
        raise Restricted("host_denied")
    try:
        addresses = [ip_address(host)]
    except ValueError:
        if fixture is not None:
            records = fixture.get("addresses", ["93.184.216.34"])
        else:
            records = addresses_for(host, deadline)
        addresses = list(map(ip_address, records))
    if not addresses or any(
        not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
        or ip.is_link_local or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))
        for ip in addresses
    ):
        raise Restricted("unsafe_url")
    return host, str(addresses[0])


def https(request, host, address, timeout, limit, *, custom_headers=False):
    # Connect to the checked address, retain the hostname for TLS and Host.
    if timeout <= 0 or limit <= 0:
        raise Restricted("timeout" if timeout <= 0 else "size_limit")
    connection = HTTPSConnection(host, timeout=timeout)
    connection._create_connection = lambda *a, **kw: socket.create_connection((address, 443), timeout)
    active = None

    def cancel():
        try:
            if (sock := active or connection.sock) is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    timer = Timer(timeout, cancel)
    timer.start()
    try:
        headers = {k: v for k, v in request["headers"].items()
                   if k in {"user-agent", "accept", "accept-language", "content-type", "authorization",
                            "if-none-match", "if-modified-since"}}
        if custom_headers:
            headers = {k: v for k, v in request["headers"].items()
                       if k.lower() not in {"host", "content-length", "transfer-encoding", "connection"}}
        headers["accept-encoding"] = "identity"
        connection.request(request["method"], request["path"], request["body"].encode(), headers)
        # A Connection: close response detaches the socket from the connection.
        # Keep the live stream available to the deadline callback as well.
        active = connection.sock
        response = connection.getresponse()
        if response.getheader("content-encoding", "identity") != "identity":
            raise Restricted("encoding")
        keys = ("content-type", "content-location", "location", "retry-after", "link", "etag", "last-modified")
        headers = {k: response.getheader(k) for k in keys if response.getheader(k)}
        return response.status, headers, response.read(limit + 1)
    finally:
        timer.cancel()
        connection.close()


class Transport:
    def __init__(self, config, fixtures, source, start, models, mode):
        self.source, self.start, self.models, self.mode = source, start, models, mode
        self.processor = processor(config)
        self.hosts = config.get("allow_hosts")
        self.config = config
        self.responses = iter(fixtures) if fixtures is not None else None
        for key in ("max_bytes", "max_requests", "timeout"):
            if key in config and (type(config[key]) is not int or config[key] < 1):
                raise ValueError(key)
        self.remaining = min(16 * MiB, config.get("max_bytes", 5 * MiB))
        self.timeout = min(100, config.get("timeout", 30))
        self.deadline = time.monotonic() + self.timeout
        self.requests = min(250, config.get("max_requests", 100))
        self.diagnostic = {}
        self.opened = {}        # answers that are here already, by address

    def authorize(self, request, fixture):
        """Price per provider POST. Apify polling and dataset reads are unbilled."""
        provider = self.processor
        endpoint, key_name = API.get(provider, (self.config.get("gateway"), "RADAR_GATEWAY_KEY"))
        if self.config.get("allow_processor") is not True:
            raise Restricted("allow_processor")
        key = "fixture" if fixture is not None else os.getenv(self.config.get("key_env", key_name))
        if not key:
            raise Restricted("missing_key")
        if provider == "apify":
            path = urlsplit(request["url"]).path
            if (not request["url"].startswith(endpoint + "/v2/") or
                    not re.fullmatch(r"/v2/(acts/[\w~-]+/runs|actor-runs/[\w-]+|datasets/[\w-]+/items)", path)):
                raise Restricted("unsafe_url")
            request["path"] = path
        elif request["url"] != endpoint or not provider:
            raise Restricted("unsafe_url")
        elif provider in API:
            body = json.loads(request["body"])
            link = body["urls"][0] if provider == "specstream" else body["url"]
            destination(link, self.hosts, fixture, self.deadline)
        request["headers"]["authorization"] = "Bearer " + key
        if request["method"] != "POST" or (fixture is not None and self.models is None):
            return None
        if self.models is None or not self.config.get("project"):
            raise Restricted("budget")
        amount = self.config.get("price")
        if type(amount) is not int or amount < 0:
            raise Restricted("unpriced")
        reservation = self.models.reserve(
            self.config["project"], self.source, provider=endpoint, stage=provider,
            mode=self.mode, amount=amount,
            request_id=digest([self.mode, self.start, request["url"], request["body"]]))
        if reservation["status"] != "reserved":
            raise Restricted(reservation["status"])
        return reservation["id"]

    def __call__(self, request):
        if request.get("method") == "GET" and request.get("url") in self.opened:
            return self.opened.pop(request["url"])
        try:
            return self.exchange(request)
        except Restricted as exc:
            reason = str(exc)
        except TimeoutError:
            reason = "timeout"
        except (OSError, HTTPException):
            reason = "network"
        except (TypeError, ValueError):
            reason = "unsafe_url"
        self.diagnostic.setdefault("limitation", reason)
        return {"error": reason}

    def exchange(self, request):
        if self.deadline <= time.monotonic():
            raise Restricted("timeout")
        if "validate" in request:
            url = "https://" + request["validate"] + "/"
            fixture = {} if self.responses is not None else None
            return {"addresses": [destination(url, self.hosts, fixture, self.deadline)[1]]}
        self.requests -= 1
        if self.requests < 0:
            raise Restricted("request_limit")
        fixture = None
        if self.responses is not None:
            fixture = next(self.responses, {"status_code": 503})
            self.deadline -= fixture.get("elapsed", 0)
        host, address = destination(request["url"], self.hosts, fixture, self.deadline)
        if time.monotonic() >= self.deadline:
            raise Restricted("timeout")
        reservation = None
        request["headers"].pop("authorization", None)
        if request["method"] == "POST" or self.processor == "apify":
            reservation = self.authorize(request, fixture)
        if fixture is None:
            status, headers, body = https(request, host, address, self.deadline - time.monotonic(),
                                          self.remaining)
        else:
            if any(part not in request["url"] + request["body"] for part in fixture.get("match", [])):
                raise Restricted("fixture_mismatch")
            status = fixture.get("status_code", 200)
            headers = {k.lower(): v for k, v in fixture.get("headers", {}).items()}
            body = (json.dumps(fixture["json"]) if "json" in fixture else fixture.get("text", "")).encode()
        if reservation is not None and 200 <= status < 300:
            self.models.settle(reservation, cost=self.config["price"])
        self.remaining -= len(body)
        if self.remaining < 0:
            raise Restricted("size_limit")
        if time.monotonic() >= self.deadline:
            raise Restricted("timeout")
        if "location" in headers and 300 <= status < 400:
            destination(urljoin(request["url"], headers["location"]), self.hosts, fixture, self.deadline)
        if status >= 400 and "limitation" not in self.diagnostic:
            self.diagnostic.update(http_status=status, limitation=f"http_{status}")
            if "retry-after" in headers:
                self.diagnostic["retry_after"] = headers["retry-after"]
        # Let the durable scheduler honor Retry-After, never sleep inside a worker.
        if status == 429:
            raise Restricted("http_429")
        return {"status_code": status, "headers": headers, "body": b64encode(body).decode()}
