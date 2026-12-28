"""The worker cannot open sockets. One trusted destination per broker."""
import json
import time
from urllib.parse import urlsplit

from .source_transport import destination, https


class Broker:
    def __init__(self, route, receiver, authorize):
        self.route, self.receiver, self.authorize = route, receiver, authorize
        self.deadline = time.monotonic() + 105

    def __call__(self, request):
        try:
            self.authorize()
            if self.route.kind == "email":
                from .output_mail import smtp
                if request["method"] != "SMTP":
                    raise PermissionError
                return self.receiver(request) if self.receiver is not None else smtp(self.route, request)
            return self.http(request)
        except (PermissionError, ValueError):
            return {"error": "denied"}
        except Exception:
            return {"error": "unknown"}

    def http(self, request):
        parts = urlsplit(request["url"])
        if self.route.kind == "wechat":
            if (parts.netloc != "ilinkai.weixin.qq.com" or request["method"] != "POST"
                    or parts.path not in ("/ilink/bot/getupdates", "/ilink/bot/sendmessage")):
                raise PermissionError
            if (parts.path.endswith("/sendmessage")
                    and json.loads(request["body"])["msg"]["to_user_id"] != self.route.address):
                raise PermissionError
            if self.receiver is None:
                request["headers"]["authorization"] = "Bearer " + self.token
        elif parts.netloc != urlsplit(self.route.address).netloc or parts.fragment:
            raise PermissionError
        host, ip = destination(request["url"], None, {} if self.receiver is not None else None, self.deadline)
        if self.receiver is not None:
            return self.receiver(request)
        request["path"] = parts.path or "/"
        if parts.query:
            request["path"] += "?" + parts.query
        status, headers, body = https(request, host, ip, min(15, self.deadline - time.monotonic()),
                                      256000, custom_headers=True)
        if len(body) > 256000:
            return {"error": "unknown"}
        return dict(status=status, headers=headers, body=body.decode())

    def send(self, **fields):
        from .horizon import call
        values = dict(kind=self.route.kind, address=self.route.address, settings=self.route.settings)
        if self.route.kind != "wechat":
            return call("outputs", broker=self, **values, **fields)

        from pathlib import Path
        import fcntl
        from .output_files import write

        options = dict(self.route.settings)
        path = Path(options.pop("session"))
        if not path.is_file():
            return dict(status="skipped", reason="login")
        with path.open() as session:
            fcntl.flock(session, fcntl.LOCK_EX)
            state = json.loads(path.read_text())
            self.token = state.pop("bot_token", None)
            if not self.token:
                return dict(status="skipped", reason="login")
            if state.get("user_id") and state["user_id"] != self.route.address:
                return dict(status="skipped", reason="wrong_user")
            state.update(user_id=self.route.address, bot_token="broker")
            values.update(settings=options, session=state)
            result = call("outputs", broker=self, **values, **fields)
            updated = result.pop("session", None)
            if updated:
                updated["bot_token"] = self.token
                write(path, json.dumps(updated))
            return result
