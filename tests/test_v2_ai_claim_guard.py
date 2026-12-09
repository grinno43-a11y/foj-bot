from __future__ import annotations

import asyncio
import json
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
            "get_setup_history", "get_setup_timeline", "get_performance_stats"} <= ai._MARKET_READ_TOOLS
    assert "trigger_scan" not in ai._MARKET_READ_TOOLS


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
