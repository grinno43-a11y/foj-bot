"""
bot/web_login.py
Slash command that mints a one-time login code for the FOJ's Forge website.

A user runs /login in a private Telegram chat with the bot. The bot mints a
short-lived single-use code bound to their numeric Telegram ID and shows it.
They paste that code into the website's login form; the web verifies it,
resolves their current role (admin / subscriber), and signs a session cookie.

Single-use + 5-minute TTL means a leaked code is only briefly usable and only
for the Telegram account that requested it. The code is bound to the user's
numeric ID, never to a username.
"""
from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

import strategy.config as cfg
from data.access_store import issue_login_code, get_access
from bot.services.access_control import role_for_user


async def login_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    user = update.effective_user
    if user is None:
        await message.reply_text("❌ Could not determine your Telegram account.")
        return
    user_id = int(user.id)
    role = role_for_user(user_id)
    if role not in {"admin", "subscriber"}:
        await message.reply_text(
            "🔒 Your FOJ subscription is not active, so the website cannot "
            "authorise you. Contact the administrator to activate access.\n\n"
            f"Your Telegram ID: <code>{user_id}</code>",
            parse_mode="HTML",
        )
        return

    try:
        code = issue_login_code(user_id)
    except Exception as exc:
        await message.reply_text(
            f"❌ Could not issue a login code: {type(exc).__name__}: {exc}"
        )
        return

    row = get_access(user_id) or {}
    plan = str(row.get("plan") or "monthly").upper()
    if role == "admin":
        access_line = "👑 <b>Administrator</b> — full control."
    else:
        paid_until = str(row.get("paid_until") or "N/A")
        access_line = f"📡 <b>Subscriber</b> ({plan} plan, valid until {paid_until})."

    host = str(getattr(cfg, "WEB_PUBLIC_URL", "") or "").strip().rstrip("/")
    if not host:
        host = "the FOJ's Forge website"

    await message.reply_text(
        "🔐 <b>FOJ's Forge — website login</b>\n\n"
        f"{access_line}\n\n"
        f"Your one-time code:\n"
        f"<code>{code}</code>\n\n"
        f"Open <b>{host}</b>, choose <i>Log in with code</i>, and enter this code.\n\n"
        f"⏳ This code is <b>single-use</b> and expires in <b>5 minutes</b>. "
        f"If it expires or you lose it, run <code>/login</code> again for a new one.",
        parse_mode="HTML",
    )
