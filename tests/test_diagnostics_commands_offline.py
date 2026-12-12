import asyncio
from types import SimpleNamespace

import pandas as pd
import pytest

from bot import diagnostics_cmd
from bot.services import access_control


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append((text, kwargs))


class FakeStore:
    def recent_setups(self, symbol=None, limit=10):
        return [{"symbol": symbol or "EURUSD", "direction": "BEARISH", "state": "ENTRY_READY",
                 "is_active": True, "signal_score": 72, "market_regime": "TREND_DOWN",
                 "news_risk": "CLEAR", "setup_id": "id-1"}]


def make_update(user_id=123):
    message = FakeMessage()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=123, type="private"),
        effective_message=message,
    )
    return update, message


def make_context(args=None):
    return SimpleNamespace(args=args or [])


@pytest.fixture
def subscriber_access(monkeypatch):
    monkeypatch.setattr(access_control, "role_for_user",
                        lambda user_id: "subscriber" if user_id == 123 else "none")


def test_quality_uses_deterministic_score_ledger(monkeypatch, subscriber_access):
    signal = SimpleNamespace(
        instrument="EURUSD", direction="BEARISH", rr=5.0,
        ob=object(), h1_sweep=object(), cisd=object(),
        market_regime="TREND_DOWN", news_risk="CLEAR",
    )
    monkeypatch.setattr(diagnostics_cmd.state, "ACTIVE_SIGNALS", [signal])
    update, message = make_update()
    asyncio.run(diagnostics_cmd.quality_cmd(update, make_context()))
    text = message.replies[0][0]
    assert "SIGNAL QUALITY" in text
    assert "EURUSD" in text
    assert "Grade A" in text
    assert "not probability of profit" in text


def test_quality_falls_back_to_persisted_scores(monkeypatch, subscriber_access):
    monkeypatch.setattr(diagnostics_cmd.state, "ACTIVE_SIGNALS", [])
    monkeypatch.setattr(diagnostics_cmd, "get_store", lambda: FakeStore())
    update, message = make_update()
    asyncio.run(diagnostics_cmd.quality_cmd(update, make_context(["EURUSD"])))
    assert "Persisted setup scores" in message.replies[0][0]
    assert "Stored raw score" in message.replies[0][0]
    assert "72.0" in message.replies[0][0]


def test_regime_uses_closed_h4_candles(monkeypatch, subscriber_access):
    monkeypatch.setattr(diagnostics_cmd.cfg, "ALL_PAIRS", ["EURUSD"])
    frame = pd.DataFrame({"high": [2.0] * 25, "low": [1.0] * 25, "close": [1.5] * 25})
    seen = {}
    monkeypatch.setattr("data.market_data.get_candles", lambda *a, **k: frame)
    monkeypatch.setattr(diagnostics_cmd, "get_store", lambda: None)
    from strategy import market_regime
    original = market_regime.classify_market_regime
    def capture(data, lookback=50):
        seen["length"] = len(data)
        return original(data, lookback)
    monkeypatch.setattr(market_regime, "classify_market_regime", capture)
    update, message = make_update()
    asyncio.run(diagnostics_cmd.regime_cmd(update, make_context(["EURUSD"])))
    assert seen["length"] == 24
    assert "MARKET REGIME" in message.replies[0][0]
    assert "closed H4 candles only" in message.replies[0][0]
