"""tests/test_notify_store.py
Notification store + outbox invariants. Offline: sqlite in tmp_path, fake bot.
These are the workflow-engine invariants: forward-only, idempotent,
at-most-once, dead-letter. If any of these break, alerts lie or duplicate.
"""
import asyncio
from pathlib import Path

import pytest

from data.setup_store import SetupStore
from strategy.setup_identity import SetupState, is_terminal, TERMINAL_STATES
from bot.lifecycle import subscribe

CHAT = 111
from datetime import datetime, timedelta


def T(minutes_ago):
    """Recent timestamps. drain_outbox cancels stale alerts, which is
    correct: nobody wants an 11-month-old ENTRY_READY. Fixed-date tests
    were tripping the age guard, not a delivery bug."""
    return (datetime.now() - timedelta(minutes=minutes_ago)).isoformat(
        timespec="seconds")


@pytest.fixture
def store(tmp_path, monkeypatch):
    import data.access_store as access
    access.close_access_store()
    monkeypatch.setattr(access, "DB_PATH", tmp_path / "access.sqlite3")
    access.grant_subscription(CHAT, days=30)
    s = SetupStore(tmp_path / "t.sqlite3")
    p = Path(getattr(s, "path", None) or getattr(s, "db_path", None) or "")
    assert tmp_path in p.parents, f"store wrote outside tmp: {p}"
    # drain_outbox CANCELS rows addressed to unsubscribed chats (correct:
    # /alerts off must kill queued alerts). Subscribe so rows are sendable.
    subscribe(s, CHAT)
    return s


def _mk(store, sid="S1", **kw):
    store.upsert_setup(sid, symbol="EURUSD", direction="BEARISH",
                       poi_type="DEMAND", ob_time=T(0), ob_high=1.10, ob_low=1.00, **kw)
    return sid


class FakeBot:
    def __init__(self, fail_first=0):
        self.sent, self.fail_first, self.calls = [], fail_first, 0

    async def send_message(self, chat_id, text, **kw):
        self.calls += 1
        if self.calls <= self.fail_first:
            raise RuntimeError("simulated telegram outage")
        self.sent.append((chat_id, text))
        return object()


def _drain(store, bot, **kw):
    from bot.notifier import drain_outbox
    return asyncio.run(drain_outbox(store, bot, **kw))


# ---------------- state machine ----------------
def test_forward_only_rejects_backward(store):
    _mk(store)
    assert store.advance("S1", SetupState.H1_SWEEP, event_time=T(1), chat_id=CHAT, body="x")
    assert not store.advance("S1", SetupState.NEW_OB, event_time=T(2), chat_id=CHAT, body="x")


def test_terminal_locks(store):
    _mk(store)
    store.advance("S1", SetupState.TARGET_HIT, event_time=T(1), chat_id=CHAT, body="x")
    for st in SetupState:
        assert not store.advance("S1", st, event_time=T(2), chat_id=CHAT, body="x")


def test_terminal_set_matches_is_terminal():
    for st in SetupState:
        assert (st in TERMINAL_STATES) == is_terminal(st)


def test_idempotent_no_duplicate_outbox(store):
    _mk(store)
    a = store.advance("S1", SetupState.H1_SWEEP, event_time=T(1), chat_id=CHAT, body="x")
    b = store.advance("S1", SetupState.H1_SWEEP, event_time=T(1), chat_id=CHAT, body="x")
    assert a and not b
    assert store.outbox_counts().get("pending", 0) == 1


def test_seeded_suppresses_then_unseed_rearms(store):
    _mk(store, seeded=1)
    store.advance("S1", SetupState.H1_SWEEP, event_time=T(1), chat_id=CHAT, body="x")
    assert store.outbox_counts().get("pending", 0) == 0
    store.upsert_setup("S1", seeded=0)
    store.advance("S1", SetupState.M15_CISD, event_time=T(2), chat_id=CHAT, body="x")
    assert store.outbox_counts().get("pending", 0) == 1


# ---------------- outbox / delivery ----------------
def test_drain_at_most_once(store):
    _mk(store)
    store.enqueue("S1", "H1_SWEEP", T(1), CHAT, "body")
    bot = FakeBot()
    assert _drain(store, bot) == 1
    assert _drain(store, bot) == 0
    assert len(bot.sent) == 1


def test_drain_fifo_order(store):
    _mk(store)
    # oldest-first so created-order and event_time-order both give
    # msg1,msg2,msg3 regardless of which the drain sorts by.
    for msg, age in (("msg1", 30), ("msg2", 20), ("msg3", 10)):
        store.enqueue("S1", "E" + msg[-1], T(age), CHAT, msg)
    bot = FakeBot()
    _drain(store, bot)
    texts = [t for _, t in bot.sent]
    assert texts == ["msg1", "msg2", "msg3"]


