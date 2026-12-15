"""bot/lifecycle.py

The bridge from scanner to persistent lifecycle alerts.

Historical bootstrap v2:
- The first scan for each symbol always fetches closed H4/H1/M15 data.
- That complete historical pass is persisted silently.
- The versioned bootstrap marker is written only after persistence succeeds.
- Normal adaptive H4/H1/M15 scanning resumes on subsequent scans.
- Notification suppression is explicit and independent of legacy seeded markers.

The strategy pipeline and its COLD/HOT tracking rules are unchanged.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional

import pandas as pd

logger = logging.getLogger(__name__)

import strategy.config as cfg
from data.market_data import get_candles
from data.setup_store import SetupStore
from strategy.order_blocks import OBDirection
from strategy.pipeline import (
    run_pipeline_on_data,
    _effective_pip_size,
    _filter_live_signals,
)
from strategy.reversal import detect_reversal_bias
from strategy.setup_identity import (
    SetupState, make_setup_id, norm_time, halfway_price, halfway_reached,
    select_protected_setup_ids,
)
from bot.notifier import render_notification, display_zone_for
from bot.events import bus, Events
from strategy.timing import entry_monitoring_bars, cisd_confirmation_time

_store: Optional[SetupStore] = None
_store_failed = False

# Bump this version if the historical reconciliation contract changes.
_BOOTSTRAP_VERSION = "v2"


def get_store() -> Optional[SetupStore]:
    global _store, _store_failed
    if _store is not None:
        return _store
    if _store_failed:
        return None
    try:
        _store = SetupStore()
    except Exception:
        logger.exception("SetupStore unavailable; alerts disabled")
        _store_failed = True
    return _store


# ============================================================
# ALERT SUBSCRIBERS  (persisted in SetupStore.meta)
# ============================================================
_CHATS_KEY = "alerts:chats"


def alert_chat_ids(store: SetupStore) -> list[int]:
    # One-time migration from the former metadata-only subscriber registry.
    all_rows = store.alert_subscribers(enabled_only=False)
    rows = store.alert_subscribers()
    if not all_rows:
        raw = store.get_meta(_CHATS_KEY)
        if raw:
            try:
                for value in json.loads(raw):
                    cid = int(value)
                    store.set_subscriber(cid, cid, True)
            except Exception:
                pass
        rows = store.alert_subscribers()
    from data.access_store import role_for_user
    ids = [int(row["chat_id"]) for row in rows
           if role_for_user(int(row["user_id"]), cfg.TELEGRAM_ADMIN_IDS) in {"admin", "subscriber"}]
    env = str(getattr(cfg, "ALERT_CHAT_ID", "") or "").strip()
    if env:
        try:
            value = int(env)
            if value not in ids:
                ids.append(value)
        except ValueError:
            pass
    return ids


def subscribe(store: SetupStore, chat_id: int, user_id: Optional[int] = None) -> bool:
    store.set_subscriber(int(user_id or chat_id), int(chat_id), True)
    return True


def unsubscribe(store: SetupStore, chat_id: int) -> bool:
    store.disable_subscriber(int(chat_id))
    return True


# ============================================================
# DATA
# ============================================================
def _drop_forming(df: pd.DataFrame, timeframe: str = "M15", *, now=None) -> pd.DataFrame:
    """Defensively remove only candles that have not actually closed.

    The provider returns raw bars; lifecycle enforces closed-bar inputs here.
    run_pipeline and the H4 diagnostic tools apply the same rule via
    data.market_data._closed_candles. Never blindly drop the last row.
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close"])
    minutes = {"H4": 240, "H1": 60, "M15": 15, "M1": 1, "D1": 1440}.get(str(timeframe).upper())
    if minutes is None:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    opens = pd.to_datetime(df["time"], utc=True)
    current = pd.Timestamp.now(tz="UTC") if now is None else pd.to_datetime(now, utc=True)
    return df.loc[(opens + pd.Timedelta(minutes=minutes) <= current).to_numpy()].reset_index(drop=True)


def _empty_bars() -> pd.DataFrame:
    return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])


