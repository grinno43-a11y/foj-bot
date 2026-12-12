"""Owner-only commands for manual customer access administration."""
from __future__ import annotations

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from data.access_store import (
    grant_subscription, revoke_subscription, list_customers,
    record_admin_action, recent_admin_actions,
)
from bot.services.access_control import admin_required, role_for_user
from utils.time import format_display_time


async def myid_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    await update.effective_message.reply_text(
        f"Your Telegram numeric user ID: {user.id}\n"
        "Add this exact number to TELEGRAM_ADMIN_IDS in .env, then restart."
    )


@admin_required
async def grant_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    if not args:
        await update.effective_message.reply_text("Usage: /grant <telegram_user_id> [days] (default 30)")
        return
    try:
        user_id = int(args[0])
        days = int(args[1]) if len(args) > 1 else 30
        if user_id <= 0 or not 1 <= days <= 3650:
            raise ValueError
    except ValueError:
        await update.effective_message.reply_text("User ID must be positive and days must be 1–3650.")
        return
    row = grant_subscription(user_id, days=days)
    record_admin_action(update.effective_user.id, "GRANT_SUBSCRIPTION",
                        target_user_id=user_id, details=f"days={days}; plan=monthly")
    await update.effective_message.reply_text(
        f"✅ Subscriber access granted.\nUser: {user_id}\n"
        f"Plan: {row.get('plan')}\nExpires: {row.get('paid_until')}"
    )


@admin_required
async def revoke_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    if len(args) != 1:
        await update.effective_message.reply_text("Usage: /revoke <telegram_user_id>")
        return
    try:
        user_id = int(args[0])
        if user_id <= 0:
            raise ValueError
    except ValueError:
        await update.effective_message.reply_text("Provide a valid positive Telegram user ID.")
        return
    changed = revoke_subscription(user_id)
    record_admin_action(update.effective_user.id, "REVOKE_SUBSCRIPTION",
                        target_user_id=user_id, success=changed)
    await update.effective_message.reply_text(
        f"✅ Access revoked for {user_id}." if changed
        else f"No customer subscription record found for {user_id}."
    )


def users_page(offset: int = 0):
    rows = list_customers()
    page_size = 8
    page = rows[max(0, offset):max(0, offset) + page_size]
    lines = [f"<b>👥 CUSTOMER ACCOUNTS ({len(rows)})</b>", "━━━━━━━━━━━━━━━━━━━━"]
    buttons = []
    for row in page:
        uid = int(row["telegram_user_id"])
        effective = role_for_user(uid)
        status = "ACTIVE" if effective == "subscriber" else ("REVOKED" if row["subscription_status"] == "revoked" else "EXPIRED")
        lines.append(f"<code>{uid}</code> · {status} · {row['plan']} · {row['paid_until'] or 'no expiry'}")
        buttons.append([InlineKeyboardButton(f"👤 {uid} · {status}", callback_data=f"adm:user:{uid}")])
    nav = []
    if offset > 0: nav.append(InlineKeyboardButton("◀ Previous", callback_data=f"adm:users:{max(0, offset-page_size)}"))
    if offset + page_size < len(rows): nav.append(InlineKeyboardButton("Next ▶", callback_data=f"adm:users:{offset+page_size}"))
    if nav: buttons.append(nav)
    return "\n".join(lines), InlineKeyboardMarkup(buttons) if buttons else None


def audit_page(offset: int = 0):
    rows = recent_admin_actions(100)
    if not rows:
        return "<b>🧾 ADMIN AUDIT</b>\nNo administrative actions recorded yet.", None
    page_size = 6
    page = rows[max(0, offset):max(0, offset) + page_size]
    lines = ["<b>🧾 RECENT ADMIN ACTIONS</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for row in page:
        result = "✅" if row["success"] else "❌"
        target = f" → <code>{row['target_user_id']}</code>" if row["target_user_id"] else ""
        details = f"\n<i>{row['details']}</i>" if row["details"] else ""
        lines.append(f"{result} <b>{row['action']}</b>{target}\n<code>{format_display_time(row['created_at'])}</code>{details}")
    buttons = []
    nav = []
    if offset > 0: nav.append(InlineKeyboardButton("◀ Previous", callback_data=f"adm:audit:{max(0, offset-page_size)}"))
    if offset + page_size < len(rows): nav.append(InlineKeyboardButton("Next ▶", callback_data=f"adm:audit:{offset+page_size}"))
    if nav: buttons.append(nav)
    return "\n\n".join(lines), InlineKeyboardMarkup(buttons) if buttons else None


@admin_required
async def users_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, markup = users_page(0)
    await update.effective_message.reply_text(text if "CUSTOMER ACCOUNTS" in text else "No customer accounts have been created yet.",
                                              parse_mode="HTML", reply_markup=markup)


@admin_required
async def audit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text, markup = audit_page(0)
    await update.effective_message.reply_text(text if "No administrative" not in text else "No administrative actions recorded yet.",
                                              parse_mode="HTML", reply_markup=markup)
