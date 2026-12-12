"""Per-chat display timezone: curated inline picker + free-text IANA entry.

Storage: SetupStore.meta prefs:display_tz:<chat_id> (validated IANA name).
Rendering happens at enqueue time in lifecycle._emit via
bot.notifier.display_zone_for. The AI assistant clock stays on server time (v1).
"""
from __future__ import annotations

import html
import uuid
from datetime import datetime, timedelta, timezone as _tz
from zoneinfo import ZoneInfo, available_timezones

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from bot.lifecycle import get_store
from bot.services.access_control import subscriber_required
from bot.utils import safe_edit
from bot.notifier import display_zone_for
from utils.time import format_display_time

REGIONS: dict[str, list[tuple[str, str]]] = {
    "🌍 Africa": [("Lagos", "Africa/Lagos"), ("Accra", "Africa/Accra"),
                  ("Nairobi", "Africa/Nairobi"), ("Johannesburg", "Africa/Johannesburg"),
                  ("Cairo", "Africa/Cairo"), ("Casablanca", "Africa/Casablanca")],
    "🇪🇺 Europe": [("London", "Europe/London"), ("Dublin", "Europe/Dublin"),
                  ("Paris", "Europe/Paris"), ("Berlin", "Europe/Berlin"),
                  ("Madrid", "Europe/Madrid"), ("Rome", "Europe/Rome"),
                  ("Athens", "Europe/Athens"), ("Istanbul", "Europe/Istanbul"),
                  ("Moscow", "Europe/Moscow")],
    "🌎 Americas": [("New York", "America/New_York"), ("Chicago", "America/Chicago"),
                   ("Denver", "America/Denver"), ("Los Angeles", "America/Los_Angeles"),
                   ("Toronto", "America/Toronto"), ("Mexico City", "America/Mexico_City"),
                   ("São Paulo", "America/Sao_Paulo"),
                   ("Buenos Aires", "America/Argentina/Buenos_Aires")],
    "🌏 Asia": [("Dubai", "Asia/Dubai"), ("Riyadh", "Asia/Riyadh"),
               ("Karachi", "Asia/Karachi"), ("Delhi", "Asia/Kolkata"),
               ("Dhaka", "Asia/Dhaka"), ("Bangkok", "Asia/Bangkok"),
               ("Singapore", "Asia/Singapore"), ("Hong Kong", "Asia/Hong_Kong"),
               ("Shanghai", "Asia/Shanghai"), ("Tokyo", "Asia/Tokyo")],
    "🌊 Oceania": [("Sydney", "Australia/Sydney"), ("Melbourne", "Australia/Melbourne"),
                  ("Perth", "Australia/Perth"), ("Auckland", "Pacific/Auckland")],
    "🕐 UTC": [("UTC", "UTC")],
}

_SESSIONS: dict[tuple[int, int], dict] = {}
_PENDING: set[tuple[int, int]] = set()
_CANONICAL = {z.lower(): z for z in available_timezones()}
_CANONICAL["utc"] = "UTC"


def resolve_zone(raw: str) -> str | None:
    candidate = _CANONICAL.get((raw or "").strip().lower())
    if candidate is None:
        return None
    try:
        ZoneInfo(candidate)
    except Exception:
        return None
    return candidate


