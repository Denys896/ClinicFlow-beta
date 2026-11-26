"""Sending email, behind one function.

MAIL_BACKEND names the place a message goes to. Today there is one, "outbox": the message is kept in memory and shown
at /dev/outbox, so the whole flow works in a demo and in the tests without a mail server.

To send real email later, write a function with the same three arguments (for example one that talks to an SMTP
server or a mail service), add it to BACKENDS and set MAIL_BACKEND to its name. Nothing else in the app changes."""
import logging
from collections import deque
from datetime import datetime, timezone

from . import config

log = logging.getLogger("clinicflow.mail")
outbox: deque = deque(maxlen=50)  # newest first


def to_outbox(to: str, subject: str, body: str) -> None:
    outbox.appendleft({"to": to, "subject": subject, "body": body, "sent_at": datetime.now(timezone.utc)})
    log.info("Email to %s: %s", to, subject)


BACKENDS = {"outbox": to_outbox}


def check_backend(name: str) -> None:
    if name not in BACKENDS:
        raise RuntimeError(f"MAIL_BACKEND must be one of {sorted(BACKENDS)}, not {name!r}")


BACKEND = config.MAIL_BACKEND
check_backend(BACKEND)  # a typo in the setting stops the app at start, not at the first email


def send_email(to: str, subject: str, body: str) -> None:
    """Never raises: a backend that fails must not turn a request into an error page."""
    try:
        BACKENDS[BACKEND](to, subject, body)
    except Exception:  # any backend, any failure: log it and carry on
        log.exception("Could not send an email to %s", to)
