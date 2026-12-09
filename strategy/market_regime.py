"""Deterministic market-regime classification from closed OHLC candles.

The caller is responsible for supplying closed candles only.  This module is
pure: it does not fetch market data, inspect the current forming candle, or
consult an LLM.
"""
from __future__ import annotations

import math


def _unknown() -> dict:
    return {"regime": "UNKNOWN", "slope": 0.0, "atr_ratio": 1.0}


def classify_market_regime(candles, lookback: int = 50) -> dict:
    """Classify the supplied closed OHLC window deterministically.

    At least 20 valid bars are required.  A minimum 20-bar window is retained
    even when a smaller lookback is configured; larger lookbacks use their
    requested trailing window.  Invalid or incomplete data returns UNKNOWN
    rather than raising or manufacturing a regime.
    """
    if candles is None:
        return _unknown()
    try:
        window = max(20, int(lookback))
        if len(candles) < 20:
            return _unknown()
        frame = candles.tail(window).copy()
        required = {"high", "low", "close"}
        if not required.issubset(frame.columns) or len(frame) < 20:
            return _unknown()
        highs = [float(x) for x in frame["high"]]
        lows = [float(x) for x in frame["low"]]
        closes = [float(x) for x in frame["close"]]
    except (TypeError, ValueError, AttributeError, OverflowError):
        return _unknown()

    values = highs + lows + closes
    if (not values or any(not math.isfinite(x) for x in values)
            or closes[-1] == 0 or any(high < low for high, low in zip(highs, lows))):
        return _unknown()

    tr = []
    for i in range(1, len(closes)):
        tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]),
                      abs(lows[i] - closes[i - 1])))
    if len(tr) < 10:
        return _unknown()

    current_atr = sum(tr[-10:]) / 10
    baseline = sum(tr) / len(tr)
    atr_ratio = current_atr / baseline if baseline > 0 else 1.0
    n = len(closes)
    x_mean = (n - 1) / 2
    y_mean = sum(closes) / n
    denom = sum((i - x_mean) ** 2 for i in range(n))
    slope = (sum((i - x_mean) * (value - y_mean)
                 for i, value in enumerate(closes)) / denom if denom else 0.0)
    normalized_slope = slope * n / abs(closes[-1])

    if atr_ratio >= 1.65:
        regime = "HIGH_VOLATILITY"
    elif normalized_slope >= 0.0015:
        regime = "TREND_UP"
    elif normalized_slope <= -0.0015:
        regime = "TREND_DOWN"
    else:
        regime = "RANGING"
    return {"regime": regime, "slope": normalized_slope, "atr_ratio": atr_ratio}
