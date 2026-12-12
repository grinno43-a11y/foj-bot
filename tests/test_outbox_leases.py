from __future__ import annotations

from datetime import datetime, timedelta, timezone

from data.setup_store import SetupStore


def test_outbox_claim_is_exclusive_across_store_instances(tmp_path):
    db = tmp_path / "shared.sqlite3"
    first = SetupStore(db)
    second = SetupStore(db)
    try:
        assert first.enqueue("setup-1", "H1_SWEEP", "2026-12-09T10:00:00", 123, "alert")
        claimed = first.claim_pending_notifications("worker-a", limit=10)
        assert len(claimed) == 1
        assert claimed[0]["claim_owner"] == "worker-a"
        assert second.claim_pending_notifications("worker-b", limit=10) == []
        assert second.pending_notifications() == []
    finally:
        first.close()
        second.close()


def test_expired_outbox_lease_can_be_reclaimed_and_stale_owner_cannot_mark_sent(tmp_path):
    db = tmp_path / "lease-expiry.sqlite3"
    first = SetupStore(db)
    second = SetupStore(db)
    try:
        first.enqueue("setup-2", "M15_CISD", "2026-12-09T10:15:00", 123, "alert")
        original = first.claim_pending_notifications("worker-old")[0]
        expired = (datetime.now(timezone.utc) - timedelta(minutes=1))
        first._conn.execute(
            "UPDATE outbox SET claim_until=? WHERE id=?",
            (expired.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S"), original["id"]),
        )
        first._conn.commit()
        reclaimed = second.claim_pending_notifications("worker-new")
        assert len(reclaimed) == 1
        assert reclaimed[0]["claim_owner"] == "worker-new"
        first.mark_sent(original["id"], owner="worker-old")
        assert second._conn.execute(
            "SELECT status FROM outbox WHERE id=?", (original["id"],)
        ).fetchone()["status"] == "pending"
        second.mark_sent(original["id"], owner="worker-new")
        assert second._conn.execute(
            "SELECT status, claim_owner FROM outbox WHERE id=?", (original["id"],)
        ).fetchone()["status"] == "sent"
    finally:
        first.close()
        second.close()


def test_failed_claim_releases_lease_for_persisted_retry(tmp_path):
    store = SetupStore(tmp_path / "retry.sqlite3")
    try:
        store.enqueue("setup-3", "ENTRY_READY", "2026-12-09T10:30:00", 123, "alert")
        row = store.claim_pending_notifications("worker-a")[0]
        store.mark_failed(row["id"], "temporary failure", owner="worker-a", delay_seconds=1)
        saved = store._conn.execute(
            "SELECT status, claim_owner, claim_until, attempts FROM outbox WHERE id=?",
            (row["id"],),
        ).fetchone()
        assert saved["status"] == "pending"
        assert saved["claim_owner"] is None
        assert saved["claim_until"] is None
        assert saved["attempts"] == 1
    finally:
        store.close()


def test_existing_outbox_schema_migrates_claim_columns(tmp_path):
    import sqlite3
    db = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        setup_id TEXT NOT NULL, event_type TEXT NOT NULL,
        event_time TEXT NOT NULL, chat_id INTEGER NOT NULL,
        body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
        created_at TEXT, sent_at TEXT, next_attempt_at TEXT,
        last_attempt_at TEXT,
        UNIQUE(setup_id, event_type, event_time, chat_id)
    )""")
    conn.commit()
    conn.close()
    store = SetupStore(db)
    try:
        cols = {row[1] for row in store._conn.execute("PRAGMA table_info(outbox)")}
        assert {"claim_owner", "claim_until"} <= cols
        # Migration is repeatable and existing records remain usable.
        assert store.enqueue("legacy", "NEW_OB", "2026-12-09T11:00:00", 123, "hello")
        assert len(store.claim_pending_notifications("migrated-worker")) == 1
    finally:
        store.close()
