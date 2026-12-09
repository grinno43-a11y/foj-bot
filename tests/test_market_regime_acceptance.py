import pandas as pd
import pytest

from strategy.market_regime import classify_market_regime


def _frame(closes, widths=None):
    widths = widths or [0.2] * len(closes)
    return pd.DataFrame({
        "high": [price + width / 2 for price, width in zip(closes, widths)],
        "low": [price - width / 2 for price, width in zip(closes, widths)],
        "close": closes,
    })


def test_regime_classifier_detects_up_down_and_range_deterministically():
    up = [100 + i * 0.2 for i in range(60)]
    down = [112 - i * 0.2 for i in range(60)]
    ranging = [100 + (0.03 if i % 2 else -0.03) for i in range(60)]

    assert classify_market_regime(_frame(up), 50)["regime"] == "TREND_UP"
    assert classify_market_regime(_frame(down), 50)["regime"] == "TREND_DOWN"
    assert classify_market_regime(_frame(ranging), 50)["regime"] == "RANGING"
    assert classify_market_regime(_frame(up), 50) == classify_market_regime(_frame(up), 50)


def test_regime_classifier_detects_volatility_expansion():
    closes = [100.0] * 60
    widths = [0.2] * 50 + [3.0] * 10
    result = classify_market_regime(_frame(closes, widths), 60)
    assert result["regime"] == "HIGH_VOLATILITY"
    assert result["atr_ratio"] >= 1.65


def test_regime_classifier_returns_unknown_for_insufficient_or_invalid_data():
    assert classify_market_regime(_frame([100.0] * 19)) == {
        "regime": "UNKNOWN", "slope": 0.0, "atr_ratio": 1.0
    }
    assert classify_market_regime(pd.DataFrame({"close": [1] * 30})) ["regime"] == "UNKNOWN"

    invalid = _frame([100.0] * 30)
    invalid.loc[10, "high"] = float("nan")
    assert classify_market_regime(invalid)["regime"] == "UNKNOWN"

    inverted = _frame([100.0] * 30)
    inverted.loc[10, "high"], inverted.loc[10, "low"] = 99.0, 101.0
    assert classify_market_regime(inverted)["regime"] == "UNKNOWN"


def test_regime_classifier_handles_bad_lookback_and_non_numeric_candles():
    frame = _frame([100.0 + i * 0.1 for i in range(30)])
    assert classify_market_regime(frame, "bad")["regime"] == "UNKNOWN"
    bad = frame.astype({"close": "object"}).copy()
    bad.loc[5, "close"] = "not-a-price"
    assert classify_market_regime(bad)["regime"] == "UNKNOWN"


