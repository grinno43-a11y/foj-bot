import os
import asyncio
import logging
from datetime import datetime, timezone

from dotenv import load_dotenv
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters
from telegram.request import HTTPXRequest
from telegram import BotCommand, BotCommandScopeDefault, BotCommandScopeChat, MenuButtonCommands
from telegram.error import TimedOut, NetworkError, BadRequest

from data.market_data import initialize_data, shutdown_data
import strategy.config as cfg
import data.symbol_catalog as catalog
import bot.state as state
from bot import handlers
from bot.ai import handler as ai_handler
from bot.alerts_cmd import alerts_cmd
from bot.preferences_cmd import preferences_cmd
from bot import admin as admin_cmds
from bot import history_cmd
from bot import replay_cmd
from bot import intelligence_cmd
from bot import diagnostics_cmd
from bot import timezone_cmd
from bot import web_login

load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
PROXY_URL = os.getenv("PROXY_URL", None)

OUTBOX_POLL_SECONDS = 20
logger = logging.getLogger(__name__)
_SCAN_FAILURES: dict[str, int] = {}


async def error_handler(update: object, context) -> None:
    error = context.error
    if isinstance(error, TimedOut):
        print("âš ï¸ Network Timeout: Telegram API took too long.")
    elif isinstance(error, NetworkError):
        print("âš ï¸ Network Error: Telegram connection failed.")
    elif isinstance(error, BadRequest):
        print(f"Telegram BadRequest: {error}")
    else:
        print(f"âŒ Exception while handling update: {error}")


