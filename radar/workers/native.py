"""Supply only synthetic HTTP and DNS responses to an installed console script."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import importlib.util
import json
import shutil
from pathlib import Path
import runpy
import socket
import sys



def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
        raise PermissionError("offline")


def answer(system):
    if "deduplication" in system:
        return dict(duplicates=[])
    if "# Tool planning" in system:
        return dict(tool_requests=[])
    if "# Block contract" in system:
        blocks = [line.split(chr(96))[1] for line in system.splitlines()
                  if line.startswith("- `") and line.endswith(" required")]
        return dict(title="Atlas", blocks=[dict(id=b, title=b, content="Atlas") for b in blocks])
    return dict(score=8, reason="Demo", summary="Atlas", tags=["Test"])


async def send(self, request, **kwargs):
    host = request.url.host
    if host == "feed.invalid" and Path("control.xml").is_file():
        return httpx.Response(200, request=request, headers={"Content-Type": "application/rss+xml"},
                              text=Path("control.xml").read_text())
    if host == "feed.invalid":
        now = datetime.now(timezone.utc)
        items = "".join(
            f"<item><title>Atlas {i}</title><link>https://example.org/{i}</link>"
            f"<description>Demo {i}</description><pubDate>{format_datetime(now - timedelta(hours=i))}</pubDate></item>"
            for i in (1, 2, 8))
        return httpx.Response(200, request=request, headers={"Content-Type": "application/rss+xml"},
                              text=f'<rss version="2.0"><channel>{items}</channel></rss>')
    if host == "model.invalid":
        if Path("control.xml").is_file():
            with Path("requests").open("a") as out:
                print("model", file=out)
        system = json.loads(request.content)["messages"][0]["content"]
        message = dict(role="assistant", content=json.dumps(answer(system)))
        data = dict(id="fixture", object="chat.completion", created=1, model="demo",
                    choices=[dict(index=0, finish_reason="stop", message=message)],
                    usage=dict(prompt_tokens=5, completion_tokens=2, total_tokens=7))
    elif host == "ilinkai.weixin.qq.com" and request.url.path.endswith("/getupdates"):
        data = dict(msgs=[dict(from_user_id="reader", context_token="fixture")])
    elif host == "hook.invalid" or (host == "ilinkai.weixin.qq.com" and request.url.path.endswith("/sendmessage")):
        with Path("recipients").open("a") as out:
            print(host, file=out)
        data = {"ret": 0}
    else:
        raise PermissionError("unknown fixture")
    return httpx.Response(200, request=request, json=data)


if __name__ == "__main__":
    import httpx

    sys.addaudithook(offline)
    socket.getaddrinfo = lambda host, port, **kwargs: [(2, 1, 6, "", ("8.8.8.8", port))]
    httpx.AsyncClient.send = send
    sys.argv.pop(0)
    if Path(sys.argv[0]).name == "horizon-mcp":
        # Horizon stores runs beside its package. Keep even those in this scratch area.
        package = Path(importlib.util.find_spec("src").origin).parent
        shutil.copytree(package, "src", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(Path.cwd()))
    if Path("control.xml").is_file():
        import src.orchestrator

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromisoformat(Path("control.at").read_text()).astimezone(tz)

        src.orchestrator.datetime = Clock
    runpy.run_path(sys.argv[0], run_name="__main__")
