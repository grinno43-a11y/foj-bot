"""bot/alerts_cmd.py — /alerts on|off|status. Subscriptions persist in SQLite."""
from __future__ import annotations

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

import strategy.config as cfg
from bot.lifecycle import get_store, alert_chat_ids, subscribe, unsubscribe
from bot.services.access_control import subscriber_required


@subscriber_required
async def alerts_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store()
    chat_id = update.effective_chat.id
    if store is None:
        await update.message.reply_text("⚠️ Storage unavailable — alerts cannot be enabled.")
        return
    args = context.args or []
    sub = args[0].lower() if args else "status"

    if sub in ("on", "start", "subscribe"):
        subscribe(store, chat_id, update.effective_user.id)
        await update.message.reply_text(
            "🔔 Lifecycle alerts ON for this chat.\n"
            "You will receive: NEW OB → MITIGATION → H1 SWEEP → M15 CISD →\n"
            "ENTRY READY → ENTRY TRIGGERED → HALFWAY → TP / SL / INVALIDATED.\n"
            f"Autoscan: {'ON' if cfg.AUTO_SCAN_ENABLED else 'OFF'} "
            "(H4 4h -> H1 1h -> M15 15m)\n"
            "Manual /scan also produces alerts.\n"
            "First scan of each symbol is seeded silently — no history spam."
        )
        # Onboarding snapshot: current live setups only, never replay history.
        active = store.active_setups()
        if active:
            from bot.notifier import render_notification, display_zone_for
            await update.effective_message.reply_text(
                "<b>📡 CURRENT MARKET OVERVIEW</b>\n"
                "These are the setups currently being tracked.\n",
                parse_mode="HTML")
            for row in active[:12]:
                body = render_notification(
                    row, row.get("state", "ACTIVE"),
                    "Currently active when you subscribed.",
                    zone=display_zone_for(store, chat_id))
                await update.effective_message.reply_text(body, parse_mode="HTML")
            if len(active) > 12:
                await update.effective_message.reply_text(f"…and {len(active)-12} more active setup(s). Use /setups for the live dashboard.")
        else:
            await update.effective_message.reply_text("📡 No active setups are currently recorded. New qualifying events will be sent as they occur.")
        return

    if sub in ("off", "stop", "unsubscribe"):
        unsubscribe(store, chat_id)
        await update.message.reply_text("🔕 Lifecycle alerts OFF for this chat.")
        return

    ids = alert_chat_ids(store)
    counts = store.outbox_counts()
    states = store.counts_by_state()
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔔 Turn alerts ON", callback_data="alert:on"),
                                      InlineKeyboardButton("🔕 Turn alerts OFF", callback_data="alert:off")]])
    await update.message.reply_text(
        "🔔 <b>ALERT SETTINGS</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"This chat subscribed: <b>{'YES' if chat_id in ids else 'NO'}</b>\n"
        f"Active subscribers: <b>{len(ids)}</b>\n"
        f"Autoscan: <b>{'ON' if cfg.AUTO_SCAN_ENABLED else 'OFF'}</b>\n"
        f"Watchlist: <b>{len(cfg.ALL_PAIRS)} assets</b>\n"
        f"Outbox: pending={counts.get('pending', 0)} · sent={counts.get('sent', 0)} · failed={counts.get('failed', 0)}\n"
        f"Setups tracked: <b>{sum(states.values())}</b>", parse_mode="HTML", reply_markup=keyboard
    )