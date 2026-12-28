"""Only the worker process imports Horizon. No credentials enter fixture runs."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import tempfile

from .archive import utc
from .updates import inspect_source

ROOT = Path(__file__).resolve().parents[1]
PIN = json.loads((ROOT / "radar/horizon.json").read_text())
BUILDS = Path(os.environ.get("RADAR_HORIZON_ROOT", ROOT / ".local/horizon")).resolve()
BUILD = BUILDS / PIN["commit"]
PYTHON = BUILD / ".venv/bin/python"
WORKER = Path(__file__).with_name("horizon_worker.py")


_current = ContextVar("horizon_release", default=None)


def selected():
    if pin := _current.get():
        return pin
    try:
        return json.loads((BUILDS / "active.json").read_text())["active"]
    except FileNotFoundError:
        return PIN


@contextmanager
def job():
    """Bind all nested calls and provenance to a single immutable installation."""
    token = _current.set(selected())
    try:
        yield
    finally:
        _current.reset(token)


def verify_build(pin=PIN):
    root = BUILDS / pin["commit"]
    manifest = root / ".venv/radar-build.json"
    if not (root / ".venv/bin/python").is_file() or not manifest.is_file():
        raise RuntimeError("Сначала выполните python3 scripts/build_horizon.py")
    build = json.loads(manifest.read_text())
    inspect_source(root, pin)
    if any(build[key] != pin[key] for key in ("commit", "tag", "lock")):
        raise RuntimeError("Сборка Horizon не соответствует закреплённой версии")
    return build


def _exchange(command, request, broker, **kwargs):
    """Keep sockets, keys and budget reservations in the parent, never in Horizon."""
    deadline = time.monotonic() + 120
    parent, child = socket.socketpair()
    with parent, child, tempfile.TemporaryFile(mode="w+") as output:
        request["fields"]["channel"] = child.fileno()
        with subprocess.Popen(command, pass_fds=(child.fileno(),), stdin=subprocess.PIPE,
                              stdout=output, stderr=subprocess.DEVNULL, **kwargs) as process:
            child.close()
            try:
                process.stdin.write(json.dumps(request))
                process.stdin.close()
                with parent.makefile("rb") as stream:
                    while True:
                        parent.settimeout(max(0.001, deadline - time.monotonic()))
                        line = stream.readline(1024 * 1024)
                        if not line:
                            break
                        reply = broker(json.loads(line))
                        parent.sendall((json.dumps(reply) + "\n").encode())
                process.wait(timeout=max(0.001, deadline - time.monotonic()))
            finally:
                if process.poll() is None:
                    process.kill()
            output.seek(0)
            return subprocess.CompletedProcess(command, process.returncode, output.read())


def call(operation, *, broker=None, **fields):
    build = verify_build(selected())
    request = {"schema": 1, "operation": operation, "fields": fields}
    with tempfile.TemporaryDirectory() as folder:
        command = [str(BUILDS / build["commit"] / ".venv/bin/python"), "-I", "-B", str(WORKER)]
        kwargs = dict(cwd=folder, env={"HOME": folder}, encoding="utf-8")
        if broker is None:
            result = subprocess.run(command, input=json.dumps(request), capture_output=True,
                                    timeout=120, **kwargs)
        else:
            result = _exchange(command, request, broker, **kwargs)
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


@job()
def rss_packet(*, source, run, url, start, end, body, **options):
    start, end = utc(start), utc(end)
    result = call("rss", url=url, start=start, end=end, body=body, **options)
    return {
        "schema": 1, "source": source, "run": run, "mode": "live",
        "start": start, "end": end, "observed_at": end, "next_cursor": end,
        "adapter_revision": f"horizon:{selected()['commit']}:rss:1",
        **result,
    }


def groups(observations):
    """Trace Horizon merge candidates only. Event identity is decided separately."""
    return call("groups", observations=observations)