def _offset_label(zone: str) -> str:
    try:
        delta = datetime.now(ZoneInfo(zone)).utcoffset() or timedelta(0)
        minutes = int(delta.total_seconds() // 60)
        sign = "+" if minutes >= 0 else "-"
        hours, mins = divmod(abs(minutes), 60)
        return f"UTC{sign}{hours}" + (f":{mins:02d}" if mins else "")
    except Exception:
        return "UTC?"


def _status_text(store, chat_id) -> str:
    zone = display_zone_for(store, chat_id)
    custom = store.display_timezone(chat_id)
    example = format_display_time(datetime.now(_tz.utc), zone=zone)
    source = "your preference" if custom else "server default"
    return ("🌐 <b>DISPLAY TIMEZONE</b>\n"
            f"Current: <code>{html.escape(zone)}</code> ({_offset_label(zone)}) — {source}\n"
            f"Example: <code>{html.escape(example)}</code>\n\n"
            "Alerts and history timestamps for this chat use this zone.\n"
            "<i>Stored timestamps and the AI assistant clock remain UTC/server time.</i>")


def _confirmation(store, chat_id, zone) -> str:
    example = format_display_time(datetime.now(_tz.utc), zone=zone)
    return (f"✅ Timestamps for this chat now display in <b>{html.escape(zone)}</b> "
            f"({_offset_label(zone)}).\nExample: <code>{html.escape(example)}</code>\n"
            "<i>Already-queued alerts keep their original formatting.</i>")


def _regions_keyboard(sid):
    rows = [[InlineKeyboardButton(name, callback_data=f"tz:{sid}:r:{i}")]
            for i, name in enumerate(REGIONS)]
    rows.append([InlineKeyboardButton("✏️ Type an IANA zone", callback_data=f"tz:{sid}:type"),
                 InlineKeyboardButton("↩️ Server default", callback_data=f"tz:{sid}:clear")])
    rows.append([InlineKeyboardButton("✖ Close", callback_data=f"tz:{sid}:close")])
    return InlineKeyboardMarkup(rows)


def _cities_keyboard(sid, region_index):
    entries = list(REGIONS.values())[region_index]
    rows = [[InlineKeyboardButton(f"{city} · {_offset_label(zone)}",
                                  callback_data=f"tz:{sid}:z:{region_index}:{i}")]
            for i, (city, zone) in enumerate(entries)]
    rows.append([InlineKeyboardButton("◀ Regions", callback_data=f"tz:{sid}:back"),
                 InlineKeyboardButton("✖ Close", callback_data=f"tz:{sid}:close")])
    return InlineKeyboardMarkup(rows)


@subscriber_required
async def timezone_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store()
    if store is None:
        await update.effective_message.reply_text("⚠️ Storage unavailable — timezone cannot be saved.")
        return
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    args = context.args or []
    if args:
        arg = " ".join(args).strip()
        if arg.lower() in {"clear", "reset", "default"}:
            store.set_display_timezone(chat_id, "")
            await update.effective_message.reply_text(
                "↩️ Reverted to the server default.\n" + _status_text(store, chat_id), parse_mode="HTML")
            return
        if arg.lower() == "status":
            await update.effective_message.reply_text(_status_text(store, chat_id), parse_mode="HTML")
            return
        zone = resolve_zone(arg)
        if zone is None:
            await update.effective_message.reply_text(
                f"⚠️ Unknown timezone <code>{html.escape(arg)}</code>.\n"
                "Use an IANA name like <code>Europe/London</code>, or /timezone to browse.",
                parse_mode="HTML")
            return
        store.set_display_timezone(chat_id, zone)
        await update.effective_message.reply_text(_confirmation(store, chat_id, zone), parse_mode="HTML")
        return
    sid = uuid.uuid4().hex[:8]
    _SESSIONS[(chat_id, user_id)] = {"id": sid}
    _PENDING.discard((chat_id, user_id))
    await update.effective_message.reply_text(
        _status_text(store, chat_id) + "\n\nChoose your region:",
        parse_mode="HTML", reply_markup=_regions_keyboard(sid))


async def handle_callback(update, context) -> None:
    query = update.callback_query
    chat_id, user_id = query.message.chat_id, query.from_user.id
    parts = query.data.split(":")
    if len(parts) < 3:
        return
    sid, action = parts[1], parts[2]
    store = get_store()
    if store is None:
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        "Notification storage is unavailable.")
        return
    if action == "close":
        _SESSIONS.pop((chat_id, user_id), None)
        _PENDING.discard((chat_id, user_id))
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        "Timezone menu closed.", reply_markup=None)
        return
    session = _SESSIONS.get((chat_id, user_id))
    if session is None or session["id"] != sid:
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        "This menu has expired. Send /timezone again.")
        return
    if action == "r":
        idx = int(parts[3])
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        f"<b>{list(REGIONS)[idx]}</b>\nPick your city/zone:",
                        parse_mode="HTML", reply_markup=_cities_keyboard(sid, idx))
        return
    if action == "back":
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        _status_text(store, chat_id) + "\n\nChoose your region:",
                        parse_mode="HTML", reply_markup=_regions_keyboard(sid))
        return
    if action == "z":
        city, zone = list(REGIONS.values())[int(parts[3])][int(parts[4])]
        store.set_display_timezone(chat_id, resolve_zone(zone) or zone)
        _SESSIONS.pop((chat_id, user_id), None)
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        _confirmation(store, chat_id, zone), parse_mode="HTML", reply_markup=None)
        return
    if action == "clear":
        store.set_display_timezone(chat_id, "")
        _SESSIONS.pop((chat_id, user_id), None)
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        "↩️ Reverted to the server default.\n" + _status_text(store, chat_id),
                        parse_mode="HTML", reply_markup=None)
        return
    if action == "type":
        _PENDING.add((chat_id, user_id))
        await safe_edit(context.bot, chat_id, query.message.message_id,
                        "✏️ Send me an IANA timezone name, e.g. <code>Europe/London</code>.\n"
                        "Send <code>cancel</code> to abort.", parse_mode="HTML", reply_markup=None)
        return


async def maybe_handle_text(update, context) -> bool:
    """Consume a pending free-text timezone entry before the AI handler sees it."""
    chat = getattr(update, "effective_chat", None)
    user = getattr(update, "effective_user", None)
    if chat is None or user is None or getattr(chat, "type", None) != "private":
        return False
    key = (chat.id, user.id)
    if key not in _PENDING:
        return False
    text = (getattr(update.effective_message, "text", "") or "").strip()
    if text.lower() in {"cancel", "/cancel"}:
        _PENDING.discard(key)
        await update.effective_message.reply_text(
            "Timezone entry cancelled. Send /timezone to reopen the menu.")
        return True
    zone = resolve_zone(text)
    if zone is None:
        await update.effective_message.reply_text(
            f"⚠️ <code>{html.escape(text)}</code> is not a known IANA timezone.\n"
            "Try e.g. <code>Europe/London</code>, or send <code>cancel</code>.", parse_mode="HTML")
        return True
    store = get_store()
    if store is None:
        _PENDING.discard(key)
        await update.effective_message.reply_text("⚠️ Storage unavailable — timezone not saved.")
        return True
    store.set_display_timezone(chat.id, zone)
    _PENDING.discard(key)
    await update.effective_message.reply_text(_confirmation(store, chat.id, zone), parse_mode="HTML")
    return True