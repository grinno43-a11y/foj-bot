"""
web/app.py
FOJ's Forge — embedded FastAPI web dashboard.

Runs INSIDE the bot's asyncio process (started from _post_init), so it shares
the live in-memory scan state and the same SQLite store without any extra
concurrency machinery. It reuses the bot's existing access-control, AI tool
pipeline and store methods rather than reimplementing features.

The bot remains the source of truth: signals are produced by the scanner,
persisted by the store, and the web only reads what the bot has already
computed (plus admin mutations that go through the same AI tool paths the
Telegram bot uses).
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import strategy.config as cfg
import bot.state as state
from data.access_store import verify_login_code
from bot.services.access_control import role_for_user
from web import auth as web_auth

APP_NAME = "FOJ's Forge"
STATIC_DIR = Path(__file__).resolve().parent / "static"


# ============================================================
# DEPENDENCIES
# ============================================================
def _store():
    from bot.lifecycle import get_store
    store = get_store()
    if store is None:
        raise HTTPException(status_code=503, detail="Bot store is not ready yet.")
    return store


def current_user(request: Request) -> dict:
    token = request.cookies.get(web_auth.SESSION_COOKIE)
    user_id = web_auth.read_session_token(token)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    role = web_auth.current_role(user_id)
    if role == "none":
        raise HTTPException(status_code=403, detail="Your FOJ access has been revoked.")
    return {"user_id": user_id, "role": role}


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required.")
    return user


def _require_role(user: dict, allowed: set[str]) -> None:
    if user["role"] not in allowed:
        raise HTTPException(status_code=403, detail="Insufficient access.")


# ============================================================
# PYDANTIC MODELS
# ============================================================
class LoginRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class AskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)


class ToolRequest(BaseModel):
    tool: str = Field(min_length=1, max_length=64)
    arguments: dict = Field(default_factory=dict)


class WatchlistRequest(BaseModel):
    action: str = Field(pattern="^(add|remove|clear)$")
    symbols: list[str] = Field(default_factory=list, max_length=200)


class GrantRequest(BaseModel):
    user_id: int
    days: int = Field(default=30, ge=1, le=3650)


class RevokeRequest(BaseModel):
    user_id: int
    confirm: bool = True


# ============================================================
# HELPERS
# ============================================================
def _safe_row(row: dict) -> dict:
    """Coerce DB values to JSON-safe primitives."""
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v
        else:
            out[k] = str(v)
    return out


def _serialize_setups(rows: list[dict]) -> list[dict]:
    return [_safe_row(r) for r in rows]


def _state_totals(store) -> dict[str, int]:
    try:
        return {str(k): int(v) for k, v in store.counts_by_state().items()}
    except Exception:
        return {}


def _last_scan_info(store) -> dict[str, Any]:
    scans = {}
    for sym in cfg.ALL_PAIRS:
        raw = store.get_meta(f"health:last_scan:{sym}")
        scans[sym] = raw
    return {
        "last_scan_time": state.LAST_SCAN_TIME,
        "last_scan_summary": state.LAST_SCAN_SUMMARY,
        "last_scan_by_symbol": scans,
    }


def _health_snapshot(store) -> dict[str, Any]:
    outbox = store.delivery_health() if hasattr(store, "delivery_health") else {}
    return {
        "bot": cfg.BOT_LABEL,
        "status": "running",
        "data_provider": cfg.DATA_PROVIDER,
        "watchlist_count": len(cfg.ALL_PAIRS),
        "watchlist": list(cfg.ALL_PAIRS),
        "instrument_universe": _instrument_universe_count(),
        "auto_scan_enabled": cfg.AUTO_SCAN_ENABLED,
        "ai_enabled": bool(_ai_enabled()),
        "scan": {
            "active": state.ACTIVE_SCAN is not None,
            "type": getattr(state.ACTIVE_SCAN, "scan_type", None) if state.ACTIVE_SCAN else None,
            "symbol": getattr(state.ACTIVE_SCAN, "symbol", None) if state.ACTIVE_SCAN else None,
            "started_at": getattr(state.ACTIVE_SCAN, "started_at", None).isoformat() if state.ACTIVE_SCAN and getattr(state.ACTIVE_SCAN, "started_at", None) else None,
            "last_scan_time": state.LAST_SCAN_TIME,
            "last_scan_summary": state.LAST_SCAN_SUMMARY,
            "per_symbol": {s: store.get_meta(f"health:last_scan:{s}") for s in cfg.ALL_PAIRS},
        },
        "active_signals_in_memory": len(state.ACTIVE_SIGNALS),
        "outbox": outbox,
        "uptime_seconds": int((datetime.now(timezone.utc) - state.BOT_START_TIME).total_seconds()),
        "cadence": {"H4": "4h", "H1": "1h", "M15": "15m"},
        "array_filter": cfg.FILTER_BAD_ARRAYS,
        "regime_mode": cfg.REGIME_MODE,
    }


def _instrument_universe_count() -> int:
    try:
        import data.symbol_catalog as catalog
        return catalog.total_instruments()
    except Exception:
        return 0


def _ai_enabled() -> bool:
    from bot.ai import handler as ai_handler
    return bool(ai_handler.ai_client or ai_handler.fallback_client)


def _signal_rows() -> list[dict]:
    """Live in-memory signals, if any; fall back to persisted active setups."""
    try:
        signals = list(state.ACTIVE_SIGNALS or [])
        if signals:
            rows = []
            for sig in signals:
                d = {}
                for attr in ("symbol", "direction", "setup_id", "ob_time",
                             "entry_price", "sl_price", "tp_price", "rr",
                             "state", "signal_score", "tracking_tier"):
                    d[attr] = getattr(sig, attr, None)
                rows.append(d)
            return rows
    except Exception:
        pass
    return []


# ============================================================
# APP
# ============================================================
app = FastAPI(title=APP_NAME)


@app.exception_handler(HTTPException)
async def http_exc(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/api/health")
async def api_health():
    """Unauthenticated liveness probe for the reverse proxy."""
    return {"ok": True, "name": APP_NAME, "time": datetime.now(timezone.utc).isoformat()}


@app.post("/api/login")
async def api_login(req: LoginRequest, response: Response):
    result = verify_login_code(req.code.strip())
    if result is None:
        raise HTTPException(status_code=401, detail="Invalid or expired login code. Run /login again in the bot.")
    token = web_auth.create_session_token(result["user_id"])
    response.set_cookie(
        key=web_auth.SESSION_COOKIE,
        value=token,
        max_age=int(web_auth.SESSION_TTL.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=False,  # behind reverse proxy TLS; set secure if served over HTTPS directly
    )
    return {"ok": True, "user_id": result["user_id"], "role": result["role"]}


@app.post("/api/logout")
async def api_logout(response: Response):
    response.delete_cookie(web_auth.SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/me")
async def api_me(user: dict = Depends(current_user)):
    return {"user_id": user["user_id"], "role": user["role"], "bot_label": cfg.BOT_LABEL}


# ============================================================
# FEATURE ENDPOINTS (role-gated)
# ============================================================
@app.get("/api/setups")
async def api_setups(user: dict = Depends(current_user), symbol: Optional[str] = None):
    _require_role(user, {"admin", "subscriber"})
    store = _store()
    rows = store.active_setups(symbol=symbol)
    return {"count": len(rows), "setups": _serialize_setups(rows)}


@app.get("/api/setups/timeline")
async def api_setup_timeline(setup_id: str, user: dict = Depends(current_user)):
    _require_role(user, {"admin", "subscriber"})
    store = _store()
    row = store.get(setup_id) if hasattr(store, "get") else None
    events = store.events_for(setup_id) if hasattr(store, "events_for") else []
    return {"setup": _safe_row(row) if row else None, "events": [_safe_row(e) for e in events]}


@app.get("/api/history")
async def api_history(user: dict = Depends(current_user), symbol: Optional[str] = None,
                      limit: int = 50):
    _require_role(user, {"admin", "subscriber"})
    store = _store()
    limit = max(1, min(int(limit), 100))
    rows = store.recent_setups(symbol=symbol, limit=limit)
    return {"count": len(rows), "setups": _serialize_setups(rows)}


@app.get("/api/stats")
async def api_stats(user: dict = Depends(current_user)):
    _require_role(user, {"admin", "subscriber"})
    store = _store()
    active = store.active_setups()
    counts = _state_totals(store)
    terminal = {k: v for k, v in counts.items() if k in ("TARGET_HIT", "STOP_LOSS_HIT", "INVALIDATED")}
    return {
        "counts_by_state": counts,
        "active_count": len(active),
        "terminal": terminal,
        "by_symbol": _group_by(active, "symbol"),
        "by_direction": _group_by(active, "direction"),
        "by_tier": _group_by(active, "tracking_tier"),
    }


def _group_by(rows: list[dict], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        k = str(r.get(key) or "unknown")
        out[k] = out.get(k, 0) + 1
    return out


@app.get("/api/watchlist")
async def api_watchlist(user: dict = Depends(current_user)):
    _require_role(user, {"admin", "subscriber"})
    return {"watchlist": list(cfg.ALL_PAIRS), "count": len(cfg.ALL_PAIRS)}


@app.get("/api/status")
async def api_status(user: dict = Depends(current_user)):
    _require_role(user, {"admin", "subscriber"})
    store = _store()
    return _health_snapshot(store)


@app.post("/api/watchlist/mutate")
async def api_watchlist_mutate(req: WatchlistRequest, user: dict = Depends(require_admin)):
    from web.ai_bridge import run_web_tool
    result = await run_web_tool(
        "watchlist_action", {"action": req.action, "symbols": req.symbols},
        user_id=user["user_id"], chat_id=user["user_id"],
    )
    if result.get("error"):
        raise HTTPException(status_code=400, detail=str(result["error"]))
    return {"ok": True, **result}


@app.post("/api/scan/trigger")
async def api_scan_trigger(user: dict = Depends(current_user), symbol: Optional[str] = None):
    _require_role(user, {"admin", "subscriber"})
    from web.ai_bridge import run_web_tool
    if symbol:
        result = await run_web_tool(
            "trigger_scan", {"symbols": [symbol.upper()]},
            user_id=user["user_id"], chat_id=user["user_id"],
        )
    else:
        result = await run_web_tool(
            "trigger_scan", {}, user_id=user["user_id"], chat_id=user["user_id"],
        )
    if result.get("error"):
        raise HTTPException(status_code=400, detail=str(result["error"]))
    return {"ok": True, **result}


@app.post("/api/ai/ask")
async def api_ai_ask(req: AskRequest, user: dict = Depends(current_user)):
    _require_role(user, {"admin", "subscriber"})
    from web.ai_bridge import run_web_ai
    result = await run_web_ai(user["user_id"], user["user_id"], req.prompt)
    return result


@app.post("/api/ai/tool")
async def api_ai_tool(req: ToolRequest, user: dict = Depends(current_user)):
    _require_role(user, {"admin", "subscriber"})
    from web.ai_bridge import run_web_tool
    result = await run_web_tool(req.tool, req.arguments, user_id=user["user_id"],
                                chat_id=user["user_id"])
    return result


# ============================================================
# ADMIN ACCOUNTS
# ============================================================
@app.get("/api/admin/customers")
async def api_customers(user: dict = Depends(require_admin)):
    from data.access_store import list_customers
    from bot.services.access_control import role_for_user
    rows = list_customers()
    safe = []
    for r in rows:
        uid = int(r["telegram_user_id"])
        safe.append({
            "user_id": uid,
            "role": role_for_user(uid),
            "subscription_status": r.get("subscription_status"),
            "plan": r.get("plan"),
            "paid_until": r.get("paid_until"),
            "created_at": r.get("created_at"),
        })
    return {"count": len(safe), "customers": safe}


@app.post("/api/admin/grant")
async def api_grant(req: GrantRequest, user: dict = Depends(require_admin)):
    from data.access_store import grant_subscription, record_admin_action
    row = grant_subscription(req.user_id, days=req.days)
    record_admin_action(user["user_id"], "WEB_GRANT_SUBSCRIPTION",
                        target_user_id=req.user_id, details=f"days={req.days}; plan={row.get('plan')}")
    return {"ok": True, "user_id": req.user_id, "paid_until": row.get("paid_until")}


@app.post("/api/admin/revoke")
async def api_revoke(req: RevokeRequest, user: dict = Depends(require_admin)):
    from data.access_store import revoke_subscription, record_admin_action
    changed = revoke_subscription(req.user_id)
    record_admin_action(user["user_id"], "WEB_REVOKE_SUBSCRIPTION",
                        target_user_id=req.user_id, success=changed)
    return {"ok": changed, "user_id": req.user_id}


@app.get("/api/admin/audit")
async def api_audit(user: dict = Depends(require_admin), limit: int = 50):
    from data.access_store import recent_admin_actions
    return {"events": recent_admin_actions(limit)}


# ============================================================
# SPA STATIC
# ============================================================
@app.get("/")
async def spa_index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/{path:path}")
async def spa_fallback(path: str):
    # Serve real static assets if present, else route everything to the SPA.
    candidate = STATIC_DIR / path
    if candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(STATIC_DIR / "index.html")


# ============================================================
# SERVER LIFECYCLE — called from the bot's _post_init
# ============================================================
_server_ref: dict[str, Any] = {}


def start_server(bot=None) -> None:
    """Start uvicorn in a background task inside the bot's event loop."""
    import uvicorn
    global _server_ref
    if _server_ref.get("task") and not _server_ref["task"].done():
        return
    if not cfg.WEB_SESSION_SECRET or cfg.WEB_SESSION_SECRET == "dev-insecure-web-secret":
        print("[web] WARNING: FOJ_WEB_SESSION_SECRET is not set — using an insecure dev "
              "secret. Set a long random value in the VPS .env before exposing this publicly.",
              flush=True)
    config = uvicorn.Config(
        app,
        host=cfg.WEB_HOST,
        port=cfg.WEB_PORT,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    _server_ref["bot"] = bot
    _server_ref["server"] = server

    async def _run():
        await server.serve()

    task = asyncio.create_task(_run(), name="foj-forge-web")
    _server_ref["task"] = task
    print(f"[web] {APP_NAME} dashboard on http://{cfg.WEB_HOST}:{cfg.WEB_PORT}", flush=True)


def stop_server() -> None:
    global _server_ref
    task = _server_ref.get("task")
    if task and not task.done():
        # Ask uvicorn to exit gracefully; cancel only if it ignores the flag.
        server = _server_ref.get("server")
        if server is not None:
            server.should_exit = True
        else:
            task.cancel()
    _server_ref = {}