def _fetch(symbol: str, scan_stage: str = "M15"):
    """Fetch only the timeframes required by the current lifecycle stage."""
    stage = str(scan_stage).upper()
    h4 = _drop_forming(get_candles(symbol, "H4", 500), "H4")
    h1 = (_drop_forming(get_candles(symbol, "H1", 8000), "H1")
          if stage in {"H1", "M15"} else _empty_bars())
    m15 = (_drop_forming(get_candles(symbol, "M15", 20000), "M15")
           if stage == "M15" else _empty_bars())
    # D1 is only consumed by reversal filtering.
    if cfg.REGIME_MODE != "none" and cfg.ALLOW_REVERSAL_OVERRIDE:
        d1 = _drop_forming(get_candles(symbol, "D1", 100), "D1")
    else:
        d1 = _empty_bars()
    return h4, h1, m15, d1


def _bootstrap_key(symbol: str) -> str:
    return f"alerts:bootstrap:{_BOOTSTRAP_VERSION}:{symbol.upper()}"


def _release_active_seeded_setups(symbol: str, store: SetupStore) -> None:
    """Re-arm only non-terminal setups after silent historical reconciliation."""
    for row in store.active_setups(symbol):
        if bool(row.get("seeded")):
            store.upsert_setup(row["setup_id"], seeded=0)


# ============================================================
# EVENT DERIVATION
# ============================================================
def _walk_entry(bars: pd.DataFrame, direction, entry: float, sl: float, tp: float,
                invalid_at, *, filled: bool = False, half_done: bool = False) -> list[tuple]:
    """Fill -> halfway -> SL/TP, in bar order. SL checked before TP.

    Works on any bar size (M15 for the regular scan, M1 for the fast monitor).
    ``filled`` / ``half_done`` let a caller resume from a stored state.
    """
    out: list[tuple] = []
    is_bull = direction == OBDirection.BULLISH or str(getattr(direction, "value", direction)).upper() == "BULLISH"
    entry, sl, tp = float(entry), float(sl), float(tp)
    half = halfway_price(direction, entry, tp)
    for row in bars.itertuples():
        t = pd.Timestamp(row.time)
        hi, lo = float(row.high), float(row.low)
        if not filled:
            if invalid_at is not None and t > invalid_at:
                out.append((
                    SetupState.INVALIDATED, t,
                    {"exit_reason": "INVALIDATED_BEFORE_FILL"},
                    "H4 closed beyond the zone before the entry filled. No position.",
                ))
                return out
            if (lo <= entry) if is_bull else (hi >= entry):
                filled = True
                out.append((SetupState.ENTRY_TRIGGERED, t,
                            {"entry_time": norm_time(t)}, None))
            else:
                if (hi >= tp) if is_bull else (lo <= tp):
                    out.append((
                        SetupState.INVALIDATED, t,
                        {"exit_reason": "MISSED_TARGET"},
                        "Target reached BEFORE the entry filled — no fill, setup closed.",
                    ))
                    return out
                continue
        if not half_done and halfway_reached(direction, entry, tp, hi, lo):
            half_done = True
            out.append((SetupState.TARGET_50_PERCENT, t,
                        {"halfway_price": half, "halfway_hit": 1}, None))
        if (lo <= sl) if is_bull else (hi >= sl):
            out.append((SetupState.STOP_LOSS_HIT, t,
                        {"exit_time": norm_time(t)}, None))
            return out
        if (hi >= tp) if is_bull else (lo <= tp):
            out.append((SetupState.TARGET_HIT, t,
                        {"exit_time": norm_time(t)}, None))
            return out
    return out


def _entry_events(sig, m15: pd.DataFrame, invalid_at) -> list[tuple]:
    """Regular-scan entry lifecycle on closed M15 bars after the CISD candle."""
    sub = entry_monitoring_bars(m15, pd.Timestamp(sig.cisd.cisd_bar_time))
    return _walk_entry(sub, sig.direction, sig.entry_price, sig.sl_price, sig.tp_price, invalid_at)


