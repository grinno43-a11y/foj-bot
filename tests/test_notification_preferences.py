import pytest

from data.setup_store import SetupStore
from bot.preferences_cmd import category_for_event


def test_preferences_default_to_enabled(tmp_path):
    store = SetupStore(tmp_path / "preferences.sqlite3")
    try:
        prefs = store.notification_preferences(1001)
        assert all(prefs.values())
    finally:
        store.close()


def test_preferences_persist_and_are_independent(tmp_path):
    path = tmp_path / "preferences.sqlite3"
    store = SetupStore(path)
    store.set_notification_preference(1001, "liquidity", False)
    store.set_notification_preference(1002, "entry", False)
    store.close()

    reopened = SetupStore(path)
    try:
        first = reopened.notification_preferences(1001)
        second = reopened.notification_preferences(1002)

        assert first["liquidity"] is False
        assert first["entry"] is True
        assert second["entry"] is False
        assert second["liquidity"] is True
    finally:
        reopened.close()


def test_unknown_preference_category_rejected(tmp_path):
    store = SetupStore(tmp_path / "preferences.sqlite3")
    try:
        with pytest.raises(ValueError):
            store.set_notification_preference(1001, "unknown", False)
    finally:
        store.close()


def test_event_category_mapping():
    assert category_for_event("NEW_OB") == "order_block"
    assert category_for_event("H1_SWEEP") == "liquidity"
    assert category_for_event("ENTRY_TRIGGERED") == "entry"
    assert category_for_event("TARGET_HIT") == "trade_outcome"
    assert category_for_event("INVALIDATED") == "invalidation"
    assert category_for_event("UNKNOWN_EVENT") is None
