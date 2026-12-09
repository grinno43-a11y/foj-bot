from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("telegram")
pytest.importorskip("openai")

import main
import bot.state as state


def test_scan_watchdog_releases_only_overdue_active_lock():
    original_lock, original_scan = state.SCAN_LOCK, state.ACTIVE_SCAN
    try:
        state.SCAN_LOCK = asyncio.Lock()
        asyncio.run(state.SCAN_LOCK.acquire())
        scan = state.ScanState(
            scan_id="hung", scan_type="auto",
            started_at=datetime.now(timezone.utc) - timedelta(minutes=11),
        )
        state.ACTIVE_SCAN = scan
        assert main._recover_stuck_scan_lock(ceiling_seconds=600) is True
        assert scan.cancel_event.is_set()
        assert state.ACTIVE_SCAN is None
        assert not state.SCAN_LOCK.locked()
    finally:
        state.SCAN_LOCK = original_lock
        state.ACTIVE_SCAN = original_scan


def test_watchdog_restarts_exited_worker(monkeypatch):
    import bot.notifier as notifier
    alerts = []
    async def fake_alert(store, bot, fault_type, message, **kwargs):
        alerts.append((fault_type, message))
        return True
    monkeypatch.setattr(notifier, "send_admin_alert", fake_alert)

    async def replacement(app):
        await asyncio.Event().wait()

    async def failed():
        raise RuntimeError("worker crashed")

    async def run():
        task = asyncio.create_task(failed())
        await asyncio.sleep(0)
        try:
            task.exception()
        except Exception:
            pass
        app = SimpleNamespace(bot_data={"worker_tasks": {"outbox": task}}, bot=object())
        await main._ensure_worker_tasks(app, object(), {"outbox": lambda app: replacement(app)})
        new_task = app.bot_data["worker_tasks"]["outbox"]
        assert not new_task.done()
        assert alerts and alerts[0][0] == "background_worker_restart"
        new_task.cancel()
        await asyncio.gather(new_task, return_exceptions=True)

    asyncio.run(run())


def test_watchdog_detects_stale_autoscan_and_fast_monitor_heartbeats(monkeypatch):
    import main
    import bot.notifier as notifier

    now = datetime.now(timezone.utc)
    values = {
        "health:outbox_heartbeat": now.isoformat(),
        "health:autoscan_heartbeat": (now - timedelta(minutes=20)).isoformat(),
        "health:fast_monitor_heartbeat": (now - timedelta(minutes=20)).isoformat(),
    }
    alerts = []

    class Store:
        def get_meta(self, key):
            return values.get(key)

    async def fake_alert(store, bot, fault_type, message, **kwargs):
        alerts.append(fault_type)
        return True

    monkeypatch.setattr(notifier, "send_admin_alert", fake_alert)
    asyncio.run(main._check_worker_heartbeats(Store(), object(), now=now))
    assert "stale_autoscan_heartbeat" in alerts
    assert "stale_fast_monitor_heartbeat" in alerts
    assert "stale_outbox_heartbeat" not in alerts


def test_watchdog_reports_invalid_worker_heartbeat(monkeypatch):
    import main
    import bot.notifier as notifier

    alerts = []

    class Store:
        def get_meta(self, key):
            return "not-a-timestamp" if key == "health:autoscan_heartbeat" else None

    async def fake_alert(store, bot, fault_type, message, **kwargs):
        alerts.append(fault_type)
        return True

    monkeypatch.setattr(notifier, "send_admin_alert", fake_alert)
    asyncio.run(main._check_worker_heartbeats(Store(), object()))
    assert alerts == ["invalid_autoscan_heartbeat"]


def test_admin_alert_deduplicates_same_fault_during_cooldown(monkeypatch):
    import bot.notifier as notifier

    monkeypatch.setattr(notifier.cfg, "TELEGRAM_ADMIN_IDS", (101, 202))
    metadata = {}
    sent = []

    class Store:
        def get_meta(self, key):
            return metadata.get(key)

        def set_meta(self, key, value):
            metadata[key] = value

    class Bot:
        async def send_message(self, **kwargs):
            sent.append(kwargs["chat_id"])

    async def scenario():
        store, bot = Store(), Bot()
        first = await notifier.send_admin_alert(store, bot, "test_fault", "first")
        second = await notifier.send_admin_alert(store, bot, "test_fault", "repeat")
        assert first is True
        assert second is False

    asyncio.run(scenario())
    assert sent == [101, 202]
    assert "health:alert:test_fault" in metadata
