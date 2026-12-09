from __future__ import annotations

from data.setup_store import SetupStore


def _record(store, sid, *, score, rr, outcome, time):
    store.upsert_setup(
        sid, symbol="EURUSD", direction="BULLISH", rr=rr, signal_score=score,
        first_seen=time, is_active=0 if outcome else 1,
    )
    store._conn.execute(
        "INSERT INTO events(setup_id,event_type,event_time,created_at) VALUES(?,?,?,?)",
        (sid, "ENTRY_TRIGGERED", time, time),
    )
    if outcome:
        store._conn.execute(
            "INSERT INTO events(setup_id,event_type,event_time,created_at) VALUES(?,?,?,?)",
            (sid, outcome, time, time),
        )


def test_expanded_r_metrics_expectancy_profit_factor_drawdown_and_streaks(tmp_path):
    store = SetupStore(tmp_path / "expanded.sqlite3")
    try:
        _record(store, "w1", score=82, rr=2.0, outcome="TARGET_HIT", time="2026-12-01T08:00:00Z")
        _record(store, "l1", score=70, rr=3.0, outcome="STOP_LOSS_HIT", time="2026-12-01T09:00:00Z")
        _record(store, "w2", score=82, rr=1.5, outcome="TARGET_HIT", time="2026-12-01T10:00:00Z")
        _record(store, "l2", score=55, rr=2.0, outcome="STOP_LOSS_HIT", time="2026-12-01T11:00:00Z")
        _record(store, "w3", score=None, rr=3.0, outcome="TARGET_HIT", time="2026-12-01T12:00:00Z")

        stats = store.performance_stats()
        assert stats["resolved_setups"] == 5
        assert stats["gross_profit_r"] == 6.5
        assert stats["gross_loss_r"] == 2.0
        assert stats["expectancy_r"] == 0.9
        assert stats["profit_factor"] == 3.25
        assert stats["average_win_r"] == 6.5 / 3
        assert stats["average_loss_r"] == 1.0
        assert stats["max_drawdown_r"] == 1.0
        assert stats["max_win_streak"] == 1
        assert stats["max_loss_streak"] == 1
        assert stats["recovery_factor"] == 4.5
    finally:
        store.close()


def test_score_band_breakdown_includes_unscored_and_symbol_filter(tmp_path):
    store = SetupStore(tmp_path / "score-bands.sqlite3")
    try:
        _record(store, "a", score=82, rr=2.0, outcome="TARGET_HIT", time="2026-12-01T08:00:00Z")
        _record(store, "b", score=70, rr=2.0, outcome="STOP_LOSS_HIT", time="2026-12-01T09:00:00Z")
        _record(store, "c", score=None, rr=1.0, outcome=None, time="2026-12-01T10:00:00Z")
        rows = {row["score_band"]: row for row in store.analytics_by_score("eurusd")}
        assert rows["A (80+)"]["wins"] == 1
        assert rows["B (65-79)"]["losses"] == 1
        assert rows["UNSCORED"]["setups"] == 1
        assert rows["A (80+)"]["expectancy_r"] == 2.0
        assert store.analytics_by_score("GBPUSD") == []
    finally:
        store.close()


def test_empty_analytics_are_neutral_and_profit_factor_is_not_infinite(tmp_path):
    store = SetupStore(tmp_path / "empty-expanded.sqlite3")
    try:
        stats = store.performance_stats()
        assert stats["resolved_setups"] == 0
        assert stats["expectancy_r"] == 0.0
        assert stats["profit_factor"] == 0.0
        assert stats["max_drawdown_r"] == 0.0
        assert stats["max_win_streak"] == 0
        assert stats["max_loss_streak"] == 0
    finally:
        store.close()


def test_profit_factor_is_undefined_when_there_are_wins_but_no_losses(tmp_path):
    store = SetupStore(tmp_path / "no-losses.sqlite3")
    try:
        _record(store, "winner", score=80, rr=2.0, outcome="TARGET_HIT", time="2026-12-01T08:00:00Z")
        assert store.performance_stats()["profit_factor"] is None
    finally:
        store.close()