def _trace_events(trace, h4: pd.DataFrame, m15: pd.DataFrame) -> list[tuple]:
    ev: list[tuple] = []
    if trace.confirmation_time is None:
        return ev
    conf = pd.Timestamp(trace.confirmation_time)
    ev.append((SetupState.NEW_OB, conf, {}, None))

    # One mitigation alert at the FIRST observed return to the zone.
    mit_times = []
    if trace.mitigation_index is not None:
        try:
            mit_times.append(pd.Timestamp(h4["time"].iloc[int(trace.mitigation_index)]))
        except Exception:
            pass
    sw = trace.h1_sweep
    if sw is not None and getattr(sw, "mitigation_time", None) is not None:
        mit_times.append(pd.Timestamp(sw.mitigation_time))
    if mit_times:
        ev.append((SetupState.OB_MITIGATED, min(mit_times), {}, None))

    if sw is not None:
        ev.append((SetupState.H1_SWEEP, pd.Timestamp(sw.sweep_time), {
            "sweep_time": norm_time(sw.sweep_time),
            "sweep_high": float(sw.sweep_high),
            "sweep_low": float(sw.sweep_low),
            "sweep_level": (float(sw.sweep_level)
                            if getattr(sw, "sweep_level", None) is not None else None),
            "anchor_time": norm_time(getattr(sw, "anchor_time", None)),
            "anchor_high": getattr(sw, "anchor_high", None),
            "anchor_low": getattr(sw, "anchor_low", None),
            "qualification_method": getattr(sw, "qualification_method", None),
            "qualification_time": norm_time(getattr(sw, "qualification_time", None)),
            "cascade_count": int(getattr(sw, "cascade_count", 0) or 0),
        }, None))

    ci = trace.m15_cisd
    if ci is not None:
        cisd_t = pd.Timestamp(ci.cisd_bar_time)
        confirmed_at = cisd_confirmation_time(cisd_t)
        ev.append((SetupState.M15_CISD, confirmed_at, {
            "cisd_time": norm_time(cisd_t),
            "cisd_confirmed_at": norm_time(confirmed_at),
            "cisd_level": float(ci.cisd_level),
            "cisd_model": ci.model,
        }, None))

    sig = trace.signal
    if sig is not None and ci is not None:
        cisd_t = pd.Timestamp(ci.cisd_bar_time)
        confirmed_at = cisd_confirmation_time(cisd_t)
        ev.append((SetupState.ENTRY_READY, confirmed_at, {
            "entry_model": sig.entry_model,
            "entry_price": float(sig.entry_price),
            "sl_price": float(sig.sl_price),
            "tp_price": float(sig.tp_price),
            "rr": float(sig.rr),
        }, None))
        invalid_at = None
        if trace.invalidation_index is not None:
            try:
                invalid_at = (pd.Timestamp(h4["time"].iloc[int(trace.invalidation_index)])
                              + pd.Timedelta(hours=4))
            except Exception:
                invalid_at = None
        ev.extend(_entry_events(sig, m15, invalid_at))

    if trace.invalidation_index is not None:
        try:
            t = (pd.Timestamp(h4["time"].iloc[int(trace.invalidation_index)])
                 + pd.Timedelta(hours=4))
            ev.append((SetupState.INVALIDATED, t, {}, "H4 closed beyond the zone."))
        except Exception:
            pass
    return ev


# ============================================================
# ALERT TIMING, FRESHNESS GATE AND EMISSION
# ============================================================
_TRADE_LABELS = {
    "ENTRY_TRIGGERED": "Trigger candle",
    "TARGET_50_PERCENT": "50% candle",
    "TARGET_HIT": "TP candle",
    "STOP_LOSS_HIT": "SL candle",
}


def _naive_utc(value) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts


def _utc_now() -> pd.Timestamp:
    return pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None))


def _event_meta(state, t, trade_tf: str = "M15"):
    """(label, candle_open, timeframe, known_at) for one lifecycle event.

    ``t`` is the stored event time. ``known_at`` is when the candle CLOSED,
    i.e. the earliest moment anybody could have known about the event.
    """
    st = str(getattr(state, "value", state)).upper()
    ts = _naive_utc(t)
    if st == "NEW_OB":
        return None, None, None, ts
    if st == "OB_MITIGATED":
        return "Mitigation candle", ts, None, ts + pd.Timedelta(minutes=cfg.H4_BAR_MINUTES)
    if st == "H1_SWEEP":
        return "Sweep candle", ts, "H1", ts + pd.Timedelta(minutes=cfg.H1_BAR_MINUTES)
    if st in ("M15_CISD", "ENTRY_READY"):
        label = "CISD candle" if st == "M15_CISD" else "Entry candle"
        return label, ts - pd.Timedelta(minutes=cfg.M15_BAR_MINUTES), "M15", ts
    if st in _TRADE_LABELS:
        minutes = 1 if trade_tf == "M1" else cfg.M15_BAR_MINUTES
        return _TRADE_LABELS[st], ts, trade_tf, ts + pd.Timedelta(minutes=minutes)
    if st == "INVALIDATED":
        return "Invalidated at", ts, None, ts
    return None, None, None, ts