# ============================================================
# BACKGROUND LOOPS
# ============================================================
async def _outbox_loop(app):
    """Deliver persisted lifecycle alerts with delayed retries; duplicates remain possible after ambiguous timeouts."""
    from bot.notifier import drain_outbox
    from bot.lifecycle import get_store
    while True:
        try:
            store = get_store()
            if store is not None:
                from strategy.setup_identity import now_iso
                store.set_meta("health:outbox_heartbeat", now_iso())
                n = await drain_outbox(store, app.bot)
                if n:
                    print(f"ðŸ“¨ delivered {n} lifecycle alert(s)", flush=True)
                failed = store.outbox_counts().get("failed", 0)
                if failed:
                    from bot.notifier import send_admin_alert
                    await send_admin_alert(store, app.bot, "dead_letter_outbox",
                                           f"{failed} lifecycle notification(s) are permanently failed.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("outbox loop error")
        await asyncio.sleep(OUTBOX_POLL_SECONDS)


async def _autoscan_loop(app):
    """Per-symbol staged autoscan: H4 -> H1 -> M15 -> lifecycle monitoring."""
    from bot.scanner import _run_scan, begin_scan, finish_scan
    from bot.lifecycle import get_store, alert_chat_ids
    from bot.services.cadence import StageCadence, symbol_scan_stage

    cadence = StageCadence()
    while True:
        try:
            store_heartbeat = get_store()
            if store_heartbeat is not None:
                from strategy.setup_identity import now_iso
                store_heartbeat.set_meta("health:autoscan_heartbeat", now_iso())
            if not cfg.AUTO_SCAN_ENABLED:
                await asyncio.sleep(cfg.SCHEDULER_POLL_SECONDS)
                continue

            store = get_store()
            if store is None or not alert_chat_ids(store):
                await asyncio.sleep(cfg.SCHEDULER_POLL_SECONDS)
                continue

            pairs = list(cfg.ALL_PAIRS)
            cadence.reconcile(pairs)
            for sym in pairs:
                if not cadence.is_due(sym):
                    continue
                stage = symbol_scan_stage(store, sym)
                scan_state = await begin_scan("auto", sym)
                if scan_state is None:
                    break
                scan_succeeded = False
                try:
                    result = await _run_scan(sym, scan_stage=stage)
                    scan_succeeded = True
                    _SCAN_FAILURES[sym] = 0
                    state.LAST_SCAN_TIME = __import__(
                        "bot.utils", fromlist=["format_time"]
                    ).format_time()
                    state.LAST_SCAN_SUMMARY = (
                        f"Autoscan {sym}: stage={stage}; "
                        f"signals={len(result.signals or [])}."
                    )
                except Exception as exc:
                    _SCAN_FAILURES[sym] = _SCAN_FAILURES.get(sym, 0) + 1
                    logger.exception("autoscan %s [%s] failed", sym, stage)
                    if _SCAN_FAILURES[sym] >= 3:
                        from bot.notifier import send_admin_alert
                        await send_admin_alert(
                            store, app.bot, f"consecutive_symbol_scan_failures_{sym}",
                            f"{sym} has failed {_SCAN_FAILURES[sym]} consecutive scans. Latest: {type(exc).__name__}: {exc}",
                        )
                finally:
                    finish_scan(scan_state)

                # A transient provider/data error must not park a symbol for
                # four hours. Retry failed stages after a short backoff.
                if scan_succeeded:
                    next_stage = symbol_scan_stage(store, sym)
                    cadence.mark_scanned(sym, next_stage)
                else:
                    cadence.mark_retry(sym, seconds=60)

            await asyncio.sleep(cfg.SCHEDULER_POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"autoscan loop error: {type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(cfg.SCHEDULER_POLL_SECONDS)


async def _fast_monitor_loop(app):
    """After an entry alert, watch closed M1 candles for trigger / 50% / TP / SL."""
    from bot.scanner import _run_fast
    from bot.lifecycle import get_store, alert_chat_ids
    from bot.fast_monitor import fast_symbols

    while True:
        try:
            store_heartbeat = get_store()
            if store_heartbeat is not None:
                from strategy.setup_identity import now_iso
                store_heartbeat.set_meta("health:fast_monitor_heartbeat", now_iso())
            if not (cfg.AUTO_SCAN_ENABLED and cfg.FAST_MONITOR_ENABLED):
                await asyncio.sleep(cfg.FAST_MONITOR_POLL_SECONDS)
                continue
            store = get_store()
            if store is None or not alert_chat_ids(store):
                await asyncio.sleep(cfg.FAST_MONITOR_POLL_SECONDS)
                continue
            for sym in fast_symbols(store):
                try:
                    await _run_fast(sym)
                except Exception as exc:
                    logger.exception("fast monitor %s failed", sym)
            await asyncio.sleep(cfg.FAST_MONITOR_POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"fast monitor loop error: {type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(cfg.FAST_MONITOR_POLL_SECONDS)


async def _economic_calendar_loop(app):
    """Refresh the configured calendar feed and alert admins before high-impact events."""
    while True:
        try:
            if not getattr(cfg, "ECONOMIC_CALENDAR_ENABLED", False):
                await asyncio.sleep(60)
                continue
            from bot.lifecycle import get_store
            from data.economic_calendar import (
                currencies_for_symbol, refresh_calendar, upcoming_high_impact,
            )
            from bot.notifier import send_admin_alert
            store = get_store()
            if store is not None:
                try:
                    await asyncio.to_thread(refresh_calendar, store)
                    # Use the same currency mapping as signal context, but only
                    # warn for currencies represented by non-terminal setups.
                    active_rows = store.active_setups()
                    active_symbols = sorted({
                        str(row.get("symbol") or "").strip().upper()
                        for row in active_rows
                        if str(row.get("symbol") or "").strip()
                    })
                    events = (
                        upcoming_high_impact(
                            store, minutes=getattr(cfg, "NEWS_ALERT_MINUTES", 60)
                        )
                        if getattr(cfg, "NEWS_WARN_EXISTING", True) else []
                    )
                    for event in events:
                        currency = str(event.get("currency") or "").strip().upper()
                        if not currency:
                            continue
                        matching_symbols = [
                            symbol for symbol in active_symbols
                            if currency in currencies_for_symbol(symbol)
                        ]
                        # No matching active setup means no pair-specific warning.
                        if not matching_symbols:
                            continue
                        fault = "calendar_event_" + str(event["event_id"])
                        await send_admin_alert(
                            store, app.bot, fault,
                            f"{currency} {str(event.get('impact') or 'HIGH').lower()}-impact event "
                            f"in the next {getattr(cfg, 'NEWS_ALERT_MINUTES', 60)} minutes: "
                            f"{event['title']} at {event['event_time']} UTC. "
                            f"Relevant active setup symbols: {', '.join(matching_symbols)}. "
                            f"Forecast={event.get('forecast') or 'N/A'}; "
                            f"previous={event.get('previous') or 'N/A'}. "
                            "Alert-only policy: existing setups/positions remain active; "
                            "no automatic close or pause. "
                            "Calendar data by ShowMyTrades: "
                            "https://showmytrades.com/tools/economic-calendar",
                            cooldown_seconds=24 * 60 * 60,
                        )
                except Exception as exc:
                    await send_admin_alert(store, app.bot, "economic_calendar_feed_error",
                                           f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(cfg.ECONOMIC_CALENDAR_POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Economic calendar worker error")
            await asyncio.sleep(60)


def _recover_stuck_scan_lock(*, now=None, ceiling_seconds: int = 600) -> bool:
    """Release a scan lock only when its tracked ScanState exceeds the ceiling."""
    active = state.ACTIVE_SCAN
    if active is None or not state.SCAN_LOCK.locked():
        return False
    now = now or datetime.now(timezone.utc)
    started = getattr(active, "started_at", None)
    if started is None:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    elapsed = (now - started).total_seconds()
    if elapsed <= max(1, int(ceiling_seconds)):
        return False
    active.cancel_event.set()
    state.ACTIVE_SCAN = None
    if state.SCAN_LOCK.locked():
        state.SCAN_LOCK.release()
    logger.error("Released hung scan lock for scan_id=%s after %.0fs",
                 getattr(active, "scan_id", "unknown"), elapsed)
    return True


async def _ensure_worker_tasks(app, store, worker_factories=None):
    """Restart any worker task that exited, preserving a stable task registry."""
    from bot.notifier import send_admin_alert
    factories = worker_factories or {
        "outbox": _outbox_loop, "autoscan": _autoscan_loop,
        "fast_monitor": _fast_monitor_loop,
        "economic_calendar": _economic_calendar_loop,
    }
    tasks = app.bot_data.setdefault("worker_tasks", {})
    for name, factory in factories.items():
        task = tasks.get(name)
        if task is None or task.done():
            detail = "was missing" if task is None else (
                "cancelled unexpectedly" if task.cancelled() else "exited"
            )
            if task is not None and not task.cancelled():
                try:
                    error = task.exception()
                except Exception as exc:
                    error = exc
                if error:
                    detail += f" with {type(error).__name__}: {error}"
            logger.error("Background worker %s %s; restarting.", name, detail)
            await send_admin_alert(store, app.bot, "background_worker_restart",
                                   f"{name} worker {detail}; watchdog is restarting it.")
            tasks[name] = asyncio.create_task(factory(app), name=f"foj-{name}-worker")
    return tasks


async def _check_worker_heartbeats(store, bot, *, now=None):
    """Alert when a running worker stops refreshing its operational heartbeat.

    Autoscan and fast-monitor can spend longer in a work cycle than the outbox,
    so their thresholds are deliberately wider. This check alerts but does not
    blindly restart a task that may still own an active scan or executor thread.
    """
    from bot.notifier import send_admin_alert

    now = now or datetime.now(timezone.utc)
    checks = (
        ("outbox", "health:outbox_heartbeat", max(180, OUTBOX_POLL_SECONDS * 4)),
        ("autoscan", "health:autoscan_heartbeat",
         max(600, int(cfg.SCHEDULER_POLL_SECONDS) * 20)),
        ("fast_monitor", "health:fast_monitor_heartbeat",
         max(600, int(cfg.FAST_MONITOR_POLL_SECONDS) * 20)),
    )
    for name, key, threshold in checks:
        raw = store.get_meta(key)
        # A missing heartbeat is normal during initial worker startup. Once a
        # worker has written one, malformed or stale values are actionable.
        if not raw:
            continue
        try:
            stamp = datetime.fromisoformat(raw)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age = (now - stamp).total_seconds()
            if age > threshold:
                await send_admin_alert(
                    store, bot, f"stale_{name}_heartbeat",
                    f"{name} worker heartbeat is {int(age)} seconds old "
                    f"(threshold {threshold} seconds).",
                )
        except (TypeError, ValueError):
            await send_admin_alert(
                store, bot, f"invalid_{name}_heartbeat",
                f"Stored {name} worker heartbeat timestamp is invalid.",
            )


async def _health_watchdog_loop(app):
    """Monitor worker liveness, heartbeat freshness, MT5 health and scan locks."""
    worker_factories = {
        "outbox": _outbox_loop,
        "autoscan": _autoscan_loop,
        "fast_monitor": _fast_monitor_loop,
        "economic_calendar": _economic_calendar_loop,
    }
    while True:
        store = None
        try:
            from bot.lifecycle import get_store
            from bot.notifier import send_admin_alert
            store = get_store()
            if store is not None:
                if _recover_stuck_scan_lock():
                    await send_admin_alert(store, app.bot, "hung_scan_lock",
                                           "A scan exceeded the 10-minute safety ceiling; its lock was released.")
                await _ensure_worker_tasks(app, store, worker_factories)
                await _check_worker_heartbeats(store, app.bot)
                from data.market_data import health_check
                if not await asyncio.to_thread(health_check):
                    await send_admin_alert(store, app.bot, "mt5_terminal_disconnect",
                                           "MT5 terminal/bridge health check failed; recovery is being attempted.")
                from bot.lifecycle import alert_chat_ids
                if cfg.AUTO_SCAN_ENABLED and alert_chat_ids(store):
                    for symbol in cfg.ALL_PAIRS:
                        stamp_raw = store.get_meta(f"health:last_scan:{symbol}")
                        if not stamp_raw:
                            continue
                        try:
                            stamp = datetime.fromisoformat(stamp_raw)
                            if stamp.tzinfo is None:
                                stamp = stamp.replace(tzinfo=timezone.utc)
                            age = (datetime.now(timezone.utc) - stamp).total_seconds()
                            if age > 8 * 60 * 60:
                                await send_admin_alert(
                                    store, app.bot, f"stale_scan_{symbol}",
                                    f"{symbol} has no successful scan timestamp for {int(age / 3600)} hours.",
                                )
                        except ValueError:
                            await send_admin_alert(store, app.bot, f"invalid_scan_timestamp_{symbol}",
                                                   f"Stored last-scan timestamp for {symbol} is invalid.")
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Health watchdog error")
            if store is not None:
                try:
                    from bot.notifier import send_admin_alert
                    await send_admin_alert(store, app.bot, "health_watchdog_error",
                                           f"{type(exc).__name__}: {exc}")
                except Exception:
                    pass
            await asyncio.sleep(60)


async def _post_init(app):
    # Telegram's slash-command suggestions are separate from CommandHandler.
    public_commands = [
        BotCommand("start", "Open the FOJ command centre"),
        BotCommand("help", "Command guide"),
        BotCommand("scan", "Scan all watched assets"),
        BotCommand("scanpair", "Scan one watched asset"),
        BotCommand("scanpairs", "Select multiple assets to scan"),
        BotCommand("status", "System status"),
        BotCommand("setups", "View active setups"),
        BotCommand("lastscan", "Last scan details"),
        BotCommand("alerts", "Manage signal notifications"),
        BotCommand("preferences", "Choose notification categories"),
        BotCommand("timezone", "Set your display timezone"),
        BotCommand("history", "View persisted setup history"),
        BotCommand("notifications", "View your notification history"),
        BotCommand("stats", "View persisted setup analytics"),
        BotCommand("briefing", "Open upcoming news briefing"),
        BotCommand("calendar", "View upcoming economic events"),
        BotCommand("regime", "Classify the H4 market regime"),
        BotCommand("quality", "Inspect signal quality scoring"),
        BotCommand("verify", "Audit evidence for a symbol"),
        BotCommand("ask", "Ask FOJ AI about markets and setups"),
        BotCommand("report", "View strategy performance report"),
        BotCommand("watchlist", "View shared watchlist"),
        BotCommand("instruments", "Browse available instruments"),
        BotCommand("pairs", "List watched assets"),
        BotCommand("myid", "Show your Telegram ID"),
        BotCommand("nickname", "Set your assistant nickname"),
        BotCommand("memory", "Manage assistant memory"),
    ]
    admin_commands = public_commands + [
        BotCommand("addpair", "Add an instrument"),
        BotCommand("removepair", "Remove a watched instrument"),
        BotCommand("grant", "Grant subscriber access"),
        BotCommand("revoke", "Revoke subscriber access"),
        BotCommand("users", "List subscribers"),
        BotCommand("audit", "View administrative audit"),
    ]
    try:
        await app.bot.set_my_commands(public_commands, scope=BotCommandScopeDefault())
        await app.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        for admin_id in cfg.TELEGRAM_ADMIN_IDS:
            try:
                await app.bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=int(admin_id)))
                await app.bot.set_chat_menu_button(chat_id=int(admin_id), menu_button=MenuButtonCommands())
            except Exception as exc:
                print(f"command menu setup failed for admin {admin_id}: {exc}", flush=True)
    except Exception as exc:
        # UI setup is useful but must never prevent the trading/notification workers starting.
        print(f"Telegram command/menu setup failed: {type(exc).__name__}: {exc}", flush=True)
    app.bot_data["worker_tasks"] = {
        "outbox": asyncio.create_task(_outbox_loop(app), name="foj-outbox-worker"),
        "autoscan": asyncio.create_task(_autoscan_loop(app), name="foj-autoscan-worker"),
        "fast_monitor": asyncio.create_task(_fast_monitor_loop(app), name="foj-fast-monitor-worker"),
        "economic_calendar": asyncio.create_task(_economic_calendar_loop(app), name="foj-economic-calendar-worker"),
    }
    app.bot_data["watchdog_task"] = asyncio.create_task(
        _health_watchdog_loop(app), name="foj-health-watchdog"
    )
    app.bot_data["tasks"] = list(app.bot_data["worker_tasks"].values()) + [
        app.bot_data["watchdog_task"]
    ]
    try:
        from web.app import start_server
        start_server(bot=app.bot)
    except Exception as exc:
        print(f"FOJ's Forge web server failed to start: {type(exc).__name__}: {exc}", flush=True)
    print(
        f"ðŸ”” outbox drain every {OUTBOX_POLL_SECONDS}s | "
        f"staged autoscan {'ON' if cfg.AUTO_SCAN_ENABLED else 'OFF'} "
        "(H4:4h -> H1:1h -> M15:15m) | "
        f"fast entry monitor {'ON' if cfg.FAST_MONITOR_ENABLED else 'OFF'} "
        f"(M1, every {cfg.FAST_MONITOR_POLL_SECONDS}s)", flush=True
    )


async def _post_shutdown(app):
    tasks = list(app.bot_data.get("worker_tasks", {}).values())
    watchdog = app.bot_data.get("watchdog_task")
    if watchdog is not None:
        tasks.append(watchdog)
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    from bot.lifecycle import get_store
    store = get_store()
    if store is not None:
        store.close()
    from data.access_store import close_access_store
    close_access_store()
    try:
        from web.app import stop_server
        stop_server()
    except Exception:
        pass


def main():
    if not TOKEN:
        raise ValueError("TELEGRAM_BOT_TOKEN missing from .env")

    print("=" * 56, flush=True)
    print(f"ðŸ¤– BOT LABEL     : {cfg.BOT_LABEL}", flush=True)
    print(f"âš™ï¸  H4 OB ENGINE : {cfg.H4_OB_ENGINE}", flush=True)
    print(f"ðŸ“¡ DATA PROVIDER : {cfg.DATA_PROVIDER}", flush=True)
    print(f"ðŸ‘€ WATCHLIST     : {len(cfg.ALL_PAIRS)} assets", flush=True)
    print(f"ðŸŒ UNIVERSE      : {catalog.total_instruments()} instruments", flush=True)
    print(f"ðŸ”” AUTO SCAN     : {'ON' if cfg.AUTO_SCAN_ENABLED else 'OFF'}", flush=True)
    print(f"ðŸ§  AI ASSISTANT  : {'ENABLED' if cfg.AI_ENABLED and cfg.AI_API_KEY else 'DISABLED'}", flush=True)
    print(f"ðŸ” ADMIN ACCESS  : {len(cfg.TELEGRAM_ADMIN_IDS)} configured admin(s)", flush=True)
    print(f"ðŸ§± ARRAY FILTER  : {'ON' if cfg.FILTER_BAD_ARRAYS else 'OFF'}", flush=True)
    print("=" * 56, flush=True)

    print("Initializing data provider...", flush=True)
    initialize_data()

    custom_request = HTTPXRequest(
        connection_pool_size=8, connect_timeout=30.0, read_timeout=30.0,
        write_timeout=30.0, pool_timeout=30.0,
    )
    builder = (Application.builder().token(TOKEN).request(custom_request)
               .concurrent_updates(8)
               .post_init(_post_init).post_shutdown(_post_shutdown))
    if PROXY_URL:
        print("Using proxy: configured", flush=True)
        builder = builder.proxy(PROXY_URL).get_updates_proxy(PROXY_URL)
    app = builder.build()

    app.add_handler(CommandHandler("start", handlers.start))
    app.add_handler(CommandHandler("help", handlers.help_cmd))
    app.add_handler(CommandHandler("pairs", handlers.pairs_cmd))
    app.add_handler(CommandHandler("status", handlers.status_cmd))
    app.add_handler(CommandHandler("setups", handlers.setups_cmd))
    app.add_handler(CommandHandler("lastscan", handlers.lastscan_cmd))
    app.add_handler(CommandHandler("scan", handlers.scan))
    app.add_handler(CommandHandler("scanpair", handlers.scanpair_cmd))
    app.add_handler(CommandHandler("scanpairs", handlers.scanpairs_cmd))
    app.add_handler(CommandHandler("addpair", handlers.addpair_cmd))
    app.add_handler(CommandHandler("removepair", handlers.removepair_cmd))
    app.add_handler(CommandHandler("watchlist", handlers.watchlist_cmd))
    app.add_handler(CommandHandler("instruments", handlers.instruments_cmd))
    app.add_handler(CommandHandler("alerts", alerts_cmd))
    app.add_handler(CommandHandler("preferences", preferences_cmd))
    app.add_handler(CommandHandler("timezone", timezone_cmd.timezone_cmd))
    app.add_handler(CommandHandler("history", history_cmd.history_cmd))
    app.add_handler(CommandHandler("notifications", history_cmd.notifications_cmd))
    app.add_handler(CommandHandler("stats", history_cmd.stats_cmd))
    app.add_handler(CommandHandler("briefing", intelligence_cmd.briefing_cmd))
    app.add_handler(CommandHandler("calendar", intelligence_cmd.calendar_cmd))
    app.add_handler(CommandHandler("regime", diagnostics_cmd.regime_cmd))
    app.add_handler(CommandHandler("quality", diagnostics_cmd.quality_cmd))
    app.add_handler(CommandHandler("verify", diagnostics_cmd.verify_cmd))
    app.add_handler(CommandHandler("ask", ai_handler.ask_cmd))
    app.add_handler(CommandHandler("login", web_login.login_cmd))
    app.add_handler(CommandHandler("report", intelligence_cmd.report_cmd))
    app.add_handler(CommandHandler("replay", replay_cmd.replay_cmd))
    app.add_handler(CommandHandler("nickname", ai_handler.nickname_cmd))
    app.add_handler(CommandHandler("memory", ai_handler.memory_cmd))
    app.add_handler(CommandHandler("myid", admin_cmds.myid_cmd))
    app.add_handler(CommandHandler("grant", admin_cmds.grant_cmd))
    app.add_handler(CommandHandler("revoke", admin_cmds.revoke_cmd))
    app.add_handler(CommandHandler("users", admin_cmds.users_cmd))
    app.add_handler(CommandHandler("audit", admin_cmds.audit_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, ai_handler.handle_message))
    app.add_handler(CallbackQueryHandler(handlers.button_callback))
    app.add_error_handler(error_handler)

    print("FOJ Signal Bot running.", flush=True)
    try:
        app.run_polling()
    finally:
        from bot.scanner import _executor
        _executor.shutdown(wait=False)
        shutdown_data()


if __name__ == "__main__":
    main()
