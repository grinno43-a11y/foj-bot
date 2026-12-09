"""Per-user lifecycle notification preferences."""

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from bot.lifecycle import get_store
from bot.services.access_control import subscriber_required

EVENT_CATEGORIES = {
    "NEW_OB": "order_block",
    "OB_MITIGATED": "mitigation",
    "H1_PULLBACK": "liquidity",
    "H1_SWEEP": "liquidity",
    "M15_CISD": "confirmation",
    "ENTRY_READY": "entry",
    "ENTRY_TRIGGERED": "entry",
    "TARGET_50_PERCENT": "trade_progress",
    "TARGET_HIT": "trade_outcome",
    "STOP_LOSS_HIT": "trade_outcome",
    "INVALIDATED": "invalidation",
}

LABELS = {
    "order_block": "Order block",
    "mitigation": "Mitigation",
    "liquidity": "Liquidity",
    "confirmation": "Confirmation",
    "entry": "Entry",
    "trade_progress": "Trade progress",
    "trade_outcome": "Trade outcome",
    "invalidation": "Invalidation",
}


def category_for_event(event_type):
    return EVENT_CATEGORIES.get(str(event_type).upper())


def preferences_keyboard(store, user_id):
    prefs = store.notification_preferences(user_id)
    rows = []

    for category, label in LABELS.items():
        enabled = prefs[category]
        mark = "ON" if enabled else "OFF"
        rows.append([
            InlineKeyboardButton(
                f"{label}: {mark}",
                callback_data=f"prefs:toggle:{category}",
            )
        ])

    rows.append([
        InlineKeyboardButton("Close", callback_data="prefs:close")
    ])

    return InlineKeyboardMarkup(rows)


def preferences_text(store, user_id):
    prefs = store.notification_preferences(user_id)
    lines = ["<b>NOTIFICATION PREFERENCES</b>", ""]
    lines.append("Choose which lifecycle alerts you want to receive.")
    lines.append("Your main /alerts subscription remains unchanged.")
    lines.append("")

    for category, label in LABELS.items():
        lines.append(
            f"{label}: <b>{'ON' if prefs[category] else 'OFF'}</b>"
        )

    return "\n".join(lines)


@subscriber_required
async def preferences_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    store = get_store()
    if store is None:
        await update.effective_message.reply_text(
            "Notification storage is unavailable."
        )
        return

    user_id = update.effective_user.id
    await update.effective_message.reply_text(
        preferences_text(store, user_id),
        parse_mode="HTML",
        reply_markup=preferences_keyboard(store, user_id),
    )
