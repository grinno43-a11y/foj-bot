import asyncio

import bot.state as state
from bot.scanner import begin_scan, cancel_scan, finish_scan


def _reset():
    if state.SCAN_LOCK.locked():
        state.SCAN_LOCK.release()
    state.ACTIVE_SCAN = None


def test_cancel_releases_lock_immediately_and_allows_new_scan():
    async def scenario():
        _reset()
        a = await begin_scan("single", "EURUSD")
        assert a is not None and state.SCAN_LOCK.locked()

        assert cancel_scan(a) is True
        assert a.cancel_event.is_set()
        assert state.ACTIVE_SCAN is None
        assert not state.SCAN_LOCK.locked()

        b = await begin_scan("single", "GBPUSD")
        assert b is not None and state.ACTIVE_SCAN is b and state.SCAN_LOCK.locked()

        assert finish_scan(a) is False
        assert state.ACTIVE_SCAN is b and state.SCAN_LOCK.locked()

        assert finish_scan(b) is True
        assert state.ACTIVE_SCAN is None and not state.SCAN_LOCK.locked()
    asyncio.run(scenario())


def test_stale_cancel_cannot_cancel_new_scan():
    async def scenario():
        _reset()
        a = await begin_scan("single", "EURUSD")
        assert cancel_scan(a) is True
        b = await begin_scan("single", "GBPUSD")

        assert cancel_scan(a) is False
        assert not b.cancel_event.is_set()
        assert state.ACTIVE_SCAN is b and state.SCAN_LOCK.locked()

        assert finish_scan(b) is True
        assert not state.SCAN_LOCK.locked()
    asyncio.run(scenario())


def test_finish_scan_only_releases_current_owner():
    async def scenario():
        _reset()
        a = await begin_scan("full")
        assert finish_scan(a) is True and not state.SCAN_LOCK.locked()

        b = await begin_scan("subset")
        assert finish_scan(a) is False
        assert state.ACTIVE_SCAN is b and state.SCAN_LOCK.locked()

        assert finish_scan(b) is True and not state.SCAN_LOCK.locked()
    asyncio.run(scenario())