def _alert_gate(known_at, protected: bool, now):
    """Return (allowed, late_minutes). ``late_minutes`` is set for catch-up alerts."""
    age = (pd.Timestamp(now) - pd.Timestamp(known_at)).total_seconds() / 60.0
    stale = age > float(cfg.ALERT_MAX_EVENT_AGE_MINUTES)
    if protected:
        cap = float(cfg.ALERT_PROTECTED_MAX_AGE_MINUTES)
        allowed = cap <= 0 or age <= cap
    else:
        allowed = not stale
    return allowed, (age if stale else None)


def _emit(store: SetupStore, sid: str, state, t, fields: dict, note, chats: list[int], *,
          protected: bool = False, now=None, trade_tf: str = "M15") -> tuple[int, bool]:
    """Persist one lifecycle event and queue its alert when it is fresh enough.

    Returns (alerts_enqueued, suppressed_as_stale). The state transition is
    always recorded, so a suppressed event is never re-evaluated or replayed.
    Each recipient's body is rendered in that chat's display timezone
    (prefs:display_tz, ADR-046), falling back to cfg.ALERT_DISPLAY_TZ.
    """
    fields = {k: v for k, v in fields.items() if v is not None}
    row = store.get(sid) or {}
    label, candle_open, tf, known_at = _event_meta(state, t, trade_tf)
    allowed, late = _alert_gate(known_at, protected, now if now is not None else _utc_now())
    merged = dict(row)
    merged.update(fields)
    merged["setup_id"] = sid
    merged["notification_id"] = hashlib.sha1(
        f"{sid}|{state.value}|{norm_time(t) or str(t)}".encode("utf-8")
    ).hexdigest()[:12].upper()
    if label and candle_open is not None:
        merged["event_label"] = label
        merged["event_time"] = norm_time(candle_open)
        merged["event_tf"] = tf
    if late is not None:
        merged["late_minutes"] = late
    deliver = bool(chats) and allowed
    # No chat_id/body are passed to advance(); enqueue remains explicit.
    accepted = store.advance(sid, state, event_time=t, **fields)
    enqueued = 0
    if accepted and deliver and not bool(row.get("seeded")):
        for cid in chats:
            body = render_notification(merged, state.value, note,
                                       zone=display_zone_for(store, cid))
            if store.enqueue(sid, state.value, t, cid, body):
                enqueued += 1
    suppressed = bool(accepted and chats and not allowed and not bool(row.get("seeded")))

    # Emit lifecycle event for subscribers (webhooks, dashboard, etc.)
    if accepted:
        bus.emit(Events.LIFECYCLE, {
            "setup_id": sid,
            "symbol": merged.get("symbol"),
            "direction": merged.get("direction"),
            "state": str(getattr(state, "value", state)),
            "event_time": norm_time(t),
            "fields": fields,
            "note": note,
            "protected": protected,
            "delivered": deliver,
            "suppressed": suppressed,
        })

    return enqueued, suppressed


def _protected_ids(symbol: str, result, h4: pd.DataFrame) -> tuple[set[str], str]:
    """OBs whose alerts are never dropped as stale, plus the reversal bias used.

    Normal market -> the newest two OBs. Reversal (daily rejection + H4 break,
    as defined by strategy.reversal) -> newest bullish + newest bearish OB.
    """
    bias = "NONE"
    try:
        if cfg.REVERSAL_ALLOWED and h4 is not None and len(h4):
            d1 = _drop_forming(get_candles(symbol, "D1", 100), "D1")
            if not d1.empty:
                as_of = pd.Timestamp(h4.iloc[-1]["time"]) + pd.Timedelta(minutes=cfg.H4_BAR_MINUTES)
                bias = detect_reversal_bias(
                    d1, h4, as_of_time=as_of,
                    expiry_days=cfg.DAILY_REVERSAL_EXPIRY_DAYS,
                    ext_lookback=cfg.EXTERNAL_SWING_LOOKBACK,
                ).bias
    except Exception:
        logger.exception("reversal check skipped for %s", symbol)
        bias = "NONE"
    ids = select_protected_setup_ids(symbol, list(getattr(result, "traces", []) or []),
                                     reversal_bias=bias)
    return ids, str(bias)


