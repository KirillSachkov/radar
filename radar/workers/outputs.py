"""Horizon output stages on a prepared edition. All I/O stays offline."""
import json
import os
import socket

import httpx
from src.ai.summarizer import DailySummarizer
from src.models import ContentItem, WebhookConfig
from src.services import feishu, webhook, wechat
from src.services.pages import save_pages_post
from src.storage.manager import StorageManager
from src.services.wechat import split_text_chunks


class Channel:
    def __init__(self, sock, stream):
        self.sock, self.stream = sock, stream

    def ask(self, **request):
        self.sock.sendall((json.dumps(request) + "\n").encode())
        return json.loads(self.stream.readline())

    async def http(self, client, method, url, **options):
        request = httpx.Request(method, url, **options)
        reply = self.ask(method=method, url=url, headers=dict(request.headers), body=request.read().decode())
        if "error" in reply:
            raise httpx.TimeoutException(reply["error"])
        return httpx.Response(reply["status"], headers=reply.get("headers"), text=reply.get("body", ""))


class Prepared(DailySummarizer):
    def __init__(self, request):
        super().__init__()
        self.overview = request["overview"]
        self.cards = {j["id"]: j["card"] for j in request["jobs"]}

    def generate_webhook_overview(self, *args, **kwargs):
        return self.overview

    def generate_webhook_item(self, item, **kwargs):
        return self.cards[item.id]


class Notifier(webhook.WebhookNotifier):
    """Horizon dispatch and rate limits, with split Discord text and failure receipts."""
    def build_daily_summary_messages(self, *args, **kwargs):
        messages = super().build_daily_summary_messages(*args, **kwargs)
        if self.config.platform == "discord" and self.config.request_body == {"content": "#{summary}"}:
            return [dict(m, summary=part) for m in messages
                    for part in split_text_chunks(m["summary"], 2000)]
        return messages

    async def notify(self, *args, **kwargs):
        self.last = await super().notify(*args, **kwargs)
        return self.last


DEFAULT_BODIES = {
    "slack": {"text": "#{summary}"},
    "discord": {"content": "#{summary}"},
    "feishu": feishu.TEXT_CARD_TEMPLATE,
    "lark": feishu.TEXT_CARD_TEMPLATE,
    "dingtalk": {"msgtype": "markdown", "markdown": {"title": "Horizon #{date}", "text": "Horizon\n#{summary}"}},
}


async def send_hook(request, channel):
    os.environ["RADAR_OUTPUT"] = request["address"]
    options = request["settings"]
    if request["kind"] in DEFAULT_BODIES:
        options.setdefault("request_body", DEFAULT_BODIES[request["kind"]])
    config = WebhookConfig(**options, platform=request["kind"], enabled=True,
                           url_env="RADAR_OUTPUT")
    webhook.safe_request = channel.http
    notifier = Notifier(config)
    lang = request["lang"]
    items = [ContentItem(id=j["id"], title=j["artifact"]["title"], url=j["url"], source_type="rss",
                         published_at=request["date"] + "T00:00:00Z",
                         processing=dict(classification=dict(profile=j["profile"], method="source_override"),
                                         analysis=dict(score=j["score"], reason="", summary=""),
                                         artifacts={lang: j["artifact"]})) for j in request["jobs"]]
    if request["failure"]:
        if config.languages and lang not in config.languages:
            return dict(status="skipped")
        await notifier.send_failure(request["date"], "Radar")
        results = [notifier.last]
    else:
        results = await notifier.send_daily_summary(request["summary"], items, len(items), request["date"],
                                                    lang, Prepared(request))
    sent = sum(r.sent for r in results)
    if not results:
        status = "skipped"
    elif sent == len(results):
        status = "sent"
    elif any(r.status.value in ("network_failure", "internal_failure") for r in results):
        status = "unknown"
    else:
        status = "partial" if sent else "failed"
    return dict(status=status, sent=sent, messages=[r.status.value for r in results])


async def send_wechat(request, storage, channel):
    from dataclasses import asdict
    from src.models import WeChatConfig
    wechat.safe_request = channel.http
    config = WeChatConfig(**request["settings"], enabled=True)
    lang = request["lang"]
    if config.languages and lang not in config.languages:
        return dict(status="skipped", reason="language")
    path = storage.data_dir / wechat.SESSION_FILE
    path.write_text(json.dumps(request["session"]))
    notifier = wechat.WeChatNotifier(config, storage)
    try:
        await notifier.refresh_context()
    except (wechat.ILinkError, httpx.HTTPError):
        return dict(status="skipped", reason="context_unavailable")
    session = notifier.session
    if not session.ready:
        return dict(status="skipped", reason="first_message", session=asdict(session))
    summary = "Radar – ошибка выпуска " + request["date"] if request["failure"] else request["summary"]
    chunks = wechat.plan_chunks(summary, config.chunk_size, lang, session.remaining_budget)
    if len(chunks) > session.remaining_budget:
        return dict(status="skipped", reason="budget", session=asdict(session))
    result = await notifier.send_daily_summary(summary, lang)
    if result.sent:
        status = "sent"
    elif result.status.value == "platform_failure":
        status = "partial" if result.chunks_sent else "failed"
    else:
        status = "unknown"
    reason = "budget" if not result.sent and not session.remaining_budget else result.status.value
    return dict(status=status, reason=reason, sent=result.chunks_sent, session=asdict(session))


async def run(request):
    storage = StorageManager()
    date = request["date"]
    if request["kind"] == "archive":
        files = {}
        for lang, text in request["markdown"].items():
            files[lang] = dict(markdown=storage.save_daily_summary(date, text, lang).read_text())
            if request["site"]:
                files[lang]["post"] = save_pages_post(text, date, lang).read_text()
        return files
    if request["kind"] == "email":
        from .output_mail import send_mail
        if "messages" in request:
            return send_mail(request, storage, None)
    with socket.socket(fileno=request["channel"]) as sock, sock.makefile("rb") as stream:
        if request["kind"] == "email":
            return send_mail(request, storage, Channel(sock, stream))
        if request["kind"] == "wechat":
            return await send_wechat(request, storage, Channel(sock, stream))
        return await send_hook(request, Channel(sock, stream))
