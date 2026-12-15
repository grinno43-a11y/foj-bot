"""Persistent customer access and subscription state for FOJ.

The application code remains private and runs on the operator's host. Telegram
users receive subscriber access; only configured owner/admin IDs can change
shared bot configuration. A payment provider webhook can call
`grant_subscription` after verifying a successful payment.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os

DB_PATH = Path(os.getenv("FOJ_DB_PATH", "data/foj_state.sqlite3"))
_LOCK = threading.RLock()
_CONN = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS customer_access (
    telegram_user_id INTEGER PRIMARY KEY,
    role TEXT NOT NULL DEFAULT 'subscriber',
    subscription_status TEXT NOT NULL DEFAULT 'inactive',
    plan TEXT NOT NULL DEFAULT 'monthly',
    paid_until TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_customer_access_status
ON customer_access(subscription_status, paid_until);
CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    target_user_id INTEGER,
    details TEXT,
    success INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_admin_audit_created
ON admin_audit(created_at DESC);
CREATE TABLE IF NOT EXISTS login_codes (
    code TEXT PRIMARY KEY,
    telegram_user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_codes_user
ON login_codes(telegram_user_id, expires_at);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _connection():
    global _CONN
    with _LOCK:
        if _CONN is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _CONN = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30)
            _CONN.row_factory = sqlite3.Row
            _CONN.execute("PRAGMA journal_mode=WAL")
            _CONN.execute("PRAGMA synchronous=NORMAL")
            _CONN.executescript(_SCHEMA)
            _CONN.commit()
        return _CONN


def get_access(user_id: int) -> dict | None:
    conn = _connection()
    with _LOCK:
        row = conn.execute(
            "SELECT * FROM customer_access WHERE telegram_user_id=?",
            (int(user_id),),
        ).fetchone()
    return dict(row) if row else None


def role_for_user(user_id: int, admin_ids=()) -> str:
    if int(user_id) in {int(x) for x in admin_ids}:
        return "admin"
    row = get_access(int(user_id))
    if not row or row.get("subscription_status") != "active" or not row.get("paid_until"):
        return "none"
    try:
        expiry = datetime.fromisoformat(row["paid_until"])
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return "none"
    return "subscriber" if expiry > _now() else "none"


def grant_subscription(user_id: int, *, days: int = 30, plan: str = "monthly") -> dict:
    days = int(days)
    if days < 1 or days > 3650:
        raise ValueError("days must be between 1 and 3650")
    conn = _connection()
    now = _now()
    with _LOCK, conn:
        row = conn.execute(
            "SELECT paid_until FROM customer_access WHERE telegram_user_id=?",
            (int(user_id),),
        ).fetchone()
        base = now
        if row and row["paid_until"]:
            try:
                prior = datetime.fromisoformat(row["paid_until"])
                if prior.tzinfo is None:
                    prior = prior.replace(tzinfo=timezone.utc)
                if prior > base:
                    base = prior
            except ValueError:
                pass
        expires = base + timedelta(days=days)
        conn.execute(
            "INSERT INTO customer_access"
            "(telegram_user_id, role, subscription_status, plan, paid_until, created_at, updated_at) "
            "VALUES(?, 'subscriber', 'active', ?, ?, ?, ?) "
            "ON CONFLICT(telegram_user_id) DO UPDATE SET "
            "role='subscriber', subscription_status='active', plan=excluded.plan, "
            "paid_until=excluded.paid_until, updated_at=excluded.updated_at",
            (int(user_id), str(plan), _iso(expires), _iso(now), _iso(now)),
        )
    return get_access(int(user_id)) or {}


def revoke_subscription(user_id: int) -> bool:
    conn = _connection()
    now = _iso(_now())
    with _LOCK, conn:
        cur = conn.execute(
            "UPDATE customer_access SET subscription_status='revoked', updated_at=? "
            "WHERE telegram_user_id=?",
            (now, int(user_id)),
        )
    return cur.rowcount > 0


def list_customers() -> list[dict]:
    conn = _connection()
    with _LOCK:
        rows = conn.execute(
            "SELECT * FROM customer_access ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def record_admin_action(actor_user_id: int, action: str, *, target_user_id: int | None = None,
                        details: str = "", success: bool = True) -> None:
    """Write a structured audit row; never pass secrets or raw message text."""
    conn = _connection()
    now = _iso(_now())
    with _LOCK, conn:
        conn.execute(
            "INSERT INTO admin_audit(actor_user_id, action, target_user_id, details, success, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (int(actor_user_id), str(action)[:80],
             int(target_user_id) if target_user_id is not None else None,
             str(details)[:500], 1 if success else 0, now),
        )

def recent_admin_actions(limit: int = 20) -> list[dict]:
    conn = _connection()
    with _LOCK:
        rows = conn.execute(
            "SELECT * FROM admin_audit ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [dict(row) for row in rows]


def close_access_store() -> None:
    """Close the shared SQLite handle during graceful application shutdown."""
    global _CONN
    with _LOCK:
        if _CONN is not None:
            try:
                _CONN.close()
            finally:
                _CONN = None


# ============================================================
# ONE-TIME WEB LOGIN CODES
#
# A Telegram user runs /login in the bot; the bot mints a short-lived
# single-use code bound to that user's numeric Telegram ID. The web
# login form verifies the code, resolves the user's current role, and
# issues a signed session cookie. Codes are single-use and expire.
# ============================================================
LOGIN_CODE_TTL_SECONDS = 5 * 60          # a code is valid for 5 minutes
_LOGIN_CODE_LENGTH = 8                   # 8-char, URL-safe, unambiguous
_LOGIN_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def issue_login_code(user_id: int) -> str:
    """Mint a single-use code bound to the Telegram user. Old unused codes for
    the same user are invalidated so exactly one live code exists at a time."""
    import secrets
    conn = _connection()
    now = _now()
    expires = now + timedelta(seconds=LOGIN_CODE_TTL_SECONDS)
    for _ in range(5):
        code = "".join(secrets.choice(_LOGIN_CODE_ALPHABET) for _ in range(_LOGIN_CODE_LENGTH))
        with _LOCK, conn:
            # One live code per user: burn any previous unused codes first.
            conn.execute(
                "UPDATE login_codes SET used=1 WHERE telegram_user_id=? AND used=0",
                (int(user_id),),
            )
            try:
                conn.execute(
                    "INSERT INTO login_codes(code, telegram_user_id, expires_at, used, created_at) "
                    "VALUES(?, ?, ?, 0, ?)",
                    (code, int(user_id), _iso(expires), _iso(now)),
                )
                return code
            except sqlite3.IntegrityError:
                continue
    raise RuntimeError("Could not mint a unique login code")


def verify_login_code(code: str) -> dict | None:
    """Redeem a code. Returns {user_id, role} on success, None on failure.

    Single-use: a code is consumed whether or not the user's role is active,
    so a redeemed-but-ineligible code must be re-issued by the bot.
    """
    conn = _connection()
    now = _now()
    with _LOCK, conn:
        row = conn.execute(
            "SELECT * FROM login_codes WHERE code=? AND used=0",
            (str(code).strip().upper(),),
        ).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE login_codes SET used=1 WHERE code=?", (row["code"],))
        try:
            expires = datetime.fromisoformat(row["expires_at"])
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None
        if expires < now:
            return None
        user_id = int(row["telegram_user_id"])
        from bot.services.access_control import role_for_user
        role = role_for_user(user_id)
        if role == "none":
            return None
        return {"user_id": user_id, "role": role}


def close_access_store() -> None:
    """Close the shared SQLite handle during graceful application shutdown."""
    global _CONN
    with _LOCK:
        if _CONN is not None:
            try:
                _CONN.close()
            finally:
                _CONN = None
