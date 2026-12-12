"""bot/fast_monitor.py

Fast follow-up after an ENTRY_READY alert.

The regular scan looks at closed M15 candles every 15 minutes. Once a setup is
ENTRY_READY (or already triggered) this module watches CLOSED M1 candles every
few seconds instead, so the trigger, the 50% mark and TP/SL are reported within
about a minute and carry the exact M1 candle time.

It is deliberately light: no strategy pipeline, only a tiny M1 window since the
last processed candle. It reuses the same fill/halfway/SL/TP walker as the
regular scan (bot.lifecycle._walk_entry), so the rules cannot drift apart, and
it goes through the same state machine, so the regular scan can never send a
duplicate of something this module already reported.
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

import strategy.config as cfg
from data.market_data import get_candles
from strategy.setup_identity import SetupState, norm_time
from bot.lifecycle import (
    _drop_forming, _walk_entry, _emit, _utc_now, alert_chat_ids, get_store,
)

FAST_STATES = frozenset({
    SetupState.ENTRY_READY.value,
    SetupState.ENTRY_TRIGGERED.value,
    SetupState.TARGET_50_PERCENT.value,
})

_M1 = pd.Timedelta(minutes=1)


def _cursor_key(setup_id: str) -> str:
    return f"fast:cursor:{setup_id}"


def fast_rows(store, symbol: Optional[str] = None) -> list[dict]:
    """Active setups that have an entry plan and need fast monitoring."""
    out = []
    for row in store.active_setups(symbol):
        if str(row.get("state", "")).upper() not in FAST_STATES:
            continue
        if (getattr(cfg, "NEWS_BLOCK_ENABLED", False) and row.get("news_risk") == "BLOCKED"):
            continue
        if (row.get("signal_score") is not None
                and float(row.get("signal_score") or 0.0) < getattr(cfg, "SIGNAL_MIN_SCORE", 0)):
            continue
        if any(row.get(k) is None for k in ("entry_price", "sl_price", "tp_price", "cisd_time")):
            continue
        out.append(row)
    return out


def fast_symbols(store) -> list[str]:
    return sorted({str(r["symbol"]).upper() for r in fast_rows(store)})


def _lower_bound(row: dict, store) -> pd.Timestamp:
    """First M1 candle that may count for this setup."""
    eligible_at = pd.Timestamp(row["cisd_time"]) + pd.Timedelta(minutes=cfg.M15_BAR_MINUTES)
    start = eligible_at
    if str(row["state"]).upper() != SetupState.ENTRY_READY.value and row.get("entry_time"):
        # Already filled: never look before the fill candle.
        start = max(start, pd.Timestamp(row["entry_time"]))
    cursor = store.get_meta(_cursor_key(row["setup_id"]))
    if cursor:
        start = max(start, pd.Timestamp(cursor) + _M1)
    return start


def _invalid_at(row: dict, h4: pd.DataFrame) -> Optional[pd.Timestamp]:
    """First H4 close beyond the zone after the CISD candle (same rule as the OB engine)."""
    if h4 is None or h4.empty:
        return None
    cisd_open = pd.Timestamp(row["cisd_time"])
    is_bull = str(row["direction"]).upper() == "BULLISH"
    low, high = float(row["ob_low"]), float(row["ob_high"])
    for r in h4.itertuples():
        closes_at = pd.Timestamp(r.time) + pd.Timedelta(minutes=cfg.H4_BAR_MINUTES)
        if closes_at <= cisd_open:
            continue
        if (float(r.close) < low) if is_bull else (float(r.close) > high):
            return closes_at
    return None


def check_symbol(symbol: str, store=None, *, now: Optional[pd.Timestamp] = None) -> int:
    """Process new closed M1 candles for this symbol's fast setups.

    Returns the number of alerts queued. Safe to call as often as you like.
    """
    sym = str(symbol).upper()
    store = store or get_store()
    if store is None:
        return 0
    rows = fast_rows(store, sym)
    if not rows:
        return 0

    chats = alert_chat_ids(store)
    now = pd.Timestamp(now) if now is not None else _utc_now()

    lowers = {r["setup_id"]: _lower_bound(r, store) for r in rows}
    oldest = min(lowers.values())
    need = int((now - oldest).total_seconds() // 60) + 3
    if need > int(cfg.FAST_MONITOR_MAX_M1_BARS):
        # Gap too large for M1 (long downtime): the regular M15 scan covers it.
        rows = [r for r in rows
                if int((now - lowers[r["setup_id"]]).total_seconds() // 60) + 3
                <= int(cfg.FAST_MONITOR_MAX_M1_BARS)]
        if not rows:
            return 0
        oldest = min(lowers[r["setup_id"]] for r in rows)
        need = int((now - oldest).total_seconds() // 60) + 3

    m1 = _drop_forming(get_candles(sym, "M1", max(5, need)), "M1", now=now)
    if m1 is None or m1.empty:
        return 0
    m1 = m1.copy()
    m1["time"] = pd.to_datetime(m1["time"])

    h4 = None
    if any(str(r["state"]).upper() == SetupState.ENTRY_READY.value for r in rows):
        h4 = _drop_forming(get_candles(sym, "H4", 60), "H4", now=now)

    queued = 0
    for row in rows:
        sid = row["setup_id"]
        sub = m1[m1["time"] >= lowers[sid]].reset_index(drop=True)
        if sub.empty:
            continue

        state = str(row["state"]).upper()
        filled = state != SetupState.ENTRY_READY.value
        events = _walk_entry(
            sub, row["direction"], row["entry_price"], row["sl_price"], row["tp_price"],
            _invalid_at(row, h4) if not filled else None,
            filled=filled,
            half_done=(state == SetupState.TARGET_50_PERCENT.value),
        )

        # If the user really received the entry alert, every follow-up is
        # delivered however old. A setup whose entry was only recorded silently
        # (stale / cancelled) follows the normal freshness rule instead.
        followed = store.has_alert(sid, SetupState.ENTRY_READY.value)
        for ev_state, t, fields, note in events:
            sent, _ = _emit(store, sid, ev_state, t, fields, note, chats,
                            protected=followed, now=now, trade_tf="M1")
            queued += sent

        store.set_meta(_cursor_key(sid), norm_time(sub.iloc[-1]["time"]))
    return queued
