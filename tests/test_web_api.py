"""Local end-to-end test for the FOJ's Forge web backend.

Runs the FastAPI app with a TestClient against a fresh throwaway SQLite DB
(seeded with a subscriber, an admin, and a real login code) plus a fake
SetupStore injected via bot.lifecycle.get_store. Covers auth (code login,
session, logout, revocation), and the read endpoints. AI/tool endpoints need
the LLM client, so they assert a graceful disabled-client response instead.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# --- isolate the test DB BEFORE any access_store import ---
_tmp = tempfile.mkdtemp(prefix="foj_web_")
os.environ["FOJ_DB_PATH"] = str(Path(_tmp) / "access.sqlite3")
os.environ["FOJ_WEB_SESSION_SECRET"] = "test-secret-not-for-prod"
os.environ["FOJ_WEB_HOST"] = "127.0.0.1"
os.environ["FOJ_WEB_PORT"] = "8099"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import strategy.config as cfg  # noqa: E402
from data import access_store  # noqa: E402
from bot.services.access_control import role_for_user  # noqa: E402
from web import app as web_app  # noqa: E402

ADMIN_ID = 6844659736
SUB_ID = 111222333


class FakeSetupStore:
    """Minimal store satisfying what web/app.py touches."""

    def __init__(self):
        self.meta = {}

    def active_setups(self, symbol=None, *, tracking_tier=None):
        return [
            {
                "setup_id": "EU-ABC123", "symbol": "EURUSD", "direction": "BUY",
                "entry_price": 1.08543, "sl_price": 1.08210, "tp_price": 1.09150,
                "rr": 2.4, "state": "ENTRY_READY", "signal_score": 8,
                "tracking_tier": "hot", "ob_confirmation_time": "2026-12-15 08:00:00",
            },
            {
                "setup_id": "GU-DEF456", "symbol": "GBPUSD", "direction": "SELL",
                "entry_price": 1.26410, "sl_price": 1.26720, "tp_price": 1.25800,
                "rr": 2.0, "state": "H1_SWEEP", "signal_score": 6,
                "tracking_tier": "cold", "ob_confirmation_time": "2026-12-15 09:30:00",
            },
        ]

    def counts_by_state(self):
        return {"ENTRY_READY": 1, "H1_SWEEP": 1, "TARGET_HIT": 14, "STOP_LOSS_HIT": 6, "INVALIDATED": 3}

    def events_for(self, setup_id):
        return [{"id": 1, "setup_id": setup_id, "state": "NEW_OB", "note": "formed"}]

    def recent_setups(self, symbol=None, limit=20):
        return self.active_setups(symbol)

    def get(self, setup_id):
        return self.active_setups()[0] if setup_id == "EU-ABC123" else None

    def get_meta(self, key, default=None):
        return self.meta.get(key, default)

    def delivery_health(self):
        return {"pending": 0, "stuck": 0, "last_drain": None}

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _isolate_store(monkeypatch):
    import bot.lifecycle as lifecycle
    fake = FakeSetupStore()
    monkeypatch.setattr(lifecycle, "get_store", lambda: fake)
    access_store.close_access_store()
    # Re-grant at the start of every test so revocation tests don't poison
    # later tests (each test is independent).
    access_store.grant_subscription(SUB_ID, days=30)
    access_store.grant_subscription(ADMIN_ID, days=3650)
    yield
    access_store.close_access_store()


def _seed():
    access_store.grant_subscription(SUB_ID, days=30)
    access_store.grant_subscription(ADMIN_ID, days=3650)
    # force admin role via cfg admin ids
    access_store.close_access_store()  # reopen so grant rows persist under same file


@pytest.fixture(scope="module")
def client():
    _seed()
    with TestClient(web_app.app) as c:
        yield c


# ---------------- auth ----------------
def test_health_public(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_login_requires_valid_code(client):
    r = client.post("/api/login", json={"code": "WRONG1"})
    assert r.status_code == 401


def test_login_and_me_flow(client):
    code = access_store.issue_login_code(SUB_ID)
    r = client.post("/api/login", json={"code": code})
    assert r.status_code == 200
    body = r.json()
    assert body["role"] in ("subscriber", "admin")
    # cookie set
    assert "foj_forge_session" in r.cookies
    me = client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["user_id"] == SUB_ID


def test_code_single_use(client):
    code = access_store.issue_login_code(SUB_ID)
    first = client.post("/api/login", json={"code": code})
    assert first.status_code == 200
    second = client.post("/api/login", json={"code": code})
    assert second.status_code == 401


def test_expired_code_rejected(client):
    code = access_store.issue_login_code(SUB_ID)
    # force expiry by rewriting expires_at in the past
    conn = access_store._connection()
    with access_store._LOCK:
        conn.execute("UPDATE login_codes SET expires_at=? WHERE code=?",
                     ("2000-01-01T00:00:00+00:00", code))
        conn.commit()
    r = client.post("/api/login", json={"code": code})
    assert r.status_code == 401


def test_revoked_user_locked_out(client):
    code = access_store.issue_login_code(SUB_ID)
    r = client.post("/api/login", json={"code": code})
    assert r.status_code == 200
    access_store.revoke_subscription(SUB_ID)
    me = client.get("/api/me")
    assert me.status_code == 403


def test_logout_clears_cookie(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.post("/api/logout")
    assert r.status_code == 200
    me = client.get("/api/me")
    assert me.status_code == 401


# ---------------- feature reads ----------------
def test_setups_requires_auth(client):
    assert client.get("/api/setups").status_code == 401


def test_setups_read(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/setups")
    assert r.status_code == 200
    assert r.json()["count"] == 2


def test_stats_read(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/stats")
    assert r.status_code == 200
    assert r.json()["active_count"] == 2


def test_status_read(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/status")
    assert r.status_code == 200
    assert r.json()["status"] == "running"


def test_history_read(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/history")
    assert r.status_code == 200


def test_timeline_read(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/setups/timeline", params={"setup_id": "EU-ABC123"})
    assert r.status_code == 200
    assert r.json()["setup"]["symbol"] == "EURUSD"


def test_watchlist_read(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/watchlist")
    assert r.status_code == 200
    assert r.json()["count"] == len(cfg.ALL_PAIRS)


def test_ai_disabled_client_graceful(client, monkeypatch):
    # Force the AI handler to look "no client" so the web path returns the
    # graceful disabled message instead of making a real network call.
    from bot.ai import handler as ai_handler
    monkeypatch.setattr(ai_handler, "ai_client", None)
    monkeypatch.setattr(ai_handler, "fallback_client", None)
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.post("/api/ai/ask", json={"prompt": "hello"})
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "disabled" in r.json()["text"].lower()


# ---------------- admin gating ----------------
def test_admin_endpoint_denied_for_subscriber(client):
    code = access_store.issue_login_code(SUB_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/admin/customers")
    assert r.status_code == 403


def test_admin_endpoint_allowed_for_admin(client):
    # admin_id is in cfg.TELEGRAM_ADMIN_IDS (6844659736)
    code = access_store.issue_login_code(ADMIN_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/admin/customers")
    assert r.status_code == 200
    assert r.json()["count"] >= 1


def test_admin_grant_and_revoke(client):
    code = access_store.issue_login_code(ADMIN_ID)
    client.post("/api/login", json={"code": code})
    r = client.post("/api/admin/grant", json={"user_id": 999888777, "days": 5})
    assert r.status_code == 200
    assert role_for_user(999888777) == "subscriber"
    r2 = client.post("/api/admin/revoke", json={"user_id": 999888777})
    assert r2.status_code == 200
    assert role_for_user(999888777) == "none"


def test_admin_audit(client):
    code = access_store.issue_login_code(ADMIN_ID)
    client.post("/api/login", json={"code": code})
    r = client.get("/api/admin/audit")
    assert r.status_code == 200
    assert isinstance(r.json()["events"], list)
