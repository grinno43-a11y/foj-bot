from __future__ import annotations

import asyncio
import importlib
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from data.setup_store import SetupStore
from strategy.setup_identity import SetupState
from strategy.market_regime import classify_market_regime
from strategy.signal_scoring import score_signal
from data.economic_calendar import normalize_event, signal_news_context


def _add_lifecycle(store, sid, symbol, rr, outcome=None, *, invalidation_reason=None,
                   market_regime="TREND_UP", news_risk="CLEAR"):
    store.upsert_setup(
        sid, symbol=symbol, direction="BULLISH", rr=rr,
        is_active=0 if outcome else 1,
        first_seen="2026-12-01T08:00:00",
        cisd_time="2026-12-01T08:15:00",
        market_regime=market_regime, signal_score=75.0, news_risk=news_risk,
    )
    # The first NEW_OB lifecycle event is emitted by the production scanner;
    # insert it here so the funnel fixture mirrors that persisted record.
    store._conn.execute(
        "INSERT INTO events(setup_id,event_type,event_time,created_at) VALUES(?,?,?,?)",
        (sid, "NEW_OB", "2026-12-01T07:00:00", "2026-12-01T07:00:00"),
    )
    for i, stage in enumerate((
        SetupState.OB_MITIGATED, SetupState.H1_SWEEP, SetupState.M15_CISD,
        SetupState.ENTRY_READY,
    ), start=1):
        store.advance(sid, stage, event_time=f"2026-12-01T0{i+7}:00:00")
    if outcome in {"TARGET_HIT", "STOP_LOSS_HIT"}:
        store.advance(sid, SetupState.ENTRY_TRIGGERED, event_time="2026-12-01T12:00:00")
        store.advance(sid, SetupState(outcome), event_time="2026-12-01T13:00:00")
    elif outcome == "INVALIDATED":
        store.advance(sid, SetupState.INVALIDATED,
                      event_time="2026-12-01T12:00:00",
                      exit_reason=invalidation_reason or "INVALIDATED_BEFORE_FILL")


def test_live_performance_metrics_and_stage_funnel():
    with tempfile.TemporaryDirectory() as tmp:
        store = SetupStore(Path(tmp) / "stats.sqlite3")
        try:
            _add_lifecycle(store, "win-1", "EURUSD", 2.5, "TARGET_HIT")
            _add_lifecycle(store, "loss-1", "EURUSD", 3.0, "STOP_LOSS_HIT",
                           market_regime="RANGING", news_risk="BLOCKED")
            _add_lifecycle(store, "miss-1", "GBPUSD", 1.8, "INVALIDATED",
                           invalidation_reason="MISSED_TARGET")
            _add_lifecycle(store, "active-1", "GBPUSD", 2.0)
            stats = store.performance_stats()
            assert stats["wins"] == 1
            assert stats["losses"] == 1
            assert stats["win_rate"] == 50.0
            assert stats["net_r"] == pytest.approx(1.5)
            assert stats["average_rr_triggered"] == pytest.approx(2.75)
            assert stats["triggered"] == 2
            assert stats["total_cisd"] == 4
            assert stats["fill_rate"] == pytest.approx(50.0)
            assert stats["missed_target"] == 1
            assert stats["active_open"] == 1
            assert "not broker-executed P&L" in stats["disclaimer"]
            funnel = store.stage_funnel("EURUSD")
            assert funnel["H4"]["NEW_OB"] == 2
            assert funnel["H4"]["OB_MITIGATED"] == 2
            assert funnel["H1"]["H1_SWEEP"] == 2
            assert funnel["M15"]["ENTRY_TRIGGERED"] == 2
            symbols = {r["symbol"]: r for r in store.symbol_performance()}
            assert symbols["EURUSD"]["wins"] == 1
            assert symbols["GBPUSD"]["setups"] == 2
            regimes = {r["regime"]: r for r in store.analytics_by_regime()}
            assert regimes["TREND_UP"]["setups"] == 3
            news = {r["risk"]: r for r in store.analytics_by_news_risk()}
            assert news["BLOCKED"]["losses"] == 1
        finally:
            store.close()


