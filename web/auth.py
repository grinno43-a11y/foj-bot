"""
web/auth.py
Signed-cookie sessions for FOJ's Forge.

The bot mints one-time login codes (/login). The website verifies a code,
resolves the user's current Telegram role, and signs a session cookie. The
cookie holds {user_id, role}; it is signed with itsdangerous and expires.
Role is resolved from the access store on every request so a revocation
takes effect immediately (we never trust a cached role past the session).
"""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Optional

from itsdangerous import BadSignature, URLSafeTimedSerializer

import strategy.config as cfg
from bot.services.access_control import role_for_user

SESSION_COOKIE = "foj_forge_session"
SESSION_TTL = timedelta(days=7)


def _serializer() -> URLSafeTimedSerializer:
    secret = cfg.WEB_SESSION_SECRET or "dev-insecure-web-secret"
    return URLSafeTimedSerializer(secret, salt="foj-forge-session")


def create_session_token(user_id: int) -> str:
    """Sign a session for the user. Role is resolved at request time."""
    return _serializer().dumps({"uid": int(user_id)})


def read_session_token(token: str) -> Optional[int]:
    """Return the user_id from a valid, unexpired session token, else None."""
    if not token:
        return None
    try:
        data = _serializer().loads(token, max_age=int(SESSION_TTL.total_seconds()))
    except BadSignature:
        return None
    except Exception:
        return None
    try:
        return int(data.get("uid"))
    except (TypeError, ValueError, AttributeError):
        return None


def current_role(user_id: int) -> str:
    """Live role check so revocations take effect immediately."""
    return role_for_user(user_id)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)
