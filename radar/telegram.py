"""One Telegram Bot API attempt. No redirects, SDK retries or URL logging."""
from http.client import HTTPSConnection, HTTPException
import json
import re
import time

from .delivery import Later, Rejected


def connect():
    return HTTPSConnection("api.telegram.org", timeout=25)


METHODS = ("getUpdates", "sendMessage", "answerCallbackQuery", "editMessageReplyMarkup", "editMessageText")


class Telegram:
    def __init__(self, token, *, connection=connect):
        if not re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]+", token):
            raise ValueError("Проверьте токен Telegram")
        self._token = token
        self.connection = connection
        self.retry_at = 0

    def __call__(self, method, payload):
        if method not in METHODS:
            raise ValueError("Недопустимый метод")
        if time.monotonic() < self.retry_at:
            raise Later
        conn = self.connection()
        try:
            conn.connect()
        except OSError:
            conn.close()
            raise Later from None
        try:
            conn.request("POST", f"/bot{self._token}/{method}", json.dumps(payload).encode(),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            data = json.loads(response.read())
            if response.status == 200 and data.get("ok") is True:
                return data["result"]
            if response.status < 500 and data.get("ok") is False:
                if response.status == 429:
                    self.retry_at = time.monotonic()+max(1, int(data.get("parameters", {}).get("retry_after", 1)))
                    raise Later
                raise Rejected(str(data.get("description", ""))[:200])
        except (HTTPException, OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        finally:
            conn.close()
        raise OSError("Нет подтверждения Telegram")
