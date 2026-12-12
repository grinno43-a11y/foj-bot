"""Per-chat display timezone: storage, validation, per-recipient rendering."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pandas as pd
import pytest

pytest.importorskip("telegram")

import strategy.config as cfg
import bot.lifecycle as lc
from bot import timezone_cmd
from bot.notifier import display_zone_for, render_notification
from data.setup_store import SetupStore
from strategy.setup_identity import SetupState


def test_store_timezone_roundtrip_and_clear(tmp_path):
    path = tmp_path / "tz.sqlite3"
    s = SetupStore(path)
    assert s.display_timezone(111) is None
    s.set_display_timezone(111, "Africa/Lagos")
    s.close()
    reopened = SetupStore(path)
    try:
        assert reopened.display_timezone(111) == "Africa/Lagos"
        reopened.set_display_timezone(111, "")
        assert reopened.display_timezone(111) is None
    finally:
        reopened.close()


def test_resolve_zone_accepts_case_insensitive_iana_and_rejects_garbage():
    assert timezone_cmd.resolve_zone("europe/london") == "Europe/London"
    assert timezone_cmd.resolve_zone("UTC") == "UTC"
    assert timezone_cmd.resolve_zone("Not/AZone") is None
    assert timezone_cmd.resolve_zone("") is None


def test_display_zone_falls_back_to_server_default(tmp_path, monkeypatch):
    store = SetupStore(tmp_path / "tz.sqlite3")
    try:
        monkeypatch.setattr(cfg, "ALERT_DISPLAY_TZ", "Africa/Lagos")
        assert display_zone_for(store, 111) == "Africa/Lagos"
        store.set_display_timezone(111, "America/New_York")
        assert display_zone_for(store, 111) == "America/New_York"
    finally:
        store.close()


def test_render_notification_honours_explicit_zone():
    setup = dict(setup_id="s1", symbol="EURUSD", direction="BEARISH",
                 ob_time="2026-12-05T16:00:00", event_time="2026-12-05T16:00:00",
                 event_label="Sweep candle", event_tf="H1")
    lagos = render_notification(setup, "H1_SWEEP", None, zone="Africa/Lagos")
    utc = render_notification(setup, "H1_SWEEP", None, zone="UTC")
    assert "2026-12-05 17:00 WAT" in lagos
    assert "2026-12-05 16:00 UTC" in utc


def test_emit_renders_each_recipient_in_their_own_zone(tmp_path, monkeypatch):
    store = SetupStore(tmp_path / "tz.sqlite3")
    try:
        monkeypatch.setattr(cfg, "ALERT_DISPLAY_TZ", "UTC")
        monkeypatch.setattr(cfg, "ALERT_MAX_EVENT_AGE_MINUTES", 360)
        monkeypatch.setattr(cfg, "ALERT_PROTECTED_MAX_AGE_MINUTES", 0)
        now = pd.Timestamp("2026-12-05T18:00:00")
        monkeypatch.setattr(lc, "_utc_now", lambda: now)
        store.upsert_setup("s1", symbol="EURUSD", direction="BEARISH",
                           ob_high=1.1050, ob_low=1.0990,
                           ob_time="2026-12-01T00:00:00")
        store.set_display_timezone(222, "Africa/Lagos")
        sent, dropped = lc._emit(store, "s1", SetupState.H1_SWEEP,
                                 pd.Timestamp("2026-12-05T16:00:00"),
                                 {}, None, [111, 222], now=now)
        assert (sent, dropped) == (2, False)
        rows = {r["chat_id"]: r["body"] for r in store._conn.execute(
            "SELECT chat_id, body FROM outbox").fetchall()}
        assert "2026-12-05 16:00 UTC" in rows[111]
        assert "2026-12-05 17:00 WAT" in rows[222]
    finally:
        store.close()


def test_timezone_command_argument_sets_preference(tmp_path, monkeypatch):
    from bot.services import access_control
    store = SetupStore(tmp_path / "tz.sqlite3")
    try:
        monkeypatch.setattr(access_control, "role_for_user",
                            lambda uid: "subscriber" if uid == 123 else "none")
        monkeypatch.setattr(timezone_cmd, "get_store", lambda: store)
        replies = []

        class Msg:
            async def reply_text(self, text, **kw):
                replies.append(text)

        update = SimpleNamespace(effective_user=SimpleNamespace(id=123),
                                 effective_chat=SimpleNamespace(id=123, type="private"),
                                 effective_message=Msg())
        asyncio.run(timezone_cmd.timezone_cmd(update, SimpleNamespace(args=["Europe/London"])))
        assert store.display_timezone(123) == "Europe/London"
        assert "Europe/London" in replies[0]
    finally:
        store.close()