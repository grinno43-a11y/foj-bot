from types import SimpleNamespace

import pytest

from bot.ai.intelligence import build_signal_intelligence


class FakeStore:
    def recent_setups(self, symbol=None, limit=10):
        assert symbol == "EURUSD"
        assert limit == 10
        return [{
            "setup_id": "setup-1", "symbol": "EURUSD", "direction": "BULLISH",
            "state": "ACTIVE", "is_active": 1, "rr": 2.0,
            "signal_score": 72.0, "market_regime": "TREND_UP",
            "news_risk": "CLEAR", "news_context": "USD event later",
            "private_unrelated_column": "must not leak",
        }]

    def performance_stats(self, symbol=None):
        assert symbol == "EURUSD"
        return {
            "total_setups": 8, "wins": 3, "losses": 2,
            "win_rate": 60.0, "net_r": 4.0,
            "disclaimer": "SQLite chart-touch lifecycle metrics; not broker-executed P&L.",
            "internal_debug": "must not leak",
        }


class BrokenStore:
    def recent_setups(self, symbol=None, limit=10):
        raise RuntimeError("db offline")


def _signal(**overrides):
    values = {
        "instrument": "EURUSD", "direction": SimpleNamespace(value="BULLISH"),
        "setup_model": "H4_OB_MITIGATION", "entry_model": "OB",
        "entry_price": 1.10, "sl_price": 1.09, "tp_price": 1.12,
        "rr": 2.0, "ob": object(), "h1_sweep": object(), "cisd": object(),
        "quality_score": 73.0, "quality_grade": "B",
        "market_regime": "TREND_UP", "news_risk": "CLEAR",
        "news_context": "No imminent high-impact event",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_signal_intelligence_returns_deterministic_component_ledger_and_sources():
    payload = build_signal_intelligence(
        "eurusd", [_signal(), _signal(instrument="GBPUSD")], FakeStore(),
        {"status": "synced", "risk": "CLEAR", "events": []},
    )
    assert payload["status"] == "evidence_returned"
    assert len(payload["active_signal_snapshots"]) == 1
    active = payload["active_signal_snapshots"][0]
    assert active["score_ledger"] == {
        "risk_reward": 8.0, "order_block": 15.0, "h1_sweep": 15.0,
        "m15_cisd": 15.0, "market_regime": 15.0, "news_context": 0.0,
    }
    assert active["recomputed_score"] == 68.0
    assert active["score_matches_recomputed"] is False
    assert active["rules_version"] == "foj-v2.2"
    assert payload["persisted_setup_records"][0]["setup_id"] == "setup-1"
    assert "private_unrelated_column" not in payload["persisted_setup_records"][0]
    assert payload["symbol_performance"]["wins"] == 3
    assert "not broker-executed P&L" in payload["symbol_performance"]["disclaimer"]
    assert "internal_debug" not in payload["symbol_performance"]
    assert payload["calendar_context"]["status"] == "synced"
    assert payload["scope"]["live_quote_fetched"] is False


def test_signal_intelligence_does_not_invent_active_or_persisted_setups():
    payload = build_signal_intelligence("EURUSD", [], None)
    assert payload["status"] == "no_matching_setup_evidence"
    assert payload["active_signal_snapshots"] == []
    assert payload["persisted_setup_records"] == []
    assert payload["symbol_performance"] is None
    assert payload["storage_status"] == "unavailable"


def test_signal_intelligence_keeps_calendar_unavailable_explicit():
    payload = build_signal_intelligence(
        "EURUSD", [], FakeStore(),
        {"status": "unavailable", "reason": "calendar_stale",
         "message": "No no-news conclusion can be made."},
    )
    assert payload["calendar_context"]["status"] == "unavailable"
    assert payload["calendar_context"]["reason"] == "calendar_stale"


def test_signal_intelligence_reports_storage_errors_without_crashing():
    payload = build_signal_intelligence("EURUSD", [_signal()], BrokenStore())
    assert payload["status"] == "evidence_returned"
    assert payload["storage_status"] == "partial_error:RuntimeError"
    assert payload["persisted_setup_records"] == []
    assert payload["symbol_performance"] is None


def test_signal_intelligence_requires_symbol():
    assert build_signal_intelligence("", []) == {"error": "A symbol is required."}


def test_signal_intelligence_recomputed_score_disagreement_is_visible():
    payload = build_signal_intelligence("EURUSD", [_signal(quality_score=80.0)])
    active = payload["active_signal_snapshots"][0]
    assert active["score_matches_recomputed"] is False
    assert active["quality_score"] == 80.0
    assert active["recomputed_score"] == 68.0
    assert active["score_percent"] == 85.0


def test_signal_intelligence_handles_malformed_signal_fields():
    malformed = _signal(rr=float("nan"), market_regime="not-a-regime", news_risk="bad")
    payload = build_signal_intelligence("EURUSD", [malformed])
    active = payload["active_signal_snapshots"][0]
    assert active["recomputed_score"] == 45.0
    assert active["score_max"] == 80.0
    assert active["score_percent"] == 56.2
    assert active["market_regime_at_signal"] == "UNKNOWN"
    assert active["raw_regime_context"] == "NOT-A-REGIME"


def test_signal_intelligence_is_read_only_and_does_not_refresh_market_data():
    payload = build_signal_intelligence("EURUSD", [_signal()])
    assert payload["scope"]["live_quote_fetched"] is False
    assert payload["scope"]["forming_candle_used"] is False
    assert "does not refresh quotes" in payload["active_signal_snapshots"][0]["evidence_timestamp_note"]


def test_signal_intelligence_sanitizes_non_finite_persisted_metrics():
    class NonFiniteStore(FakeStore):
        def performance_stats(self, symbol=None):
            return {"total_setups": 1, "net_r": float("nan")}

    payload = build_signal_intelligence("EURUSD", [], NonFiniteStore())
    assert payload["symbol_performance"]["net_r"] is None
