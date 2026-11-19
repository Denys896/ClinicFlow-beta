from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import COOKIE
from .db import get_session
from .models import LoginSession, User
from .permissions import has_permission


def get_current_user(request: Request, session: Session = Depends(get_session)):
    """Never raises: the user, or None for no cookie, unknown token, expired session or deactivated account."""
    request.state.user = None  # default for templates: nobody logged in
    token = request.cookies.get(COOKIE)
    if token is None:
        return None
    login = session.scalar(select(LoginSession).where(
        LoginSession.token == token, LoginSession.expires_at > datetime.now(timezone.utc)))
    if login is None or not login.user.is_active:
        return None
    # templates get a plain copy: an error page is rendered after the session was rolled back and closed
    request.state.user = SimpleNamespace(id=login.user.id, full_name=login.user.full_name, role=login.user.role)
    return login.user


def login_required(user=Depends(get_current_user)) -> User:
    if user is None:
        raise HTTPException(status_code=401, detail="Login required")
    return user


def require_permission(action: str):
    """Runs once at import time and returns the dependency that runs on every request."""
    def check(user: User = Depends(login_required)) -> User:
        if not has_permission(user, action):  # `action` is remembered from the outer call
            raise HTTPException(status_code=403, detail="Forbidden")
        return user
    return check
