import asyncio
from types import SimpleNamespace

import pytest

from bot import history_cmd
from bot.services import access_control


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append((text, kwargs))


class FakeStore:
    def __init__(self):
        self.setup_calls = []
        self.notification_calls = []
        self.summary_calls = 0

    def recent_setups(self, symbol=None, limit=15):
        self.setup_calls.append((symbol, limit))
        return [{
            "symbol": "EURUSD",
            "direction": "BULLISH",
            "state": "OB_MITIGATED",
            "is_active": True,
            "ob_low": 1.10,
            "ob_high": 1.11,
            "entry_price": 1.105,
            "sl_price": 1.095,
            "tp_price": 1.125,
            "updated_at": "2026-01-01T00:00:00Z",
            "setup_id": "setup-1",
        }]

    def notification_history(self, chat_id, limit=20):
        self.notification_calls.append((chat_id, limit))
        return [{
            "event_type": "OB_MITIGATED",
            "status": "pending",
            "event_time": "2026-01-01T00:00:00Z",
            "attempts": 0,
            "id": 42,
            "last_error": None,
        }]

    def analytics_summary(self):
        self.summary_calls += 1
        return {
            "total_setups": 2,
            "total_events": 3,
            "setups_by_state": {"OB_MITIGATED": 2},
            "events_by_type": {"OB_MITIGATED": 3},
            "notifications_by_status": {"pending": 1},
        }

    def performance_stats(self, symbol=None):
        return {
            "total_setups": 2, "active_open": 1, "triggered": 1,
            "total_cisd": 2, "wins": 1, "losses": 0,
            "invalidated": 0, "missed_target": 0,
            "invalidated_before_fill": 0, "win_rate": 100.0,
            "net_r": 2.0, "average_rr_triggered": 2.0,
            "fill_rate": 50.0,
        }

    def stage_funnel(self, symbol=None):
        return {
            "H4": {"NEW_OB": 2, "OB_MITIGATED": 2},
            "H1": {"H1_SWEEP": 1},
            "M15": {"M15_CISD": 2, "ENTRY_READY": 2,
                    "ENTRY_TRIGGERED": 1, "TARGET_50_PERCENT": 0,
                    "TARGET_HIT": 1, "STOP_LOSS_HIT": 0},
        }

    def symbol_performance(self):
        return []

    def analytics_by_session(self, symbol=None):
        return []

    def analytics_by_regime(self, symbol=None):
        return []

    def analytics_by_news_risk(self, symbol=None):
        return []


def make_update(user_id=123, chat_id=123, chat_type="private"):
    message = FakeMessage()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_message=message,
        callback_query=None,
    )
    return update, message


def make_context(args=None):
    return SimpleNamespace(args=args or [])


@pytest.fixture
def subscriber_access(monkeypatch):
    monkeypatch.setattr(
        access_control,
        "role_for_user",
        lambda user_id: "subscriber" if user_id == 123 else "none",
    )


def test_history_command_returns_persisted_records(monkeypatch, subscriber_access):
    store = FakeStore()
    monkeypatch.setattr(history_cmd, "get_store", lambda: store)
    update, message = make_update()

    asyncio.run(history_cmd.history_cmd(update, make_context(["eurusd"])))

    assert store.setup_calls == [("EURUSD", 15)]
    assert len(message.replies) >= 1

    combined = "\n".join(reply[0] for reply in message.replies)
    assert "FOJ SETUP ARCHIVE" in combined
    assert "EURUSD" in combined
    assert "OB_MITIGATED" in combined
    assert "Persisted lifecycle records" in combined
    assert all(options["parse_mode"] == "HTML" for _, options in message.replies)
    assert "\\n" not in combined
    assert "Recorded in FOJ:" in combined