def test_analytics_symbol_filter_invalidation_reasons_and_empty_database():
    with tempfile.TemporaryDirectory() as tmp:
        store = SetupStore(Path(tmp) / "analytics-acceptance.sqlite3")
        try:
            _add_lifecycle(store, "eur-win", "EURUSD", 2.0, "TARGET_HIT")
            _add_lifecycle(store, "eur-before-fill", "EURUSD", 1.5, "INVALIDATED",
                           invalidation_reason="INVALIDATED_BEFORE_FILL")
            _add_lifecycle(store, "gbp-loss", "GBPUSD", 3.0, "STOP_LOSS_HIT")

            eur = store.performance_stats("eurusd")
            assert eur["total_setups"] == 2
            assert eur["wins"] == 1 and eur["losses"] == 0
            assert eur["invalidated"] == 1
            assert eur["invalidated_before_fill"] == 1
            assert eur["missed_target"] == 0
            assert eur["net_r"] == pytest.approx(2.0)
            assert eur["win_rate"] == pytest.approx(100.0)
            assert eur["fill_rate"] == pytest.approx(50.0)
            assert store.stage_funnel("EURUSD")["H1"]["H1_SWEEP"] == 2
            assert store.stage_funnel("GBPUSD")["H1"]["H1_SWEEP"] == 1

            by_symbol = {row["symbol"]: row for row in store.symbol_performance()}
            assert by_symbol["EURUSD"]["setups"] == 2
            assert by_symbol["GBPUSD"]["losses"] == 1
        finally:
            store.close()

    with tempfile.TemporaryDirectory() as tmp:
        empty = SetupStore(Path(tmp) / "empty-analytics.sqlite3")
        try:
            stats = empty.performance_stats()
            assert stats["total_setups"] == 0
            assert stats["win_rate"] == 0.0
            assert stats["fill_rate"] == 0.0
            assert stats["average_rr_triggered"] == 0.0
            assert stats["net_r"] == 0.0
            assert empty.stage_funnel()["H4"]["NEW_OB"] == 0
        finally:
            empty.close()


def test_calendar_normalization_and_high_impact_signal_context(monkeypatch):
    now = datetime.now(timezone.utc)
    raw = {
        "id": "us-cpi-1", "datetime": (now + timedelta(minutes=5)).isoformat(),
        "currency": "USD", "impact": "High", "event": "CPI",
        "forecast": "3.1", "previous": "3.2",
    }
    event = normalize_event(raw, source="test")
    assert event["currency"] == "USD"
    assert event["impact"] == "HIGH"
    with tempfile.TemporaryDirectory() as tmp:
        store = SetupStore(Path(tmp) / "calendar.sqlite3")
        try:
            store.upsert_economic_events([event])
            store.set_meta("health:calendar_last_sync", now.isoformat())
            import data.economic_calendar as calendar
            monkeypatch.setattr(calendar.cfg, "NEWS_BLOCK_ENABLED", True, raising=False)
            monkeypatch.setattr(calendar.cfg, "NEWS_BLOCK_BEFORE_MINUTES", 30, raising=False)
            monkeypatch.setattr(calendar.cfg, "NEWS_BLOCK_AFTER_MINUTES", 15, raising=False)
            monkeypatch.setattr(calendar.cfg, "NEWS_BLOCK_IMPACTS", ("HIGH",), raising=False)
            result = signal_news_context(store, "EURUSD", now=now)
            assert result["risk"] == "BLOCKED"
            assert result["events"][0]["title"] == "CPI"
        finally:
            store.close()


def test_calendar_provider_contract_normalizes_country_codes_and_skips_bad_rows(monkeypatch):
    import data.economic_calendar as calendar

    class Response:
        def raise_for_status(self):
            return None
        def json(self):
            return {"events": [
                {"id": "valid-us", "datetime": "2026-12-07T12:30:00Z",
                 "country": "US", "importance": 3, "event": "CPI",
                 "forecast": "2.8", "previous": "2.9"},
                {"id": "bad-time", "datetime": "not-a-date",
                 "currency": "EUR", "impact": "HIGH", "event": "Broken"},
                {"currency": "GBP", "impact": "MEDIUM", "event": "Missing time"},
            ]}

    captured = {}
    def fake_get(url, *, headers, timeout):
        captured.update(url=url, headers=headers, timeout=timeout)
        return Response()

    monkeypatch.setattr(calendar.cfg, "ECONOMIC_CALENDAR_ENABLED", True, raising=False)
    monkeypatch.setattr(calendar.cfg, "ECONOMIC_CALENDAR_URL",
                        "https://calendar.example/api/events?access_token=do-not-store", raising=False)
    monkeypatch.setattr(calendar.cfg, "ECONOMIC_CALENDAR_API_KEY", "secret-key", raising=False)
    monkeypatch.setattr(calendar.requests, "get", fake_get)

    events = calendar.fetch_calendar_events()
    assert len(events) == 1
    assert events[0]["currency"] == "USD"
    assert events[0]["impact"] == "HIGH"
    assert events[0]["title"] == "CPI"
    assert events[0]["source"] == "https://calendar.example"
    assert "do-not-store" not in events[0]["source"]
    assert captured["headers"]["Authorization"] == "Bearer secret-key"
    assert captured["timeout"] == 15