# ============================================================
# RECORD
# ============================================================
def _record(symbol: str, result, h4, m15, store: SetupStore, *,
            notify: bool = True) -> int:
    """Persist trace events; notification fan-out can be explicitly suppressed."""
    chats = alert_chat_ids(store) if notify else []
    enqueued = 0
    suppressed = 0
    protected: set[str] = set()
    if chats:
        protected, _bias = _protected_ids(symbol, result, h4)
    for trace in result.traces:
        if trace.confirmation_time is None:
            continue
        sid = make_setup_id(symbol, trace.direction, trace.ob_time, trace.confirmation_time)
        store.upsert_setup(
            sid,
            symbol=symbol,
            direction=trace.direction,
            poi_type=trace.poi_type,
            ob_time=norm_time(trace.ob_time),
            ob_confirmation_time=norm_time(trace.confirmation_time),
            ob_high=float(trace.ob_high),
            ob_low=float(trace.ob_low),
            tracking_tier=getattr(trace, "tracking_tier", "HOT"),
            cisd_time=norm_time(getattr(getattr(trace, "signal", None), "cisd", None).cisd_bar_time)
            if getattr(getattr(trace, "signal", None), "cisd", None) is not None else None,
            market_regime=getattr(getattr(trace, "signal", None), "market_regime", None),
            signal_score=getattr(getattr(trace, "signal", None), "quality_score", None),
            news_risk=getattr(getattr(trace, "signal", None), "news_risk", None),
            news_context=getattr(getattr(trace, "signal", None), "news_context", None),
        )
        trace_signal = getattr(trace, "signal", None)
        suppress_signal = bool(
            trace_signal is not None and (
                (getattr(cfg, "NEWS_BLOCK_ENABLED", False)
                 and getattr(trace_signal, "news_risk", "") == "BLOCKED")
                or float(getattr(trace_signal, "quality_score", 0.0) or 0.0)
                < getattr(cfg, "SIGNAL_MIN_SCORE", 0)
            )
        )
        for state, t, fields, note in sorted(_trace_events(trace, h4, m15),
                                             key=lambda e: e[1]):
            # Once an entry alert has really been sent, its outcome is always
            # reported, however long the bot was away.
            followed = (sid in protected) or store.has_alert(sid, SetupState.ENTRY_READY.value)
            event_chats = chats
            if suppress_signal and state in {
                SetupState.M15_CISD, SetupState.ENTRY_READY,
                SetupState.ENTRY_TRIGGERED, SetupState.TARGET_50_PERCENT,
                SetupState.TARGET_HIT, SetupState.STOP_LOSS_HIT,
            }:
                # Persist lifecycle events, but do not publish a filtered signal
                # or subsequent chart-touch outcomes for a signal never issued.
                event_chats = []
            sent, dropped = _emit(store, sid, state, t, fields, note, event_chats,
                                  protected=followed)
            enqueued += sent
            suppressed += int(dropped)
    if suppressed:
        print(f"  [{symbol}] {suppressed} stale event(s) recorded silently "
              f"(older than {cfg.ALERT_MAX_EVENT_AGE_MINUTES} min, not a protected OB).", flush=True)
    return enqueued


