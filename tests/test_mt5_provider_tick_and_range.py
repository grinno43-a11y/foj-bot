from datetime import datetime, timezone
from types import SimpleNamespace
import importlib
import sys
import types

import pytest

# The provider module imports the native MT5 package on Windows and the RPyC
# bridge elsewhere. Supply only its constants for these isolated unit tests;
# every network-facing MT5 call is monkeypatched below.
_mt5_stub = types.ModuleType("MetaTrader5")
for _index, _name in enumerate(("M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN1"), 1):
    setattr(_mt5_stub, f"TIMEFRAME_{_name}", _index)
_mt5_stub.SYMBOL_TRADE_MODE_DISABLED = 0
sys.modules.setdefault("MetaTrader5", _mt5_stub)

from data.providers import mt5_provider


def _provider(monkeypatch):
    provider = mt5_provider.MT5Provider()
    monkeypatch.setattr(provider, "initialize", lambda: None)
    monkeypatch.setattr(provider, "resolve_symbol", lambda symbol: "EURUSD.a")
    monkeypatch.setattr(provider, "health_check", lambda: True)
    monkeypatch.setattr(mt5_provider.mt5, "symbol_select", lambda *args: True, raising=False)
    return provider


def test_get_candles_converts_aware_boundaries_to_utc(monkeypatch):
    provider = _provider(monkeypatch)
    captured = {}

    def copy_rates_range(symbol, timeframe, start, end):
        captured.update(symbol=symbol, start=start, end=end)
        return [{"time": 1796835600, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "tick_volume": 10}]

    monkeypatch.setattr(mt5_provider.mt5, "copy_rates_range", copy_rates_range, raising=False)
    provider.get_candles(
        "EURUSD", "H4", 500,
        start_date=datetime.fromisoformat("2026-12-09T10:00:00+01:00"),
        end_date=datetime.fromisoformat("2026-12-09T18:00:00+01:00"),
    )
    assert captured["start"] == datetime(2026, 12, 9, 9, 0)
    assert captured["end"] == datetime(2026, 12, 9, 17, 0)


def test_get_candles_rejects_only_one_date_boundary(monkeypatch):
    provider = _provider(monkeypatch)
    with pytest.raises(ValueError, match="supplied together"):
        provider.get_candles("EURUSD", "H4", 500, start_date=datetime.now(timezone.utc))


def test_get_candles_rejects_reversed_date_range(monkeypatch):
    provider = _provider(monkeypatch)
    with pytest.raises(ValueError, match="earlier"):
        provider.get_candles(
            "EURUSD", "H4", 500,
            start_date=datetime(2026, 12, 10, tzinfo=timezone.utc),
            end_date=datetime(2026, 12, 9, tzinfo=timezone.utc),
        )


def test_get_tick_uses_mt5_tick_not_candle_close(monkeypatch):
    provider = _provider(monkeypatch)
    epoch = 1796835600
    tick = SimpleNamespace(
        bid=1.10001, ask=1.10003, last=1.10002, volume=12,
        time=epoch, time_msc=epoch * 1000,
    )
    monkeypatch.setattr(mt5_provider.mt5, "symbol_info_tick", lambda symbol: tick, raising=False)
    result = provider.get_tick("EURUSD")
    assert result["symbol"] == "EURUSD.a"
    assert result["bid"] == 1.10001
    assert result["ask"] == 1.10003
    assert result["last"] == 1.10002
    assert result["time"] == datetime.fromtimestamp(epoch, timezone.utc).isoformat()