def test_history_command_normalizes_legacy_terminal_active_flag(monkeypatch, subscriber_access):
    class TerminalStore(FakeStore):
        def recent_setups(self, symbol=None, limit=15):
            return [{
                "symbol": "EURUSD",
                "direction": "BULLISH",
                "state": "INVALIDATED",
                "is_active": True,  # legacy stale flag
                "ob_low": 1.10,
                "ob_high": 1.11,
                "entry_price": None,
                "sl_price": None,
                "tp_price": None,
                "first_seen": "2026-01-01T00:00:00Z",
                "ob_time": "2026-01-01T04:00:00Z",
                "updated_at": "2026-01-02T00:00:00Z",
                "setup_id": "setup-terminal",
            }]

    monkeypatch.setattr(history_cmd, "get_store", TerminalStore)
    update, message = make_update()
    asyncio.run(history_cmd.history_cmd(update, make_context()))

    text = "\n".join(reply[0] for reply in message.replies)
    assert "State: INVALIDATED · Tracking: inactive" in text
    assert "Recorded in FOJ:" in text
    assert "OB confirmed:" in text
    assert "Last refreshed:" in text
    assert "not candle replay" in text


def test_history_command_escapes_untrusted_html(monkeypatch, subscriber_access):
    class UnsafeStore(FakeStore):
        def recent_setups(self, symbol=None, limit=15):
            return [{
                "symbol": "<script>",
                "direction": "BULLISH",
                "state": "OPEN",
                "setup_id": "<unsafe>",
            }]

    monkeypatch.setattr(history_cmd, "get_store", UnsafeStore)
    update, message = make_update()

    asyncio.run(history_cmd.history_cmd(update, make_context()))

    text = "\n".join(reply[0] for reply in message.replies)
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert "&lt;unsafe&gt;" in text


def test_notifications_command_is_scoped_to_requesting_chat(
    monkeypatch, subscriber_access
):
    store = FakeStore()
    monkeypatch.setattr(history_cmd, "get_store", lambda: store)
    update, message = make_update(chat_id=456)

    asyncio.run(history_cmd.notifications_cmd(update, make_context()))

    assert store.notification_calls == [(456, 20)]
    assert "YOUR NOTIFICATION HISTORY" in message.replies[0][0]
    assert "OB_MITIGATED" in message.replies[0][0]


def test_stats_command_reports_persisted_counts(monkeypatch, subscriber_access):
    store = FakeStore()
    monkeypatch.setattr(history_cmd, "get_store", lambda: store)
    update, message = make_update()

    asyncio.run(history_cmd.stats_cmd(update, make_context()))

    assert store.summary_calls == 1
    text = message.replies[0][0]
    assert "FOJ PERFORMANCE ANALYTICS" in text
    assert "Setups: <b>2</b>" in text
    assert "Triggered: <b>1</b>" in text
    assert "Wins: <b>1</b>" in text
    assert "Win rate: <b>100.0%</b>" in text
    assert "Net R: <b>+2.00R</b>" in text
    assert "not broker-executed P&amp;L" in text
    assert "H4: NEW_OB 2" in text


@pytest.mark.parametrize(
    "command",
    [
        history_cmd.history_cmd,
        history_cmd.notifications_cmd,
        history_cmd.stats_cmd,
    ],
)
def test_commands_reject_users_without_access(monkeypatch, command):
    monkeypatch.setattr(access_control, "role_for_user", lambda user_id: "none")

    def store_must_not_be_accessed():
        raise AssertionError("Storage accessed by an unauthorised user")

    monkeypatch.setattr(history_cmd, "get_store", store_must_not_be_accessed)
    update, message = make_update(user_id=999)

    asyncio.run(command(update, make_context()))

    assert len(message.replies) == 1
    assert "access is not active" in message.replies[0][0].lower()


@pytest.mark.parametrize(
    "command",
    [
        history_cmd.history_cmd,
        history_cmd.notifications_cmd,
        history_cmd.stats_cmd,
    ],
)
def test_commands_reject_group_chats(monkeypatch, subscriber_access, command):
    def store_must_not_be_accessed():
        raise AssertionError("Storage accessed from a group chat")

    monkeypatch.setattr(history_cmd, "get_store", store_must_not_be_accessed)
    update, message = make_update(chat_type="group")

    asyncio.run(command(update, make_context()))

    assert len(message.replies) == 1
    assert "private chat" in message.replies[0][0].lower()


def test_history_handles_unavailable_storage(monkeypatch, subscriber_access):
    monkeypatch.setattr(history_cmd, "get_store", lambda: None)
    update, message = make_update()

    asyncio.run(history_cmd.history_cmd(update, make_context()))

    assert "storage is unavailable" in message.replies[0][0].lower()
