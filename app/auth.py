"""Dashboard authentication. scrypt password hashes, HMAC-signed expiring cookies, lockout, role gates.
Passwords never appear in the repo/frontend; accounts are created from environment-provided secrets (see bootstrap.py)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request

from . import clock, db
from . import models
from .models import User, audit

COOKIE = "anc_session"
SESSION_TTL_S = 8 * 3600
MAX_FAILS = 5
LOCK_MIN = 15
ROLES = ("investment_head", "family_rep", "owner", "admin")


def hash_password(pw: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, s, d = stored.split("$")
        dk = hashlib.scrypt(pw.encode(), salt=base64.b64decode(s), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(d))
    except Exception:
        return False


def _sign(secret: str, payload: bytes) -> str:
    return base64.urlsafe_b64encode(hmac.new(secret.encode(), payload, hashlib.sha256).digest()).decode().rstrip("=")


def make_token(secret: str, user: User, now: float | None = None) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"u": user.id, "r": user.role, "exp": int((now or time.time()) + SESSION_TTL_S)}).encode()).decode().rstrip("=")
    return body + "." + _sign(secret, body.encode())


def read_token(secret: str, token: str | None, now: float | None = None) -> dict | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(secret, body.encode())):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        return None
    return data if data.get("exp", 0) > (now or time.time()) else None


def login(s, username: str, password: str, now: datetime) -> User | None:
    from sqlalchemy import select
    u = s.scalars(select(User).where(User.username == username.strip().lower())).first()
    dummy = "scrypt$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    if u is None:
        verify_password(password, dummy)                    # equalise timing
        return None
    if u.locked_until and u.locked_until > now:
        return None
    if verify_password(password, u.password_hash):
        u.failed_logins, u.locked_until = 0, None
        audit(s, "login.ok", {"user": u.username}, actor=u.username)
        return u
    u.failed_logins += 1
    if u.failed_logins >= MAX_FAILS:
        u.locked_until = now + timedelta(minutes=LOCK_MIN)
        u.failed_logins = 0
        audit(s, "login.locked", {"user": u.username}, actor=u.username)
    else:
        audit(s, "login.failed", {"user": u.username}, actor="anonymous")
    return None


def _guest(request: Request) -> User | None:
    """OPEN-ACCESS MODE (DASHBOARD_ACCESS=open): read-only, no passwords. The visitor picks a view via the x-anchorline-view header.
    This is a deliberate owner decision and weakens role/family separation: anyone with the link can open any view. It can NEVER
    yield the admin role, and no write endpoint accepts a guest."""
    if getattr(request.app.state.settings, "dashboard_access", "login") != "open":
        return None
    v = (request.headers.get("x-anchorline-view") or "owner").strip()
    if v == "investment_head":
        return User(id="guest", username="guest", display_name="Open view: Investment Head", role="investment_head", family_id=None, password_hash="")
    if v.startswith("family:"):
        fam = v.split(":", 1)[1][:32]
        with db.session_scope() as s:
            f = s.get(models.Family, fam)
            if f is not None:
                return User(id="guest", username="guest", display_name=f"Open view: {f.name}", role="family_rep", family_id=f.id, password_hash="")
    return User(id="guest", username="guest", display_name="Open view: Owner", role="owner", family_id=None, password_hash="")


def current_user(request: Request) -> User:
    secret = request.app.state.settings.session_secret
    data = read_token(secret, request.cookies.get(COOKIE))
    if data:
        with db.session_scope() as s:
            u = s.get(User, data["u"])
            if u is not None:
                s.expunge(u)
                return u
    g = _guest(request)
    if g is not None:
        return g
    raise HTTPException(401, "not signed in")


def require(*roles: str):
    def dep(u: User = Depends(current_user)) -> User:
        if u.role not in roles:
            raise HTTPException(403, "your role cannot view this")
        return u
    return dep
