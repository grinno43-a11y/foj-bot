"""Transparent deterministic signal-quality scoring; no LLM participation.

The component weights intentionally preserve the V2 scoring contract.  The
returned component ledger makes every awarded or deducted point auditable.
"""
from __future__ import annotations

import math
from collections.abc import Mapping

import strategy.config as cfg


_SCORE_MAX = float(cfg.SIGNAL_SCORE_MAX)
_GRADE_THRESHOLDS = ((80.0, "A"), (65.0, "B"), (50.0, "C"), (0.0, "D"))
_VALID_REGIMES = {"TREND_UP", "TREND_DOWN", "RANGING", "HIGH_VOLATILITY", "UNKNOWN"}
_VALID_NEWS_RISKS = {"CLEAR", "ELEVATED", "BLOCKED", "UNAVAILABLE"}


def _number(value) -> float:
    """Return a finite non-negative number; malformed values become zero."""
    if isinstance(value, bool):
        return 0.0
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return result if math.isfinite(result) else 0.0


def _context_value(context, key: str, default: str) -> str:
    if not isinstance(context, Mapping):
        return default
    try:
        value = str(context.get(key, default) or default).strip().upper()
    except Exception:
        return default
    return value or default


def score_signal(signal, regime: dict | None = None, news: dict | None = None) -> dict:
    """Score one signal from deterministic, inspectable evidence.

    Weights: R:R up to 20; OB, H1 sweep and M15 CISD 15 each; regime up to 15.
    News is excluded from the technical score by default and is reported separately.
    When explicitly enabled, the legacy news contribution is +5/0/-12/-30. Unknown or
    malformed context earns no context points and never crashes the scanner.
    A grade is a quality band, not a probability of profit.
    """
    rr = max(0.0, _number(getattr(signal, "rr", 0.0)))
    rr_points = min(20.0, rr * 4.0)

    ob_points = 15.0 if getattr(signal, "ob", None) is not None else 0.0
    sweep_points = 15.0 if getattr(signal, "h1_sweep", None) is not None else 0.0
    cisd_points = 15.0 if getattr(signal, "cisd", None) is not None else 0.0

    direction_value = getattr(signal, "direction", "")
    direction = str(getattr(direction_value, "value", direction_value) or "").strip().upper()
    market_regime = _context_value(regime, "regime", "UNKNOWN")
    if market_regime not in _VALID_REGIMES:
        market_regime = "UNKNOWN"

    if ((direction == "BULLISH" and market_regime == "TREND_UP")
            or (direction == "BEARISH" and market_regime == "TREND_DOWN")):
        regime_points = 15.0
        regime_reason = "direction_aligned_trend"
    elif market_regime in {"TREND_UP", "TREND_DOWN"}:
        regime_points = 5.0
        regime_reason = "trend_present_but_not_aligned"
    elif market_regime == "RANGING":
        regime_points = 8.0
        regime_reason = "ranging_regime"
    else:
        regime_points = 0.0
        regime_reason = "regime_unknown_or_high_volatility"

    risk = _context_value(news, "risk", "UNAVAILABLE")
    if risk not in _VALID_NEWS_RISKS:
        risk = "UNAVAILABLE"
    news_points = ({"CLEAR": 5.0, "ELEVATED": -12.0,
                    "BLOCKED": -30.0, "UNAVAILABLE": 0.0}[risk]
                   if bool(getattr(cfg, "NEWS_SCORE_ENABLED", False)) else 0.0)

    components = {
        "risk_reward": round(rr_points, 1),
        "order_block": ob_points,
        "h1_sweep": sweep_points,
        "m15_cisd": cisd_points,
        "market_regime": regime_points,
        "news_context": news_points,
    }
    raw_score = round(sum(components.values()), 1)
    score = round(max(0.0, min(_SCORE_MAX, raw_score)), 1)
    score_percent = round((score / _SCORE_MAX) * 100.0, 1) if _SCORE_MAX else 0.0
    grade = next(label for threshold, label in _GRADE_THRESHOLDS if score >= threshold)

    return {
        "score": score,
        "score_percent": score_percent,
        "raw_score": raw_score,
        "max_score": _SCORE_MAX,
        "grade": grade,
        "regime": market_regime,
        "news_risk": risk,
        "components": components,
        "regime_reason": regime_reason,
        "rules_version": "foj-v2.2",
        "news_affects_score": bool(getattr(cfg, "NEWS_SCORE_ENABLED", False)),
    }
