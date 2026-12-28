"""Single request process. Inputs and outputs are JSON over stdio."""
import asyncio
import contextlib
import importlib
import io
import json
import logging
from pathlib import Path
import sys


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
        raise PermissionError("offline")


def main():
    request = json.load(sys.stdin)
    operation = request["operation"]
    if request["schema"] != 1 or not operation.isidentifier() or operation.startswith("_"):
        raise ValueError("protocol")
    sys.addaudithook(offline)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    logging.disable(logging.CRITICAL)
    with contextlib.redirect_stdout(io.StringIO()):
        import src
        worker = importlib.import_module("radar.workers." + operation)
        result = asyncio.run(worker.run(request["fields"]))
    json.dump({"schema": 1, "version": src.__version__, "result": result}, sys.stdout)


if __name__ == "__main__":
    main()