def test_showmytrades_event_shape_and_snapshot_replaces_removed_events():
    now = datetime.now(timezone.utc)
    event = normalize_event({
        "id": "usd-cpi-test", "ts": int((now + timedelta(hours=2)).timestamp()),
        "time": (now + timedelta(hours=2)).isoformat(), "currency": "USD",
        "impact": "high", "title": "US CPI", "forecast": "2.8%",
        "previous": "2.9%", "actual": "", "status": "scheduled",
        "confidence": "official",
    }, source="https://showmytrades.com")
    assert event["event_id"] == "usd-cpi-test"
    assert event["impact"] == "HIGH"
    assert event["title"] == "US CPI"
    assert event["confidence"] == "official"
    with tempfile.TemporaryDirectory() as tmp:
        store = SetupStore(Path(tmp) / "calendar-snapshot.sqlite3")
        try:
            old = dict(event, event_id="old-cancelled", title="Old cancelled event")
            store.replace_economic_events_for_source([old, event], "https://showmytrades.com")
            assert len(store.economic_events()) == 2
            store.replace_economic_events_for_source([event], "https://showmytrades.com")
            rows = store.economic_events()
            assert len(rows) == 1
            assert rows[0]["event_id"] == "usd-cpi-test"
        finally:
            store.close()

def test_calendar_provider_rejects_non_http_and_embedded_credentials(monkeypatch):
    import data.economic_calendar as calendar
    monkeypatch.setattr(calendar.cfg, "ECONOMIC_CALENDAR_ENABLED", True, raising=False)
    for url in ("file:///tmp/calendar.json", "https://user:pass@calendar.example/feed"):
        monkeypatch.setattr(calendar.cfg, "ECONOMIC_CALENDAR_URL", url, raising=False)
        with pytest.raises(ValueError, match=r"http\(s\) endpoint"):
            calendar.fetch_calendar_events()


def test_calendar_sync_status_rejects_future_dated_sync(monkeypatch):
    import data.economic_calendar as calendar
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory() as tmp:
        store = SetupStore(Path(tmp) / "future-calendar.sqlite3")
        try:
            store.set_meta("health:calendar_last_sync", (now + timedelta(hours=1)).isoformat())
            status = calendar.calendar_sync_status(store, now=now)
            assert status["available"] is False
            assert status["reason"] == "sync_timestamp_in_future"
            context = calendar.signal_news_context(store, "EURUSD", now=now)
            assert context["risk"] == "UNAVAILABLE"
            assert context["reason"] == "sync_timestamp_in_future"
        finally:
            store.close()


def test_stale_calendar_feed_is_unavailable_not_no_news(monkeypatch):
    now = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory() as tmp:
        store = SetupStore(Path(tmp) / "stale-calendar.sqlite3")
        try:
            store.set_meta("health:calendar_last_sync",
                           (now - timedelta(hours=48)).isoformat())
            import data.economic_calendar as calendar
            monkeypatch.setattr(calendar.cfg, "ECONOMIC_CALENDAR_STALE_HOURS", 24, raising=False)
            result = signal_news_context(store, "EURUSD", now=now)
            assert result["risk"] == "UNAVAILABLE"
            assert result["reason"] == "calendar_stale"
        finally:
            store.close()


def test_market_regime_and_deterministic_signal_score():
    close = [100 + i * 0.2 for i in range(60)]
    frame = pd.DataFrame({
        "high": [v + 0.3 for v in close],
        "low": [v - 0.3 for v in close],
        "close": close,
    })
    regime = classify_market_regime(frame, 50)
    assert regime["regime"] == "TREND_UP"

    class Signal:
        rr = 4.0
        direction = types.SimpleNamespace(value="BULLISH")
        ob = object()
        h1_sweep = object()
        cisd = object()

    score = score_signal(Signal(), regime, {"risk": "CLEAR"})
    assert score["score"] == 76.0
    assert score["grade"] == "B"


