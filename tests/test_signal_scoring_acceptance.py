from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from strategy.signal_scoring import score_signal


def signal(**overrides):
    values = {
        "rr": 4.0,
        "direction": SimpleNamespace(value="BULLISH"),
        "ob": object(),
        "h1_sweep": object(),
        "cisd": object(),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_score_preserves_v2_weights_and_exposes_auditable_components():
    result = score_signal(signal(), {"regime": "TREND_UP"}, {"risk": "CLEAR"})
    assert result["score"] == 76.0
    assert result["raw_score"] == 76.0
    assert result["grade"] == "B"
    assert result["components"] == {
        "risk_reward": 16.0, "order_block": 15.0, "h1_sweep": 15.0,
        "m15_cisd": 15.0, "market_regime": 15.0, "news_context": 0.0,
    }
    assert sum(result["components"].values()) == result["raw_score"]
    assert result["rules_version"] == "foj-v2.2"
    assert result["max_score"] == 80.0
    assert result["score_percent"] == 95.0


@pytest.mark.parametrize(("direction", "regime", "points", "reason"), [
    ("BULLISH", "TREND_UP", 15.0, "direction_aligned_trend"),
    ("BEARISH", "TREND_DOWN", 15.0, "direction_aligned_trend"),
    ("BULLISH", "TREND_DOWN", 5.0, "trend_present_but_not_aligned"),
    ("BEARISH", "TREND_UP", 5.0, "trend_present_but_not_aligned"),
    ("BULLISH", "RANGING", 8.0, "ranging_regime"),
    ("BULLISH", "HIGH_VOLATILITY", 0.0, "regime_unknown_or_high_volatility"),
])
def test_regime_points_are_direction_aware(direction, regime, points, reason):
    result = score_signal(signal(direction=direction), {"regime": regime}, {"risk": "UNAVAILABLE"})
    assert result["components"]["market_regime"] == points
    assert result["regime_reason"] == reason


@pytest.mark.parametrize(("risk", "expected"), [
    ("CLEAR", 5.0), ("ELEVATED", -12.0), ("BLOCKED", -30.0),
    ("UNAVAILABLE", 0.0), ("unknown-provider-state", 0.0),
])
def test_news_risk_is_reported_but_does_not_change_technical_score_by_default(risk, expected):
    expected = 0.0
    result = score_signal(signal(), {"regime": "UNKNOWN"}, {"risk": risk})
    assert result["components"]["news_context"] == expected
    assert result["news_risk"] == (risk if risk in {"CLEAR", "ELEVATED", "BLOCKED", "UNAVAILABLE"} else "UNAVAILABLE")


@pytest.mark.parametrize("rr", [None, "not-a-number", float("nan"), float("inf"), -4, True])
def test_malformed_or_negative_rr_never_produces_nonfinite_points(rr):
    result = score_signal(signal(rr=rr), None, None)
    assert result["components"]["risk_reward"] == 0.0
    assert math.isfinite(result["score"])


def test_score_is_clamped_and_grade_bands_are_deterministic():
    # Technical score excludes news; the theoretical maximum is 80.
    perfect = score_signal(signal(rr=100), {"regime": "TREND_UP"}, {"risk": "CLEAR"})
    assert perfect["raw_score"] == 80.0
    assert perfect["score"] == 80.0
    assert perfect["max_score"] == 80.0
    assert perfect["score_percent"] == 100.0
    assert perfect["grade"] == "A"

    no_evidence = score_signal(signal(rr=0, ob=None, h1_sweep=None, cisd=None),
                               {"regime": "UNKNOWN"}, {"risk": "BLOCKED"})
    assert no_evidence["raw_score"] == 0.0
    assert no_evidence["score"] == 0.0
    assert no_evidence["grade"] == "D"
    assert no_evidence["score_percent"] == 0.0


def test_malformed_context_objects_are_safe_and_neutral():
    result = score_signal(signal(), ["not", "a", "mapping"], object())
    assert result["regime"] == "UNKNOWN"
    assert result["news_risk"] == "UNAVAILABLE"
    assert result["components"]["market_regime"] == 0.0
    assert result["components"]["news_context"] == 0.0


def test_grade_cutoffs_cover_b_and_c_bands():
    grade_b = score_signal(signal(rr=5.0), {"regime": "UNKNOWN"}, {"risk": "UNAVAILABLE"})
    assert grade_b["score"] == 65.0
    assert grade_b["grade"] == "B"

    grade_c = score_signal(signal(rr=5.0, cisd=None),
                           {"regime": "UNKNOWN"}, {"risk": "UNAVAILABLE"})
    assert grade_c["score"] == 50.0
    assert grade_c["grade"] == "C"
