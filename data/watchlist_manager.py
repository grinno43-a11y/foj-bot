"""data/watchlist_manager.py

Single add/remove/list path for BOTH the slash commands and the AI.
MT5 only. The universe is whatever the terminal lists.

PERSISTENCE
-----------
data/watchlist.txt is the source of truth and survives restarts. Every
mutation writes it immediately. There is no seeded default list, so an
empty watchlist stays empty across restarts.

cfg.ALL_PAIRS is mutated IN PLACE (.append/.remove), never rebound.
Modules that did `from strategy.config import ALL_PAIRS` hold the same
list object, so they see the change without a reload. Rebinding would
silently desync them.

GATES on add, in order:
  1. resolve      — catalog + MT5, never a guessed name
  2. duplicate    — already watched
  3. alias        — GER30 vs GER40, same feed
  4. same broker  — two canonical names, one instrument
  5. LIVE PROBE   — real bars must return, or nothing is committed
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

import strategy.config as cfg
import data.symbol_catalog as catalog


def _now_utc_naive() -> pd.Timestamp:
    return pd.Timestamp(
        datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    )


def save_watchlist() -> None:
    """Persist the CURRENT list. Empty list writes header only."""
    cfg._WATCHLIST_FILE.parent.mkdir(parents=True, exist_ok=True)
    lines = [cfg._WATCHLIST_HEADER]
    lines.extend(f"{s}\n" for s in cfg.ALL_PAIRS)
    cfg._WATCHLIST_FILE.write_text("".join(lines), encoding="utf-8")


def probe(symbol: str) -> tuple[bool, str, float | None]:
    """Small live fetch. Returns (ok, detail, last_close)."""
    from data.market_data import get_candles
    end = _now_utc_naive().normalize()
    start = end - pd.Timedelta(days=10)
    try:
        df = get_candles(symbol, "H4", 60, start_date=start, end_date=end)
        if df is None or df.empty:
            return False, "feed returned 0 bars", None
        last = df.iloc[-1]
        close = float(last["close"])
        return True, f"{len(df)} bars, last {last['time']}, close {close:.5f}", close
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:160]}", None


def _existing_broker_map() -> dict[str, str]:
    """broker symbol -> canonical already in the watchlist."""
    out: dict[str, str] = {}
    for s in cfg.ALL_PAIRS:
        r = catalog.resolve(s)
        if r.ok:
            out.setdefault(r.instrument_attr, s)
    return out


def add_symbol(query: str) -> dict:
    r = catalog.resolve(query)
    if not r.ok:
        return {"added": False, "reason": "could not resolve", "query": query,
                "suggestions": r.candidates[:8],
                "hint": "Pick a suggestion, or search with descriptive intent."}

    canon, attr = r.canonical, r.instrument_attr

    if canon in cfg.ALL_PAIRS:
        return {"added": False, "reason": "already in watchlist",
                "symbol": canon, "instrument": attr,
                "watchlist_size": len(cfg.ALL_PAIRS)}

    if canon in catalog.DUPLICATE_ALIASES:
        primary = catalog.DUPLICATE_ALIASES[canon]
        return {"added": False,
                "reason": f"{canon} is the same feed as {primary}",
                "symbol": primary,
                "hint": f"Add {primary} instead — both would duplicate every signal."}

    dup = _existing_broker_map().get(attr)
    if dup:
        return {"added": False,
                "reason": f"identical feed already watched as {dup}",
                "symbol": dup, "instrument": attr,
                "hint": "Adding both would produce duplicate signals under two names."}

    ok, detail, close = probe(canon)
    if not ok:
        return {"added": False, "reason": "live probe failed",
                "symbol": canon, "instrument": attr, "detail": detail,
                "hint": "Name resolves but MT5 returned no data. Not added."}

    catalog.register(canon, attr)
    cfg.ALL_PAIRS.append(canon)      # IN PLACE — do not rebind
    save_watchlist()

    from strategy.pipeline import _effective_pip_size
    return {"added": True, "symbol": canon, "instrument": attr,
            "matched_via": r.method, "probe": detail,
            "pip_size": _effective_pip_size(canon, close),
            "watchlist_size": len(cfg.ALL_PAIRS), "persisted": True}


def remove_symbol(query: str) -> dict:
    r = catalog.resolve(query)
    canon = r.canonical or str(query or "").upper().strip()
    if canon not in cfg.ALL_PAIRS:
        return {"removed": False, "reason": "not in watchlist",
                "symbol": canon, "watchlist": list(cfg.ALL_PAIRS)}
    cfg.ALL_PAIRS.remove(canon)      # IN PLACE
    save_watchlist()
    return {"removed": True, "symbol": canon,
            "watchlist_size": len(cfg.ALL_PAIRS), "persisted": True}


def clear_watchlist() -> dict:
    """Empty it. Persists as empty — no defaults come back."""
    n = len(cfg.ALL_PAIRS)
    cfg.ALL_PAIRS.clear()            # IN PLACE
    save_watchlist()
    return {"cleared": True, "removed_count": n,
            "watchlist_size": 0, "persisted": True}


def list_watchlist() -> dict:
    from strategy.pipeline import _effective_pip_size
    rows = []
    for s in cfg.ALL_PAIRS:
        r = catalog.resolve(s)
        rows.append({
            "symbol": s,
            "instrument": r.instrument_attr,
            "category": catalog.category_of(r.instrument_attr) if r.ok else "unknown",
            "pip_size": _effective_pip_size(s),
        })
    return {"count": len(rows), "watchlist": rows,
            "universe": catalog.total_instruments()}