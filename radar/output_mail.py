"""One IMAP mailbox, one allowed reader. Mail credentials stay in the parent."""
from contextlib import contextmanager
from email import message_from_bytes
from email.policy import default
from email.utils import parseaddr
import imaplib
import os
import re
import smtplib
import ssl


def password(settings):
    return os.environ[settings.get("password_env", "EMAIL_PASSWORD")]


def mailbox(route, access, project, recipient):
    from .archive import digest
    if not re.fullmatch(r"[a-zA-Z0-9._+%-]+@[a-zA-Z0-9.-]+", route.address):
        raise ValueError("Укажите один почтовый адрес")
    return project, digest(route.settings["email_address"]), recipient, access


@contextmanager
def inbox(route, receiver):
    if receiver is not None:
        yield receiver({"method": "IMAP", "reader": route.address})["messages"]
        return
    config = route.settings
    with imaplib.IMAP4_SSL(config["imap_server"], config.get("imap_port", 993),
                           ssl_context=ssl.create_default_context(), timeout=12) as client:
        client.login(config["email_address"], password(config))
        if client.select("INBOX")[0] != "OK":
            raise OSError("INBOX")
        status, matches = client.uid("search", None, "UNSEEN", "FROM", f'"{route.address}"')
        if status != "OK" or len(matches[0].split()) > 100:
            raise OSError("IMAP")
        ids = matches[0].split()
        commands = {config.get("subscribe_keyword", "SUBSCRIBE").upper(),
                    config.get("unsubscribe_keyword", "UNSUBSCRIBE").upper()}
        messages, accepted = [], []
        for uid in ids:
            status, data = client.uid("fetch", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            if status != "OK" or not data or not isinstance(data[0], tuple):
                raise OSError("IMAP")
            headers = message_from_bytes(data[0][1], policy=default)
            if (parseaddr(headers.get("From", ""))[1].casefold() == route.address.casefold()
                    and str(headers.get("Subject", "")).strip().upper() in commands):
                messages.append(data[0][1].decode("utf-8", "replace"))
                accepted.append(uid)
        yield messages
        # A crash before the durable subscriber update must leave requests unread.
        if accepted:
            client.uid("store", b",".join(accepted), "+FLAGS.SILENT", r"(\Seen)")


def smtp(route, request):
    options = route.settings
    port = options.get("smtp_port", 465)
    host = options["smtp_server"]
    context = ssl.create_default_context()
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, context=context, timeout=15)
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    with server:
        if port != 465:
            server.starttls(context=context)
        sender = options["email_address"]
        server.login(options.get("smtp_username") or sender, password(options))
        server.sendmail(sender, [route.address], request["body"])
    return {"status": "sent"}