# ============================================================
# ORPHAN RECONCILIATION
# ============================================================
def _reconcile_orphaned_setups(symbol: str, result, store: SetupStore) -> int:
    """Invalidate non-terminal setups the pipeline no longer tracks.

    Market-based reconciliation (deliberately NO time-based expiry): the
    pipeline only re-evaluates OBs inside its H4 scan window (~500 bars, ~83
    days). A setup whose OB has fallen outside that window is never re-emitted
    as a trace, so a market break that happened after it was persisted is never
    recorded and the row lingers as "active" forever (the stale-setup replay
    bug). Here we walk deep closed H4 history from each orphan's OB time and
    apply the exact invalidation rule used by the pipeline -- a close beyond the
    STORED zone (close < ob.low for bullish, close > ob.high for bearish). If
    the market confirmed the break, transition to INVALIDATED silently; if the
    zone is still intact the setup remains live, however old it is.

    Returns the number of setups invalidated.
    """
    if result is None or not getattr(result, "traces", None):
        return 0
    # Match by zone identity (direction + OB time), not the full setup_id: the
    # pipeline recomputes confirmation_time each scan, so a re-anchored OB keeps
    # its zone identity even when its setup_id hash changes. Matching by the
    # zone avoids falsely orphaning a row the pipeline still tracks.
    tracked: set[tuple[str, str]] = {
        (str(t.direction).upper(), norm_time(t.ob_time) or "")
        for t in result.traces if t.confirmation_time is not None
    }
    orphans = [
        r for r in store.active_setups(symbol)
        if (str(r.get("direction", "")).upper(), norm_time(r.get("ob_time")) or "")
        not in tracked
    ]
    if not orphans:
        return 0

    try:
        ob_times = [pd.Timestamp(r["ob_time"]) for r in orphans if r.get("ob_time")]
        if not ob_times:
            return 0
        start = min(ob_times) - pd.Timedelta(days=2)
        end = pd.Timestamp(datetime.now(timezone.utc))
        deep = _drop_forming(
            get_candles(symbol, "H4", 6000, start_date=start.to_pydatetime(),
                        end_date=end.to_pydatetime()), "H4"
        )
    except Exception:
        logger.exception("%s: orphan reconciliation history fetch failed", symbol)
        return 0
    if deep is None or deep.empty:
        return 0

    invalidated = 0
    for row in orphans:
        sid = row["setup_id"]
        try:
            ob_time = pd.Timestamp(row["ob_time"])
            is_bull = str(row.get("direction", "")).upper() == "BULLISH"
            ob_high = float(row.get("ob_high") or 0.0)
            ob_low = float(row.get("ob_low") or 0.0)
        except (TypeError, ValueError):
            continue
        hit = None
        for c in deep[deep["time"] >= ob_time].itertuples():
            if (is_bull and c.close < ob_low) or (not is_bull and c.close > ob_high):
                hit = c
                break
        if hit is None:
            # Zone never broken: keep it live. No time-based expiry.
            continue
        accepted = store.advance(
            sid, SetupState.INVALIDATED,
            event_time=pd.Timestamp(hit.time),
            exit_reason="H4_CLOSED_BEYOND_ZONE",
            exit_time=norm_time(hit.time),
        )
        if accepted:
            invalidated += 1
            bus.emit(Events.LIFECYCLE, {
                "setup_id": sid,
                "symbol": symbol,
                "direction": row.get("direction"),
                "state": SetupState.INVALIDATED.value,
                "event_time": norm_time(hit.time),
                "fields": {"exit_reason": "H4_CLOSED_BEYOND_ZONE"},
                "note": "Orphaned zone invalidated by market structure (beyond scan window).",
                "protected": False,
                "delivered": False,
                "suppressed": True,
            })
    if invalidated:
        print(f"  [{symbol}] reconciled {invalidated} orphaned setup(s) "
              f"invalidated by market structure.", flush=True)
    return invalidated


