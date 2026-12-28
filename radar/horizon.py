"""Only the worker process imports Horizon. No credentials enter fixture runs."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .archive import utc

ROOT = Path(__file__).resolve().parents[1]
PIN = json.loads((ROOT / "docs/research/upstream.json").read_text())["horizon"]
BUILDS = Path(os.environ.get("RADAR_HORIZON_ROOT", ROOT / ".local/horizon")).resolve()
BUILD = BUILDS / PIN["commit"]
PYTHON = BUILD / ".venv/bin/python"
WORKER = Path(__file__).with_name("horizon_worker.py")


def verify_build():
    if not PYTHON.is_file() or not (BUILD / ".venv/radar-build.json").is_file():
        raise RuntimeError("Сначала выполните python3 scripts/build_horizon.py")
    build = json.loads((BUILD / ".venv/radar-build.json").read_text())
    lock = hashlib.sha256((BUILD / "uv.lock").read_bytes()).hexdigest()
    if build["commit"] != PIN["commit"] or build["tag"] != PIN["tag"] or build["lock"] != lock:
        raise RuntimeError("Сборка Horizon не соответствует закреплённой версии")
    return build


def call(operation, **fields):
    build = verify_build()
    request = {"schema": 1, "operation": operation, "fields": fields}
    with tempfile.TemporaryDirectory() as folder:
        result = subprocess.run(
            [str(PYTHON), "-I", "-B", str(WORKER)], cwd=folder, env={"HOME": folder},
            input=json.dumps(request), capture_output=True, encoding="utf-8", timeout=120)
    if result.returncode:
        # Upstream exceptions and diagnostics can include private content.
        raise RuntimeError("Ошибка изолированного процесса Horizon")
    try:
        response = json.loads(result.stdout)
        if response["schema"] == 1 and response["version"] == build["tag"].removeprefix("v"):
            return response["result"]
    except (ValueError, KeyError, TypeError):
        pass
    raise RuntimeError("Несовместимый ответ Horizon")


def rss_packet(*, source, run, url, start, end, body, **options):
    start, end = utc(start), utc(end)
    result = call("rss", url=url, start=start, end=end, body=body, **options)
    return {
        "schema": 1, "source": source, "run": run, "mode": "live",
        "start": start, "end": end, "observed_at": end, "next_cursor": end,
        "adapter_revision": f"horizon:{PIN['commit']}:rss:1",
        **result,
    }


def groups(observations):
    """Trace Horizon merge candidates only. Event identity is decided separately."""
    return call("groups", observations=observations)
