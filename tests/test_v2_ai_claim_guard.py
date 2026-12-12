from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest

pytest.importorskip("telegram")
pytest.importorskip("openai")

import bot.ai.handler as ai


def test_market_claim_without_read_tool_gets_notice():
    text = asyncio.run(ai._enforce_claim(
        messages=[], text="The win rate is 72% and EURUSD is trading at 1.08450.",
        chat_id=123, bot=None, tools_run=set(), tools_called=set(),
    ))
    assert "No live MT5 or SQLite database check was performed" in text


def test_market_claim_after_database_tool_is_not_flagged():
    text = asyncio.run(ai._enforce_claim(
        messages=[], text="Recorded win rate: 72%.",
        chat_id=123, bot=None, tools_run=set(),
        tools_called={"get_performance_stats"},
    ))
    assert "No live MT5 or SQLite database check was performed" not in text


def test_required_read_only_tools_are_registered():
    names = {item["function"]["name"] for item in ai.TOOLS}
    assert {"get_setup_history", "get_setup_timeline", "get_performance_stats",
            "get_economic_calendar"} <= names
    assert {"get_active_setups", "inspect_h4_order_blocks",
            "get_nearest_order_block", "get_current_quote",
            "get_setup_history", "get_setup_timeline", "get_performance_stats"} <= ai._MARKET_READ_TOOLS
    assert "trigger_scan" not in ai._MARKET_READ_TOOLS


def test_quote_formatter_reports_tick_freshness_and_never_calls_it_a_candle_close():
    result = ai._format_quote(json.dumps({
        "symbol": "EURUSD", "bid": 1.1, "ask": 1.1002, "last": None,
        "tick_time_utc": "2026-12-09T17:00:00+00:00", "age_seconds": 3.0,
        "fresh": True,
    }))
    assert "LIVE MT5 QUOTE" in result
    assert "Bid: 1.1" in result
    assert "Ask: 1.1002" in result
    assert "FRESH MT5 TICK" in result


def test_nearest_ob_formatter_returns_one_block_only():
    result = ai._format_nearest_ob(json.dumps({
        "symbol": "XAUUSD", "reference_price": 4200.0,
        "price_basis": "bid_ask_midpoint", "distance": 2.0,
        "eligible_count": 7, "tick_time_utc": "2026-12-09T17:00:00+00:00",
        "nearest": {
            "direction": "BULLISH", "type": "ORDER_BLOCK", "low": 4190.0,
            "high": 4195.0, "midpoint": 4192.5, "anchor_time": "2026-12-09T12:00:00",
            "confirmation_time": "2026-12-09T13:00:00", "status": "ACTIVE",
            "lifecycle_phase": "departed_awaiting_mitigation",
        },
    }))
    assert "NEAREST ELIGIBLE H4 ORDER BLOCK" in result
    assert "BULLISH" in result
    assert "Other eligible blocks: 6" in result
    assert result.count("ORDER BLOCK") == 1


def test_current_quote_tool_uses_direct_tick_path_only(monkeypatch):
    import data.market_data as market_data
    called = []
    monkeypatch.setattr(market_data, "get_current_tick", lambda symbol: called.append(symbol) or {
        "symbol": "EURUSD.a", "bid": 1.1, "ask": 1.1002, "last": 0,
        "time": datetime.now(timezone.utc).isoformat(),
    })
    result = json.loads(asyncio.run(ai._get_current_quote({"symbol": "EURUSD"})))
    assert called == ["EURUSD"]
    assert result["source"] == "MT5 symbol_info_tick"
    assert result["fresh"] is True
    assert result["bid"] == 1.1


