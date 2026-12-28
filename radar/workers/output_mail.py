"""Run Horizon's actual command parser and MIME renderer against the broker."""
from contextlib import nullcontext
from unittest.mock import patch

from src.models import EmailConfig
from src.services.email import EmailManager


class Headers:
    """Expose the operator-selected header batch as IMAP sequence numbers."""
    def __init__(self, messages):
        self.messages = messages

    def login(self, *args):
        return "OK", []

    select = close = logout = login

    def search(self, *args):
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.messages)))]

    def fetch(self, number, fields):
        return "OK", [(number, self.messages[int(number) - 1].encode())]


class Mail(EmailManager):
    def _send_reply(self, *args):
        # A subscription command is never permission to contact a new sender.
        pass

    def _open_smtp(self):
        return nullcontext(self)

    def login(self, *args):
        pass

    def send_message(self, message):
        if message["To"] != self.address:
            raise PermissionError
        self.result = self.channel.ask(method="SMTP", body=message.as_string())
        if self.result.get("status") != "sent":
            raise OSError


def send_mail(request, storage, channel):
    mail = Mail(EmailConfig(**request["settings"], enabled=True))
    mail.address = request["address"]
    if "messages" in request:
        if request["subscribed"]:
            storage.add_subscriber(mail.address)
        with patch("imaplib.IMAP4_SSL", return_value=Headers(request["messages"])):
            mail.check_subscriptions(storage)
        return mail.address.casefold() in {s.casefold() for s in storage.load_subscribers()}
    mail.channel = channel
    mail.result = {}
    subject = f"Horizon Summary ({request['lang'].upper()}) - {request['date']}"
    sent = mail.send_daily_summary(request["summary"], subject, [mail.address], request["lang"])
    return dict(status="sent" if sent else "unknown" if mail.result else "failed", sent=sent)
