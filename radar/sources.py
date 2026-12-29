"""One pre-merge Horizon target and one UTC window per archive packet."""
import os
import subprocess

from .archive import utc
from .horizon import call, job, selected
from .source_transport import API, Transport, processor


def restriction(config, offline, models):
    for key in ("allow_collect", "allow_store"):
        if config.get(key) is not True:
            return key
    kind = config["kind"]
    if kind == "ossinsight":
        return "retired_ossinsight"
    name = processor(config)
    settings = config["settings"]
    if name == "playwright" and (settings.get("keywords") or settings.get("fetch_reply_text")):
        return "requires_apify"
    if name and kind != "rss" and config.get("allow_processor") is not True:
        return "allow_processor"
    if not offline:
        if config.get("allow_network") is not True:
            return "allow_network"
        if not isinstance(config.get("allow_hosts"), list) or not config["allow_hosts"]:
            return "allow_hosts"
        if name and kind != "rss":
            if name in {"playwright", "openbb"} and not config.get("gateway"):
                return "missing_session" if name == "playwright" else "missing_openbb"
            _, key = API.get(name, (None, "RADAR_GATEWAY_KEY"))
            if not os.getenv(config.get("key_env", key)):
                return "missing_key"
            if models is None or not config.get("project"):
                return "budget"
            if type(config.get("price")) is not int:
                return "unpriced"


@job()
def collect(*, source, run, start, end, config, fixtures=None, models=None, mode="live", opened=None):
    start, end = utc(start), utc(end)
    packet = {
        "schema": 1, "source": source, "run": run, "mode": mode,
        "start": start, "end": end, "observed_at": end, "next_cursor": end,
        "adapter_revision": f"horizon:{selected()['commit']}:sources:1",
        "access": "fixture" if fixtures is not None else "network",
    }
    try:
        if reason := restriction(config, fixtures is not None, models):
            return {**packet, "items": [], "status": "blocked", "limitation": reason}
        broker = Transport(config, fixtures, source, start, models, mode)
        broker.opened = opened or {}
        result = call("sources", start=start, end=end, config=config, broker=broker)
    except (TimeoutError, subprocess.TimeoutExpired):
        return {**packet, "items": [], "status": "failure", "limitation": "timeout"}
    except (KeyError, ValueError, TypeError):
        return {**packet, "items": [], "status": "blocked", "limitation": "invalid_source"}
    if broker.diagnostic:
        result.update(broker.diagnostic)
        if result["items"]:
            result["status"] = "partial_failure"
        elif result.get("http_status") in {401, 403, 429}:
            result["status"] = "blocked"
        else:
            result["status"] = "failure"
    return {**packet, **result}


def fetch(job, options, *, archive=None):
    models = None
    if options.get("fixtures") is None and archive is not None and processor(options["config"]):
        from .models import Models
        models = Models(archive)
    return collect(source=job.source, run=job.run, start=job.start, end=job.end, mode=job.mode,
                   models=models, **options)
