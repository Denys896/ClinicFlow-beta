"""Slowing down the guessing of passwords and claim codes.

Failed tries are rows in `login_attempts`. Before a password or a code is checked, the tries of the last few minutes
are counted: too many from one address for one email, or from one address in total, and the answer is 429 without
checking anything. The limit is per address AND email (not per email alone), so a stranger cannot lock a patient out
of their own account by failing on purpose. Blocked requests are not counted, so the table stays small, and rows older
than the window are deleted whenever a new failure is written.

The address is the one the server sees (`request.client`). Behind a reverse proxy, start uvicorn with
`--proxy-headers --forwarded-allow-ips=<the proxy>` so that it is the visitor's address and not the proxy's; the
X-Forwarded-For header is never read here, because anybody can send it."""
from datetime import datetime, timedelta, timezone
from math import ceil

from fastapi import Request
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .config import LOGIN_MAX_FAILURES, LOGIN_MAX_FAILURES_PER_IP, LOGIN_WINDOW_MINUTES
from .models import LoginAttempt

WINDOW = timedelta(minutes=LOGIN_WINDOW_MINUTES)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def wait_minutes(session: Session, kind: str, ip: str, email: str) -> int:
    """0 when a try is allowed, otherwise the minutes until the oldest counted failure has expired."""
    waits = []
    for limit, same_email in ((LOGIN_MAX_FAILURES, True), (LOGIN_MAX_FAILURES_PER_IP, False)):
        query = select(func.count(), func.min(LoginAttempt.created_at)).where(
            LoginAttempt.kind == kind, LoginAttempt.ip == ip, LoginAttempt.created_at > func.now() - WINDOW)
        if same_email:
            query = query.where(LoginAttempt.email == email)
        count, oldest = session.execute(query).one()
        if count >= limit:
            waits.append(oldest + WINDOW - datetime.now(timezone.utc))
    return max(1, ceil(max(waits).total_seconds() / 60)) if waits else 0


def record_failure(session: Session, kind: str, ip: str, email: str) -> None:
    session.execute(delete(LoginAttempt).where(LoginAttempt.created_at < func.now() - WINDOW))
    session.add(LoginAttempt(kind=kind, ip=ip[:45], email=email[:255]))


def clear_failures(session: Session, kind: str, ip: str, email: str) -> None:
    """A correct try forgets the failures of that address and email."""
    session.execute(delete(LoginAttempt).where(
        LoginAttempt.kind == kind, LoginAttempt.ip == ip, LoginAttempt.email == email[:255]))