def test_mt5_provider_recovers_cached_disconnected_terminal(monkeypatch):
    fake = types.ModuleType("MetaTrader5")
    for name, value in {
        "TIMEFRAME_M1": 1, "TIMEFRAME_M5": 5, "TIMEFRAME_M15": 15,
        "TIMEFRAME_M30": 30, "TIMEFRAME_H1": 60, "TIMEFRAME_H4": 240,
        "TIMEFRAME_D1": 1440, "TIMEFRAME_W1": 10080, "TIMEFRAME_MN1": 43200,
        "SYMBOL_TRADE_MODE_DISABLED": 0,
    }.items():
        setattr(fake, name, value)
    state = {"connected": False, "init": 0, "shutdown": 0, "info_calls": 0}
    def initialize():
        state["init"] += 1
        state["connected"] = True
        return True
    def shutdown():
        state["shutdown"] += 1
        state["connected"] = False
        return True
    def terminal_info():
        state["info_calls"] += 1
        return types.SimpleNamespace(connected=state["connected"], trade_allowed=False)
    fake.initialize = initialize
    fake.shutdown = shutdown
    fake.terminal_info = terminal_info
    fake.last_error = lambda: (0, "ok")
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    import data.providers.mt5_provider as provider_module
    provider_module = importlib.reload(provider_module)
    provider = provider_module.MT5Provider()
    provider._initialized = True  # simulate stale cached initialization
    monkeypatch.setattr(provider_module.time, "sleep", lambda _: None)
    provider.initialize()
    assert state["shutdown"] == 1
    assert state["init"] == 1
    assert provider._initialized is True
    assert provider.last_health["connected"] is True
    assert provider.last_health["trade_allowed"] is False


def test_market_data_calls_shutdown_then_initialize_on_disconnect(monkeypatch):
    import data.market_data as market_data
    original_provider = market_data._provider
    created = []
    class FakeProvider:
        def __init__(self, connected):
            self.connected = connected
            self.shutdown_calls = 0
            self.initialize_calls = 0
        def health_check(self):
            return self.connected
        def initialize(self):
            self.initialize_calls += 1
            self.connected = True
        def shutdown(self):
            self.shutdown_calls += 1
            self.connected = False
        def get_candles(self, *args, **kwargs):
            return pd.DataFrame([{
                "time": pd.Timestamp("2026-12-01"), "open": 1.0, "high": 1.1,
                "low": 0.9, "close": 1.05, "volume": 1,
            }])
        def resolve_symbol(self, symbol):
            return symbol
    stale = FakeProvider(False)
    def factory():
        provider = FakeProvider(False)
        created.append(provider)
        return provider
    try:
        monkeypatch.setattr(market_data, "_provider", stale)
        monkeypatch.setattr(market_data, "_make_provider", factory)
        monkeypatch.setattr(market_data, "_RECOVERY_DELAYS", (0.0,))
        result = market_data.get_candles("EURUSD", "M15", count=1)
        assert len(result) == 1
        assert stale.shutdown_calls == 1
        assert created and created[0].initialize_calls == 1
        assert market_data._provider is created[0]
    finally:
        market_data._provider = original_provider


def test_market_data_recovery_is_bounded_when_terminal_stays_disconnected(monkeypatch):
    import data.market_data as market_data
    original_provider = market_data._provider
    attempts = []
    class NeverHealthy:
        def health_check(self):
            return False
        def initialize(self):
            attempts.append("initialize")
        def shutdown(self):
            attempts.append("shutdown")
    def factory():
        return NeverHealthy()
    try:
        monkeypatch.setattr(market_data, "_provider", NeverHealthy())
        monkeypatch.setattr(market_data, "_make_provider", factory)
        monkeypatch.setattr(market_data, "_RECOVERY_DELAYS", (0.0, 0.0))
        assert market_data.health_check() is False
        assert attempts.count("initialize") == 2
        assert attempts.count("shutdown") == 2
    finally:
        market_data._provider = original_provider


def test_economic_event_schema_is_backward_compatible():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "existing.sqlite3"
        import sqlite3
        # sqlite3's connection context manager commits/rolls back but does not
        # close the handle. Explicitly close it so Windows can remove the temp DB.
        conn = sqlite3.connect(db)
        try:
            conn.execute("CREATE TABLE setups (setup_id TEXT PRIMARY KEY, symbol TEXT, direction TEXT, state TEXT, state_rank INTEGER)")
            conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, setup_id TEXT, event_type TEXT, event_time TEXT, payload TEXT, created_at TEXT)")
            conn.execute("CREATE TABLE outbox (id INTEGER PRIMARY KEY, setup_id TEXT, event_type TEXT, event_time TEXT, chat_id INTEGER, body TEXT, status TEXT, attempts INTEGER, last_error TEXT, created_at TEXT, sent_at TEXT)")
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.commit()
        finally:
            conn.close()
        store = SetupStore(db)
        try:
            cols = {r[1] for r in store._conn.execute("PRAGMA table_info(setups)")}
            assert {"market_regime", "signal_score", "news_risk", "news_context"} <= cols
            assert store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='economic_events'"
            ).fetchone()
        finally:
            store.close()