def test_nearest_order_block_tool_returns_only_closest_active_zone(monkeypatch):
    import pandas as pd
    import data.market_data as market_data
    import strategy.ob_factory as ob_factory
    from strategy.ob_core import OBStatus

    now = datetime.now(timezone.utc)
    monkeypatch.setattr(market_data, "get_current_tick", lambda symbol: {
        "symbol": "EURUSD.a", "bid": 1.1, "ask": 1.1002, "last": 0,
        "time": now.isoformat(),
    })
    monkeypatch.setattr(market_data, "get_candles", lambda *args, **kwargs: pd.DataFrame([
        {"time": "2026-12-08T00:00:00", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0},
        {"time": "2026-12-08T04:00:00", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0},
        {"time": "2026-12-08T08:00:00", "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0},
    ]))

    def ob(low, high, index, status=OBStatus.ACTIVE):
        return SimpleNamespace(
            status=status, low=low, high=high, midpoint=(low + high) / 2,
            direction=SimpleNamespace(value="BULLISH"), poi_type="ORDER_BLOCK",
            index=index, confirmation_index=index, departure_index=None,
            time="2026-12-08T00:00:00", confirmation_time="2026-12-08T04:00:00",
            departure_time=None,
        )

    class Scanner:
        def scan(self, frame):
            assert len(frame) == 2  # the forming H4 candle is excluded
            return [ob(1.0, 1.05, 1), ob(1.08, 1.12, 2), ob(1.2, 1.25, 3, OBStatus.MITIGATED)]

    monkeypatch.setattr(ob_factory, "get_ob_scanner", lambda: Scanner())
    result = json.loads(asyncio.run(ai._get_nearest_order_block({"symbol": "EURUSD"})))
    assert result["eligible_count"] == 2
    assert result["nearest"]["low"] == 1.08
    assert result["distance"] == 0


def test_scan_started_does_not_verify_market_claim():
    text = asyncio.run(ai._enforce_claim(
        messages=[], text="EURUSD is trading at 1.08450.",
        chat_id=123, bot=None, tools_run={"trigger_scan"},
        tools_called={"trigger_scan"},
    ))
    assert "No live MT5 or SQLite database check was performed" in text


def test_history_format_is_deterministic_and_escapes_untrusted_fields():
    result = ai._format_setup_history(json.dumps({"setups": [{
        "symbol": "<EURUSD>", "direction": "BULLISH", "state": "ACTIVE",
        "setup_id": "id-1", "is_active": True,
        "ob_low": 1.1, "ob_high": 1.2, "entry_price": 1.15,
        "sl_price": 1.0, "tp_price": 1.3, "rr": 2.0,
        "updated_at": "2026-01-01T00:00:00Z",
    }]}))
    assert "&lt;EURUSD&gt;" in result
    assert "FOJ RECORDED SETUP HISTORY" in result
    assert "Persisted setup records; not a candle-by-candle replay" in result
    assert "Tracking: active" in result
    assert "Recorded in FOJ:" in result
    assert "Trade plan:" in result

def test_history_format_normalizes_legacy_terminal_active_flag():
    result = ai._format_setup_history(json.dumps({"setups": [{
        "symbol": "EURUSD", "direction": "BULLISH", "state": "INVALIDATED",
        "setup_id": "id-terminal", "is_active": True,
        "ob_low": 1.1, "ob_high": 1.2, "entry_price": None,
        "sl_price": None, "tp_price": None, "rr": None,
        "first_seen": "2026-01-01T00:00:00Z",
        "ob_time": "2026-01-01T04:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }]}))
    assert "Tracking: inactive" in result
    assert "Recorded in FOJ:" in result
    assert "Last refreshed:" in result


def test_timeline_format_is_deterministic_and_escapes_event_payload():
    result = ai._format_setup_timeline(json.dumps({
        "setup_id": "setup-1",
        "events": [{"event_time": "2026-01-01T00:00:00Z",
                    "event_type": "CREATED", "payload": "<script>"}],
    }))
    assert "FOJ SETUP TIMELINE: setup-1" in result
    assert "&lt;script&gt;" in result


def test_performance_format_includes_lifecycle_disclaimer_and_metrics():
    result = ai._format_performance_stats(json.dumps({
        "total_setups": 10, "active_open": 2, "total_cisd": 8,
        "triggered": 6, "wins": 4, "losses": 2, "invalidated": 3,
        "missed_target": 1, "invalidated_before_fill": 2,
        "win_rate": 66.666, "net_r": 3.25,
        "average_rr_triggered": 2.1, "fill_rate": 75.0,
    }))
    assert "Setups: 10" in result
    assert "Wins: 4 | Losses: 2" in result
    assert "Net realized R: 3.25R" in result
    assert "not broker-executed P&L" in result


def test_performance_formatter_handles_malformed_values_without_crashing():
    result = ai._format_performance_stats(json.dumps({
        "total_setups": "not-a-number", "wins": None,
        "win_rate": "bad", "net_r": None,
    }))
    assert "Setups: 0" in result
    assert "Wins: 0 | Losses: 0" in result
    assert "Win rate: 0.0%" in result


def test_history_formatter_handles_non_object_json():
    assert "invalid response" in ai._format_setup_history("[]")


def test_timeline_formatter_handles_non_list_events():
    assert "invalid event list" in ai._format_setup_timeline(
        json.dumps({"setup_id": "x", "events": {}})
    )


def test_failed_mutation_tool_does_not_verify_persisted_claim():
    assert ai._claims_unrun_mutation(
        "I've updated your watchlist.", set(), {"watchlist_action"}
    ) is True


def test_successful_unrelated_mutation_does_not_verify_watchlist_claim():
    assert ai._claims_unrun_mutation(
        "I've updated your watchlist.", {"remember"}, {"remember"}
    ) is True


def test_successful_matching_mutation_verifies_claim():
    assert ai._claims_unrun_mutation(
        "I've updated your watchlist.", {"watchlist_action"}, {"watchlist_action"}
    ) is False


def test_quote_tool_cannot_verify_performance_claim():
    required = ai._market_claim_requirements("The win rate is 70%.")
    assert required["performance metrics"] == {"get_performance_stats"}
    assert "get_current_quote" not in required["performance metrics"]


def test_tool_result_failure_status_is_not_success():
    assert ai._tool_succeeded("remember", '{"status":"failed"}') is False
    assert ai._tool_succeeded("remember", '{"status":"saved"}') is True
