import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor

import strategy.config as cfg
from strategy.config import (
    ALL_PAIRS, REGIME_MODE, FILTER_BAD_ARRAYS, ALLOW_REVERSAL_OVERRIDE,
)
import bot.state as state
from bot.utils import safe_send, safe_edit, format_time
from bot.keyboards import cancel_keyboard

_executor = ThreadPoolExecutor(max_workers=1)


def signal_key(signal, symbol):
    direction = getattr(signal, "direction", None)
    cisd = getattr(signal, "cisd", None)
    cisd_time = getattr(cisd, "cisd_bar_time", None)
    signal_symbol = getattr(signal, "symbol", None) or getattr(signal, "pair", None) or symbol
    return (str(signal_symbol).upper(), str(direction), str(cisd_time))


def add_unique_signals(existing, new_signals, symbol, existing_keys=None):
    keys = set(existing_keys or [])
    results = list(existing)
    added = []
    for signal in new_signals:
        key = signal_key(signal, symbol)
        if key in keys:
            continue
        keys.add(key)
        results.append(signal)
        added.append(signal)
    return results, keys, added


def commit_full_scan(signals, keys):
    state.ACTIVE_SIGNALS = list(signals)
    state.ACTIVE_SIGNAL_KEYS = set(keys)


def commit_single_scan(signals, keys):
    state.ACTIVE_SIGNALS.extend(signals)
    state.ACTIVE_SIGNAL_KEYS.update(keys)


async def _run_scan(symbol, scan_stage="M15"):
    """Run one symbol at the requested lifecycle cadence stage."""
    from bot.lifecycle import process_symbol
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _executor, lambda: process_symbol(symbol, scan_stage=scan_stage)
    )


async def _run_fast(symbol):
    """Fast M1 follow-up for one symbol (same worker thread as the scans)."""
    from bot.fast_monitor import check_symbol
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, lambda: check_symbol(symbol))


async def begin_scan(scan_type, symbol=None):
    if state.SCAN_LOCK.locked():
        return None
    await state.SCAN_LOCK.acquire()
    state.ACTIVE_SCAN = state.ScanState(
        scan_id=uuid.uuid4().hex[:12], scan_type=scan_type, symbol=symbol
    )
    return state.ACTIVE_SCAN


def cancel_scan(scan_state):
    # Cancel the current scan and immediately free the lock so a new scan
    # can start while this scan's in-flight asset operation finishes.
    if state.ACTIVE_SCAN is not scan_state:
        return False
    scan_state.cancel_event.set()
    state.ACTIVE_SCAN = None
    if state.SCAN_LOCK.locked():
        state.SCAN_LOCK.release()
    return True


def finish_scan(scan_state):
    # Only the current lock owner may release the global scan lock.
    if state.ACTIVE_SCAN is not scan_state:
        return False
    state.ACTIVE_SCAN = None
    if state.SCAN_LOCK.locked():
        state.SCAN_LOCK.release()
    return True


async def execute_subset_scan(context, chat_id, requested, status_msg, scan_state):
    temporary_signals = []
    temporary_keys = set()
    seen_keys = set(state.ACTIVE_SIGNAL_KEYS)
    errors = []
    scanned = 0
    was_cancelled = False
    total = len(requested)

    try:
        for idx, symbol in enumerate(requested, start=1):
            if scan_state.cancel_event.is_set():
                was_cancelled = True
                break
            try:
                result = await _run_scan(symbol)
                signals = result.signals or []
                scanned += 1
                for signal in signals:
                    key = signal_key(signal, symbol)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    temporary_keys.add(key)
                    temporary_signals.append(signal)
            except Exception:
                logger.exception("scan %s failed", symbol)
                errors.append((symbol, "scan failed"))

            await safe_edit(
                context.bot, chat_id, status_msg.message_id,
                f"🔍 *SUBSET SCAN*\n📡 Progress: {idx}/{total}\n🔄 Current: {symbol}\n"
                f"📈 New setups: {len(temporary_signals)}\n⚠️ Errors: {len(errors)}",
                reply_markup=cancel_keyboard(scan_state.scan_id)
            )
            if scan_state.cancel_event.is_set():
                was_cancelled = True
                break

        if was_cancelled:
            await safe_edit(
                context.bot, chat_id, status_msg.message_id,
                f"🛑 *SCAN CANCELLED*\nPairs processed: {scanned}/{total}\n"
                f"Uncommitted setups: {len(temporary_signals)}\n"
                f"Previous active setups have been preserved."
            )
            return

        commit_single_scan(temporary_signals, temporary_keys)
        state.LAST_SCAN_TIME = format_time()
        state.LAST_SCAN_SUMMARY = (
            f"Scanned {scanned}/{total} pairs. "
            f"Found {len(temporary_signals)} new signals. Errors: {len(errors)}."
        )
        for signal in temporary_signals:
            await safe_send(context.bot, chat_id, signal.format_telegram())

        summary = (
            f"🏁 *SUBSET SCAN COMPLETE*\n📡 Pairs scanned: {scanned}/{total}\n"
            f"📈 New setups: {len(temporary_signals)}\n⚠️ Errors: {len(errors)}\n"
        )
        if errors:
            summary += "\n*ERROR DETAILS*\n"
            for symbol, message in errors[:5]:
                summary += f"\n• {symbol}: {message[:150]}"
        await safe_edit(context.bot, chat_id, status_msg.message_id, summary)

    except Exception:
        logger.exception("SUBSET SCAN ERROR")
        await safe_send(context.bot, chat_id, "❌ Scan encountered an unexpected error")
    finally:
        finish_scan(scan_state)
