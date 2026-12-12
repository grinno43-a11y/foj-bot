"""Deterministic, read-only evidence bundle for FOJ AI analysis.

This module does not fetch market data, mutate setup state, or make trading
recommendations. It joins the current in-memory signal snapshot with persisted
SQLite lifecycle evidence and an optional calendar snapshot supplied by the
caller. The language model may explain these facts, but cannot alter them.
"""
from __future__ import annotations

import math
from collections.abc import Mapping

from strategy.signal_scoring import score_signal


_SETUP_FIELDS = (
    "setup_id", "symbol", "direction", "state", "is_active", "rr",
    "entry_price", "sl_price", "tp_price", "signal_score", "market_regime",
    "news_risk", "news_context", "exit_reason", "first_seen", "updated_at",
)
_PERFORMANCE_FIELDS = (
    "total_setups", "total_cisd", "triggered", "wins", "losses",
    "invalidated", "win_rate", "net_r", "average_rr_triggered", "fill_rate",
    "resolved_setups", "expectancy_r", "profit_factor", "average_win_r",
    "average_loss_r", "max_drawdown_r", "max_win_streak", "max_loss_streak",
)


def _finite(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _pick(row, fields):
    if not isinstance(row, Mapping):
        return {}
    return {key: _json_safe(row.get(key)) for key in fields if key in row}


def _signal_evidence(signal) -> dict:
    direction = getattr(signal, "direction", "UNKNOWN")
    direction = getattr(direction, "value", direction)
    regime_input = str(getattr(signal, "market_regime", "UNKNOWN") or "UNKNOWN").upper()
    news_input = str(getattr(signal, "news_risk", "UNAVAILABLE") or "UNAVAILABLE").upper()
    ledger = score_signal(signal, {"regime": regime_input}, {"risk": news_input})
    stored_score = _finite(getattr(signal, "quality_score", None))
    return {
        "symbol": str(getattr(signal, "instrument", "") or "").upper(),
        "direction": str(direction).upper(),
        "setup_model": str(getattr(signal, "setup_model", "") or ""),
        "entry_model": str(getattr(signal, "entry_model", "") or ""),
        "entry": _finite(getattr(signal, "entry_price", None)),
        "stop_loss": _finite(getattr(signal, "sl_price", None)),
        "take_profit": _finite(getattr(signal, "tp_price", None)),
        "rr": _finite(getattr(signal, "rr", None)),
        "quality_score": stored_score,
        "score_max": ledger["max_score"],
        "score_percent": ledger["score_percent"],
        "quality_grade": str(getattr(signal, "quality_grade", ledger["grade"])),
        "score_ledger": ledger["components"],
        "recomputed_score": ledger["score"],
        "score_matches_recomputed": (None if stored_score is None else abs(stored_score - ledger["score"]) < 0.11),
        "rules_version": ledger["rules_version"],
        "market_regime_at_signal": ledger["regime"],
        "news_risk_at_signal": ledger["news_risk"],
        "raw_regime_context": regime_input,
        "raw_news_risk_context": news_input,
        "news_context_at_signal": str(getattr(signal, "news_context", "") or "")[:500],
        "evidence_timestamp_note": "In-memory signal snapshot from the scanner; this tool does not refresh quotes or candles.",
    }


def build_signal_intelligence(symbol: str, active_signals, store=None,
                              calendar_snapshot: dict | None = None) -> dict:
    """Build a bounded symbol evidence bundle without making market claims."""
    symbol = str(symbol or "").strip().upper()
    if not symbol:
        return {"error": "A symbol is required."}

    active_rows = []
    for signal in list(active_signals or []):
        if str(getattr(signal, "instrument", "") or "").strip().upper() == symbol:
            try:
                active_rows.append(_signal_evidence(signal))
            except Exception as exc:
                active_rows.append({"symbol": symbol, "error": f"Could not score signal evidence: {type(exc).__name__}"})

    persisted_rows = []
    performance = None
    storage_status = "unavailable"
    if store is not None:
        storage_errors = []
        recent_method = getattr(store, "recent_setups", None)
        if callable(recent_method):
            try:
                recent = recent_method(symbol=symbol, limit=10)
                persisted_rows = [_pick(row, _SETUP_FIELDS) for row in (recent or [])[:10]]
            except Exception as exc:
                storage_errors.append(type(exc).__name__)
        stats_method = getattr(store, "performance_stats", None)
        if callable(stats_method):
            try:
                performance_raw = stats_method(symbol)
                performance = _pick(performance_raw, _PERFORMANCE_FIELDS)
                if isinstance(performance_raw, Mapping):
                    performance["disclaimer"] = performance_raw.get(
                        "disclaimer", "SQLite chart-touch lifecycle metrics; not broker-executed P&L."
                    )
            except Exception as exc:
                storage_errors.append(type(exc).__name__)
        if storage_errors:
            storage_status = "partial_error:" + ",".join(storage_errors)
        elif callable(recent_method) or callable(stats_method):
            storage_status = "available"
        else:
            storage_status = "unsupported_store_adapter"

    calendar = calendar_snapshot if isinstance(calendar_snapshot, dict) else {
        "status": "not_checked", "reason": "Calendar context was not supplied to this evidence request."
    }
    return _json_safe({
        "symbol": symbol,
        "status": "evidence_returned" if active_rows or persisted_rows else "no_matching_setup_evidence",
        "active_signal_snapshots": active_rows,
        "persisted_setup_records": persisted_rows,
        "symbol_performance": performance,
        "storage_status": storage_status,
        "calendar_context": calendar,
        "scope": {
            "live_quote_fetched": False,
            "forming_candle_used": False,
            "active_signal_meaning": "In-memory signal snapshot from the scanner, not a refreshed live quote or guaranteed current setup.",
            "persisted_record_meaning": "Recorded SQLite lifecycle state, not a simulated replay.",
            "performance_meaning": "Chart-touch lifecycle statistics, not broker-executed P&L.",
            "score_meaning": "Deterministic setup-quality score normalized to 100 from the active scoring maximum; a grade is not a probability of profit.",
        },
    })
