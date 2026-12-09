from data.setup_store import SetupStore


def _seed(store):
    store.upsert_setup(
        "setup-1", symbol="EURUSD", direction="BULLISH",
        ob_low=1.10, ob_high=1.11, entry_price=1.105,
        sl_price=1.095, tp_price=1.125,
    )
    store.advance("setup-1", "OB_MITIGATED", event_time="2026-01-01T00:00:00Z")
    store.enqueue("setup-1", "OB_MITIGATED", "2026-01-01T00:00:00Z", 123, "test body")
    store.upsert_setup("setup-2", symbol="GBPUSD", direction="BEARISH")


def test_recent_setups_are_persisted_and_filterable(tmp_path):
    store = SetupStore(tmp_path / "history.sqlite3")
    try:
        _seed(store)
        assert {r["symbol"] for r in store.recent_setups()} == {"EURUSD", "GBPUSD"}
        rows = store.recent_setups("eurusd")
        assert len(rows) == 1
        assert rows[0]["setup_id"] == "setup-1"
        assert rows[0]["state"] == "OB_MITIGATED"
    finally:
        store.close()


def test_notification_history_is_scoped_to_chat(tmp_path):
    store = SetupStore(tmp_path / "history.sqlite3")
    try:
        _seed(store)
        assert len(store.notification_history(123)) == 1
        assert store.notification_history(999) == []
    finally:
        store.close()


def test_analytics_summary_counts_only_persisted_rows(tmp_path):
    store = SetupStore(tmp_path / "history.sqlite3")
    try:
        _seed(store)
        summary = store.analytics_summary()
        assert summary["total_setups"] == 2
        assert summary["total_events"] == 1
        assert summary["setups_by_state"]["OB_MITIGATED"] == 1
        assert summary["notifications_by_status"]["pending"] == 1
    finally:
        store.close()