def test_send_failure_stays_pending(store):
    _mk(store)
    store.enqueue("S1", "H1_SWEEP", T(1), CHAT, "body")
    bot = FakeBot(fail_first=99)
    _drain(store, bot)
    assert bot.sent == []
    assert store.outbox_counts().get("pending", 0) == 1


def test_retry_then_success(store):
    _mk(store)
    store.enqueue("S1", "H1_SWEEP", T(1), CHAT, "body")
    _drain(store, FakeBot(fail_first=1))
    assert store.outbox_counts().get("pending", 0) == 1
    # Retry is intentionally delayed; force due to exercise the next attempt.
    store._conn.execute("UPDATE outbox SET next_attempt_at=NULL")
    store._conn.commit()
    bot = FakeBot()
    assert _drain(store, bot) == 1
    assert len(bot.sent) == 1



def test_retry_backoff_is_persisted(store):
    _mk(store)
    store.enqueue("S1", "H1_SWEEP", T(1), CHAT, "body")
    _drain(store, FakeBot(fail_first=1))
    row = store._conn.execute("SELECT attempts, next_attempt_at, status FROM outbox").fetchone()
    assert row["attempts"] == 1
    assert row["status"] == "pending"
    assert row["next_attempt_at"] is not None
    assert store.pending_notifications() == []


def test_delivery_health_reports_queue(store):
    _mk(store)
    store.enqueue("S1", "H1_SWEEP", T(1), CHAT, "body")
    health = store.delivery_health()
    assert health["counts"]["pending"] == 1
    assert health["oldest_pending_at"] is not None


def test_one_recipient_failure_does_not_block_another(store):
    from data.access_store import grant_subscription
    from bot.lifecycle import subscribe
    other = 222
    grant_subscription(other, days=30)
    subscribe(store, other, other)
    _mk(store)
    store.enqueue("S1", "H1_SWEEP", T(1), CHAT, "first")
    store.enqueue("S1", "H1_SWEEP", T(1), other, "second")
    bot = FakeBot(fail_first=1)
    assert _drain(store, bot) == 1
    assert bot.sent == [(other, "second")]
    counts = store.outbox_counts()
    assert counts.get("pending", 0) == 1
    assert counts.get("sent", 0) == 1


def test_unsubscribe_cancels_pending_delivery(store):
    from bot.lifecycle import unsubscribe
    _mk(store)
    store.enqueue("S1", "H1_SWEEP", T(1), CHAT, "body")
    unsubscribe(store, CHAT)
    assert store.outbox_counts().get("cancelled", 0) == 1
    assert store.pending_notifications() == []


def test_subscriber_table_persists_independently_of_metadata(store):
    from bot.lifecycle import unsubscribe, subscribe, alert_chat_ids
    subscribe(store, CHAT, CHAT)
    assert CHAT in alert_chat_ids(store)
    unsubscribe(store, CHAT)
    assert CHAT not in alert_chat_ids(store)
    assert store.alert_subscribers(enabled_only=False)[0]["alerts_enabled"] == 0


def test_delivery_error_classification(monkeypatch):
    import sys
    import types
    from bot.notifier import _deliver, DeliveryResult

    class TelegramError(Exception): pass
    class Forbidden(TelegramError): pass
    class BadRequest(TelegramError): pass
    class NetworkError(TelegramError): pass
    class TimedOut(NetworkError): pass
    class RetryAfter(TelegramError):
        def __init__(self, seconds):
            super().__init__(f"retry in {seconds}")
            self.retry_after = seconds

    package = types.ModuleType("telegram")
    package.__path__ = []
    errors = types.ModuleType("telegram.error")
    for cls in (TelegramError, Forbidden, BadRequest, NetworkError, TimedOut, RetryAfter):
        setattr(errors, cls.__name__, cls)
    monkeypatch.setitem(sys.modules, "telegram", package)
    monkeypatch.setitem(sys.modules, "telegram.error", errors)

    class RaisingBot:
        def __init__(self, exc): self.exc = exc
        async def send_message(self, **kwargs): raise self.exc

    import asyncio
    permanent = asyncio.run(_deliver(RaisingBot(Forbidden("bot blocked")), CHAT, "body"))
    retry = asyncio.run(_deliver(RaisingBot(NetworkError("network down")), CHAT, "body"))
    rate = asyncio.run(_deliver(RaisingBot(RetryAfter(47)), CHAT, "body"))
    assert permanent[0] == DeliveryResult.PERMANENT_FAILURE
    assert retry[0] == DeliveryResult.RETRY
    assert rate[0] == DeliveryResult.RETRY and rate[2] == 47