# ============================================================
# PUBLIC ENTRY POINT
# ============================================================
def process_symbol(symbol: str, scan_stage: str = "M15"):
    """Run historical bootstrap once, then use the normal adaptive scan stage."""
    sym = str(symbol).upper()
    stage = str(scan_stage).upper()
    store = get_store()
    if store is None:
        raise RuntimeError(f"{sym}: lifecycle database unavailable; refusing to report scan success")
    bootstrap = store.get_meta(_bootstrap_key(sym)) != "1"
    fetch_stage = "M15" if bootstrap else stage
    h4, h1, m15, d1 = _fetch(sym, fetch_stage)
    if h4.empty:
        raise RuntimeError(f"{sym}: insufficient closed H4 data")
    if fetch_stage in {"H1", "M15"} and h1.empty:
        raise RuntimeError(f"{sym}: insufficient closed H1 data for {fetch_stage} stage")
    if fetch_stage == "M15" and m15.empty:
        raise RuntimeError(f"{sym}: insufficient closed M15 data for bootstrap/M15 stage")
    reference_frame = m15 if not m15.empty else (h1 if not h1.empty else h4)
    ref = float(reference_frame.iloc[-1]["close"])
    pip = _effective_pip_size(sym, ref)
    result = run_pipeline_on_data(
        sym, h4, h1, m15, d1,
        pip_size=pip, sl_buffer=pip,
        regime_mode=cfg.REGIME_MODE, regime_at=cfg.REGIME_AT,
        filter_bad_arrays=cfg.FILTER_BAD_ARRAYS,
        allow_reversal_override=cfg.ALLOW_REVERSAL_OVERRIDE,
        min_target_rr=cfg.MIN_TARGET_RR, max_target_rr=cfg.MAX_TARGET_RR,
        max_setup_age_hours=cfg.MAX_SETUP_AGE_HOURS,
        max_entry_distance_pips=cfg.MAX_ENTRY_DISTANCE_PIPS,
    )

    # Compute deterministic context before lifecycle notification rendering so
    # the persisted alert rows and the published signal share identical facts.
    from strategy.market_regime import classify_market_regime
    from strategy.signal_scoring import score_signal
    from data.economic_calendar import signal_news_context
    regime = classify_market_regime(h4, getattr(cfg, "REGIME_LOOKBACK", 50))
    news = signal_news_context(store, sym)
    for signal in (result.signals or []):
        quality = score_signal(signal, regime, news)
        signal.quality_score = quality["score"]
        signal.quality_grade = quality["grade"]
        signal.market_regime = quality["regime"]
        signal.news_risk = quality["news_risk"]
        signal.news_context = "; ".join(
            f"{e.get('currency')} {e.get('title')} ({e.get('impact')})"
            for e in news.get("events", [])
        )[:500]

    # Bootstrap is a complete H4+H1+M15 historical reconciliation, never a
    # notification-producing scan. The marker is written only after all
    # persistence and seed-release work succeeds.
    try:
        _record(sym, result, h4, m15, store, notify=not bootstrap)
        _reconcile_orphaned_setups(sym, result, store)
        if bootstrap:
            _release_active_seeded_setups(sym, store)
            store.set_meta(_bootstrap_key(sym), "1")
            print(f"  [{sym}] historical bootstrap v2 completed silently.")
        from strategy.setup_identity import now_iso
        store.set_meta(f"health:last_scan:{sym}", now_iso())
    except Exception as exc:
        logger.exception("%s: lifecycle persistence/enqueue failed", sym)
        raise RuntimeError(
            f"{sym}: lifecycle persistence/enqueue failed: {type(exc).__name__}: {exc}"
        ) from exc

    # Filter live candidates only after lifecycle persistence. Context was
    # computed before _record so notification bodies can include the same score.
    result.signals = _filter_live_signals(
        result.signals, m15,
        max_setup_age_hours=cfg.MAX_SETUP_AGE_HOURS,
        max_entry_distance_pips=cfg.MAX_ENTRY_DISTANCE_PIPS,
        pip_size=pip,
    )
    pre_intelligence_count = len(result.signals or [])
    accepted = []
    for signal in (result.signals or []):
        cisd_time = getattr(getattr(signal, "cisd", None), "cisd_bar_time", None)
        if cisd_time is not None:
            store.update_signal_context(
                sym, cisd_time, market_regime=signal.market_regime,
                signal_score=signal.quality_score, news_risk=signal.news_risk,
                news_context=signal.news_context,
            )
        if news.get("risk") == "BLOCKED" and getattr(cfg, "NEWS_BLOCK_ENABLED", False):
            continue
        if signal.quality_score < getattr(cfg, "SIGNAL_MIN_SCORE", 0):
            continue
        accepted.append(signal)
    result.signals = accepted
    result.stage_counts["live_signals"] = len(result.signals)
    result.stage_counts["news_blocked_or_low_score"] = pre_intelligence_count - len(result.signals)

    # Emit scan complete event
    bus.emit(Events.SCAN_COMPLETE, {
        "symbol": sym,
        "stage": stage,
        "bootstrap": bootstrap,
        "traces_found": len(result.traces or []),
        "signals_generated": len(result.signals or []),
        "stage_counts": result.stage_counts,
    })

    # Emit signal events for each live signal
    for signal in (result.signals or []):
        bus.emit(Events.SIGNAL_GENERATED, {
            "symbol": sym,
            "direction": str(getattr(signal, "direction", "")),
            "entry_model": getattr(signal, "entry_model", None),
            "entry_price": float(getattr(signal, "entry_price", 0.0)),
            "sl_price": float(getattr(signal, "sl_price", 0.0)),
            "tp_price": float(getattr(signal, "tp_price", 0.0)),
            "rr": float(getattr(signal, "rr", 0.0)),
            "quality_score": float(getattr(signal, "quality_score", 0.0)),
            "quality_grade": getattr(signal, "quality_grade", "D"),
            "market_regime": getattr(signal, "market_regime", None),
            "news_risk": getattr(signal, "news_risk", None),
            "cisd_time": getattr(getattr(signal, "cisd", None), "cisd_bar_time", None),
        })

    return result