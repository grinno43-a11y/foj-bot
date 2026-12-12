import asyncio
import html
import uuid

from telegram import Update
from telegram.ext import ContextTypes
from telegram.error import TimedOut, NetworkError, BadRequest

import strategy.config as cfg
import bot.state as state
import data.symbol_catalog as catalog
import data.watchlist_manager as wl
from bot.utils import safe_send, safe_edit, utc_now, format_time
from utils.time import format_display_time
from bot.keyboards import cancel_keyboard, selection_keyboard, selection_text
from bot import navigation
from bot.scanner import begin_scan, finish_scan, cancel_scan, execute_subset_scan, _run_scan, signal_key, commit_single_scan, commit_full_scan
from bot.services.access_control import admin_required, subscriber_required, is_admin
from data.access_store import record_admin_action


# ============================================================
# WATCHLIST MANAGEMENT — open universe, alias-aware, probe-gated
# ============================================================
def save_watchlist():
    wl.save_watchlist()


@admin_required
async def addpair_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if args:
        query = " ".join(args)
        status = await update.effective_message.reply_text(f"🔎 Resolving and probing <code>{query}</code>…", parse_mode="HTML")
        result = await asyncio.to_thread(wl.add_symbol, query)
        record_admin_action(update.effective_user.id, "ADD_INSTRUMENT",
                            details=f"query={query}; symbol={result.get('symbol')}", success=bool(result.get("added")))
        message = (f"✅ <b>Added {result['symbol']}</b>\nInstrument: <code>{result['instrument']}</code>\n"
                   f"Probe: {result['probe']}\nWatchlist: {result['watchlist_size']} assets" if result.get("added")
                   else f"⚠️ <b>Not added</b>\n{result.get('reason', 'Unknown reason')}\n{result.get('hint', '')}")
        await safe_edit(context.bot, update.effective_chat.id, status.message_id, message, parse_mode="HTML")
        return
    session, (text, markup) = navigation.start_navigation(update.effective_chat.id, update.effective_user.id, "add")
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=markup)


@admin_required
async def removepair_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if args:
        query = " ".join(args)
        result = await asyncio.to_thread(wl.remove_symbol, query)
        record_admin_action(update.effective_user.id, "REMOVE_INSTRUMENT",
                            details=f"query={query}; symbol={result.get('symbol')}", success=bool(result.get("removed")))
        await update.effective_message.reply_text(
            f"🗑 Removed <code>{result['symbol']}</code>. Watchlist: {result['watchlist_size']} assets." if result.get("removed")
            else f"⚠️ <code>{result.get('symbol', query)}</code> is not in the watchlist.", parse_mode="HTML")
        return
    if not cfg.ALL_PAIRS:
        await update.effective_message.reply_text("Your watchlist is empty.")
        return
    session, (text, markup) = navigation.start_navigation(update.effective_chat.id, update.effective_user.id, "remove")
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=markup)


@subscriber_required
async def watchlist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = await asyncio.to_thread(wl.list_watchlist)
    grouped = {}
    for row in data["watchlist"]:
        grouped.setdefault(row["category"].upper(), []).append(row["symbol"])
    lines = [f"📋 <b>SHARED WATCHLIST ({data['count']})</b>", "━━━━━━━━━━━━━━━━━━━━"]
    for category, symbols in sorted(grouped.items()):
        lines.append(f"<b>{category}</b>")
        lines.append("<code>" + ", ".join(symbols) + "</code>")
    await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML")


@subscriber_required
async def instruments_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Interactive catalog: asset class -> group -> paginated instruments."""
    args = context.args or []
    session, (text, markup) = navigation.start_navigation(update.effective_chat.id, update.effective_user.id, "browse")
    if args and args[0].lower() in catalog.CATEGORIES:
        text, markup = navigation.choose_category(session, args[0].lower())
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=markup)


# ============================================================
# START & HELP
# ============================================================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from bot.services.access_control import role_for_user
    role = role_for_user(update.effective_user.id if update.effective_user else None)
    if role == "none":
        await update.effective_message.reply_text(
            "🔒 <b>Welcome to FOJ Signals</b>\nThis account does not have an active subscription.\n"
            "Contact the administrator to activate access.\n"
            f"Telegram ID: <code>{update.effective_user.id}</code>", parse_mode="HTML")
        return
    admin = is_admin(update.effective_user.id)
    try:
        from bot.ai.memory import get_nickname
        assistant_name = get_nickname(update.effective_chat.id) or "FOJ AI"
    except Exception:
        assistant_name = "FOJ AI"
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    rows = [
        [InlineKeyboardButton("🔍 Scan all", callback_data="home:scan"), InlineKeyboardButton("🎯 Scan asset", callback_data="home:scanpair")],
        [InlineKeyboardButton("📈 Active setups", callback_data="home:setups"), InlineKeyboardButton("🩺 System health", callback_data="home:status")],
        [InlineKeyboardButton("📚 Setup history", callback_data="home:history"), InlineKeyboardButton("📊 Analytics", callback_data="home:stats")],
        [InlineKeyboardButton("📰 News briefing", callback_data="home:briefing"), InlineKeyboardButton("🧾 Performance report", callback_data="home:report")],
        [InlineKeyboardButton("🌡 Market regime", callback_data="home:regime"), InlineKeyboardButton("🏅 Signal quality", callback_data="home:quality")],
        [InlineKeyboardButton("🔔 Alert settings", callback_data="home:alerts"), InlineKeyboardButton("📋 Watchlist", callback_data="home:watchlist")],
        [InlineKeyboardButton("🕒 Last scan", callback_data="home:lastscan"), InlineKeyboardButton("🌐 Instruments", callback_data="home:instruments")],
        [InlineKeyboardButton("🌐 Timezone", callback_data="home:timezone")],
    ]
    if admin:
        rows.extend([[InlineKeyboardButton("➕ Add instrument", callback_data="home:add"), InlineKeyboardButton("➖ Remove instrument", callback_data="home:remove")],
                     [InlineKeyboardButton("👥 Subscribers", callback_data="home:users"), InlineKeyboardButton("🧾 Admin audit", callback_data="home:audit")]])
    text = (
        f"<b>◈ FOJ TERMINAL</b>  <code>MARKET INTELLIGENCE</code>\n"
        f"🤖 Assistant: <b>{html.escape(assistant_name)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🟢 <b>CORE SYSTEM ONLINE</b>\n"
        f"📡 Watchlist <b>{len(cfg.ALL_PAIRS)}</b> assets  ·  🌐 Universe <b>{catalog.total_instruments()}</b>\n"
        f"⚙️ Regime filter <code>{cfg.REGIME_MODE.upper()}</code>  ·  Array filter <code>{'ON' if cfg.FILTER_BAD_ARRAYS else 'OFF'}</code>\n"
        "🧭 Pipeline <code>H4 → H1 → M15</code>  ·  Auto execution <b>OFF</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<b>COMMAND DECK</b>\n"
        "Choose a module below, or type <code>/</code> to open the command list.\n"
        "<i>STRUCTURE  ·  PATIENCE  ·  EXECUTION</i>"
    )
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)


# ============================================================
# MONITORING COMMANDS
# ============================================================
@subscriber_required
async def pairs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = await asyncio.to_thread(wl.list_watchlist)
    grouped = {}
    for row in data["watchlist"]:
        grouped.setdefault(row["category"].upper(), []).append(row["symbol"])
    lines = [f"📋 <b>WATCHED ASSETS ({data['count']})</b>"]
    for category, symbols in sorted(grouped.items()):
        lines.extend([f"<b>{category}</b>", "<code>" + ", ".join(symbols) + "</code>"])
    await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML")


@subscriber_required
async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uptime = utc_now() - state.BOT_START_TIME
    hours, remainder = divmod(int(uptime.total_seconds()), 3600)
    minutes, seconds = divmod(remainder, 60)
    if state.ACTIVE_SCAN:
        scan_desc = f"{state.ACTIVE_SCAN.scan_type.upper()} RUNNING"
        if state.ACTIVE_SCAN.symbol: scan_desc += f" ({state.ACTIVE_SCAN.symbol})"
    else:
        scan_desc = "IDLE"
    try:
        from data.market_data import health_check
        mt5_ok = await asyncio.to_thread(health_check)
        mt5_status = "🟢 CONNECTED" if mt5_ok else "🔴 UNAVAILABLE"
    except Exception:
        mt5_status = "⚠️ UNKNOWN"
    text = (
        "<b>◈ FOJ TERMINAL  /  SYSTEM HEALTH</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        "🟢 <b>Bot Status:</b> ONLINE\n"
        f"📡 <b>MT5 Provider:</b> {mt5_status}\n"
        f"⚙️ <b>Scan State:</b> {scan_desc}\n"
        f"⏱ <b>Uptime:</b> {hours}h {minutes}m {seconds}s\n"
        f"🕒 <b>Last Scan:</b> {format_display_time(state.LAST_SCAN_TIME)}\n"
        f"📈 <b>Active Setups:</b> {len(state.ACTIVE_SIGNALS)}\n"
        f"📡 <b>Watchlist:</b> {len(cfg.ALL_PAIRS)} assets\n"
        f"🌐 <b>Universe:</b> {catalog.total_instruments()} instruments\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    try:
        from bot.lifecycle import get_store
        store = get_store()
        if store is not None:
            health = store.delivery_health()
            counts = health["counts"]
            text += ("\n<b>NOTIFICATION DELIVERY</b>\n"
                     f"Pending: <code>{counts.get('pending', 0)}</code>\n"
                     f"Sent: <code>{counts.get('sent', 0)}</code>\n"
                     f"Failed: <code>{counts.get('failed', 0)}</code>\n"
                     f"Cancelled: <code>{counts.get('cancelled', 0)}</code>\n"
                     f"Last delivery: <code>{format_display_time(health.get('last_sent_at')) if health.get('last_sent_at') else 'Never'}</code>\n"
                     f"Outbox worker: <code>{format_display_time(health.get('last_worker_heartbeat')) if health.get('last_worker_heartbeat') else 'No heartbeat yet'}</code>\n"
                     f"Oldest pending: <code>{format_display_time(health.get('oldest_pending_at')) if health.get('oldest_pending_at') else 'None'}</code>")
            scan_rows = health.get("last_scans", {})
            if scan_rows:
                text += "\n<b>LAST SCAN BY SYMBOL</b>\n" + "\n".join(
                    f"<code>{sym}</code> · <code>{format_display_time(stamp)}</code>" for sym, stamp in sorted(scan_rows.items())[:12]
                )
        await update.effective_message.reply_text(text, parse_mode="HTML")
        return
    except Exception as exc:
        print(f"status notification health unavailable: {exc}")
    await update.effective_message.reply_text(text, parse_mode="HTML")


@subscriber_required
async def setups_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not state.ACTIVE_SIGNALS:
        await update.message.reply_text("📈 No active setups found. Run `/scan` first.", parse_mode="Markdown")
        return
    await update.message.reply_text(f"📈 *ACTIVE SETUPS ({len(state.ACTIVE_SIGNALS)})*", parse_mode="Markdown")
    for signal in state.ACTIVE_SIGNALS:
        await safe_send(context.bot, update.effective_chat.id, signal.format_telegram())


@subscriber_required
async def lastscan_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "🕒 *LAST SCAN DETAILS*\n━━━━━━━━━━━━━━━━━━━━\n"
        f"⏱ *Time:* {state.LAST_SCAN_TIME}\n"
        f"📝 *Summary:* {state.LAST_SCAN_SUMMARY}\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


# ============================================================
# SCAN COMMANDS
# ============================================================
@subscriber_required
async def scanpair_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if state.SCAN_LOCK.locked():
        await update.effective_message.reply_text("⚠️ A scan is already in progress.")
        return
    session, (text, markup) = navigation.start_navigation(update.effective_chat.id, update.effective_user.id, "scan")
    await update.effective_message.reply_text(text, parse_mode="HTML", reply_markup=markup)


@subscriber_required
async def scanpairs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    available = tuple(cfg.ALL_PAIRS)
    if not available:
        await update.effective_message.reply_text("⚠️ Your watchlist is empty.")
        return
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    sel_key = (chat_id, user_id)
    state.PAIR_SELECTIONS.pop(sel_key, None)
    selection = state.SelectionState(
        selection_id=uuid.uuid4().hex[:8], chat_id=chat_id, user_id=user_id, available_pairs=available
    )
    state.PAIR_SELECTIONS[sel_key] = selection
    await update.effective_message.reply_text(
        selection_text(selection), parse_mode="Markdown", reply_markup=selection_keyboard(selection)
    )


@subscriber_required
async def scan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    scan_state = await begin_scan("full")
    if scan_state is None:
        await update.effective_message.reply_text("⚠️ A scan is already in progress.")
        return
    chat_id = update.effective_chat.id
    pairs_to_scan = list(cfg.ALL_PAIRS)
    if not pairs_to_scan:
        finish_scan(scan_state)
        await update.effective_message.reply_text(
            "Watchlist is empty. Add an instrument first:\n"
            "/addpair EURUSD  ·  /addpair gold  ·  /addpair ustec\n"
            "/instruments indices  to browse what MT5 offers."
        )
        return
    temp_sigs, temp_keys, errors = [], set(), []
    scanned, total_sigs, was_cancelled = 0, 0, False
    try:
        status_msg = await update.effective_message.reply_text(
            f"🔍 Starting full-market scan...\n📡 Assets: {len(pairs_to_scan)}",
            reply_markup=cancel_keyboard(scan_state.scan_id)
        )
        for idx, symbol in enumerate(pairs_to_scan, start=1):
            if scan_state.cancel_event.is_set():
                was_cancelled = True; break
            try:
                result = await _run_scan(symbol)
                signals = result.signals or []
                scanned += 1
                for sig in signals:
                    key = signal_key(sig, symbol)
                    if key in temp_keys: continue
                    temp_keys.add(key); temp_sigs.append(sig)
                total_sigs += len(signals)
            except Exception as exc:
                errors.append((symbol, str(exc)))
            await safe_edit(
                context.bot, chat_id, status_msg.message_id,
                f"🔍 *FULL MARKET SCAN*\n📡 Progress: {idx}/{len(pairs_to_scan)}\n"
                f"🔄 Current: {symbol}\n📈 Setups found: {total_sigs}\n⚠️ Errors: {len(errors)}",
                reply_markup=cancel_keyboard(scan_state.scan_id)
            )
            if scan_state.cancel_event.is_set():
                was_cancelled = True; break
        if was_cancelled:
            await safe_edit(context.bot, chat_id, status_msg.message_id,
                            f"🛑 *SCAN CANCELLED*\nPairs processed: {scanned}/{len(pairs_to_scan)}\n"
                            f"Uncommitted setups: {len(temp_sigs)}\nPrevious active setups have been preserved.")
            return
        commit_full_scan(temp_sigs, temp_keys)
        state.LAST_SCAN_TIME = format_time()
        state.LAST_SCAN_SUMMARY = f"Scanned {scanned}/{len(pairs_to_scan)} pairs. Found {total_sigs} signals. Errors: {len(errors)}."
        for sig in temp_sigs:
            await safe_send(context.bot, chat_id, sig.format_telegram())
        summary = (f"🏁 *SCAN COMPLETE*\n📡 Pairs scanned: {scanned}/{len(pairs_to_scan)}\n"
                   f"📈 Signals found: {len(temp_sigs)}\n⚠️ Errors: {len(errors)}\n")
        if errors:
            summary += "\n*ERROR DETAILS*\n"
            for sym, msg in errors[:5]: summary += f"\n• {sym}: {msg[:150]}"
        await safe_edit(context.bot, chat_id, status_msg.message_id, summary)
    except Exception as exc:
        print(f"FULL SCAN ERROR: {exc}")
        await safe_send(context.bot, chat_id, f"❌ Full scan encountered an unexpected error: {exc}")
    finally:
        finish_scan(scan_state)


# ============================================================
# CALLBACK HANDLER
# ============================================================
@subscriber_required
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try: await query.answer()
    except (TimedOut, NetworkError, BadRequest): pass
    data = query.data
    if data.startswith("tz:"):
        from bot import timezone_cmd
        await timezone_cmd.handle_callback(update, context)
        return
    if data.startswith("nav:"):
        parts = data.split(":")
        sid, action = parts[1], parts[2]
        session = navigation.get_session(query.message.chat_id, query.from_user.id, sid)
        if session is None:
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, "This menu has expired. Send the command again.")
            return
        if action == "close":
            navigation.SESSIONS.pop((query.message.chat_id, query.from_user.id), None)
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, "Menu closed.")
            return
        if action == "cat":
            text, markup = navigation.choose_category(session, parts[3])
        elif action == "grp":
            text, markup = navigation.choose_group(session, int(parts[3]))
        elif action == "page":
            session["page"] = max(0, int(parts[3])); text, markup = navigation.render(session)
        elif action == "back":
            text, markup = navigation.back(session)
        elif action == "item":
            index = int(parts[3])
            if not 0 <= index < len(session["items"]):
                await query.answer("That selection is no longer available.", show_alert=True); return
            item = session["items"][index]
            kind = session["kind"]
            if kind == "scan":
                symbol = item["symbol"]
                scan_state = await begin_scan("single", symbol)
                if scan_state is None:
                    await query.answer("Another scan is already running.", show_alert=True); return
                await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                                f"🔍 Scanning <code>{symbol}</code>…", reply_markup=cancel_keyboard(scan_state.scan_id), parse_mode="HTML")
                try:
                    result = await _run_scan(symbol)
                    if scan_state.cancel_event.is_set():
                        await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                                        f"🛑 <b>{symbol} scan cancelled.</b>", parse_mode="HTML", reply_markup=None)
                        return
                    signals = result.signals or []
                    fresh, keys = [], set()
                    for sig in signals:
                        key = signal_key(sig, symbol)
                        if key not in state.ACTIVE_SIGNAL_KEYS and key not in keys:
                            keys.add(key); fresh.append(sig)
                    commit_single_scan(fresh, keys)
                    state.LAST_SCAN_TIME = format_time()
                    state.LAST_SCAN_SUMMARY = f"Scanned {symbol}. Found {len(signals)} setup(s); {len(fresh)} new."
                    for sig in fresh: await safe_send(context.bot, query.message.chat_id, sig.format_telegram())
                    await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                                    f"✅ <b>{symbol} scan complete</b>\nNew setups: {len(fresh)}", parse_mode="HTML", reply_markup=None)
                except Exception as exc:
                    await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                                    f"❌ <b>{symbol} scan failed</b>\n<code>{str(exc)[:500]}</code>", parse_mode="HTML", reply_markup=None)
                finally:
                    finish_scan(scan_state)
                return
            if kind == "browse":
                text = (f"<b>{item['symbol']}</b>\nInstrument: <code>{item['instrument']}</code>\n"
                        f"Category: {session['category']}\nUse /addpair {item['symbol']} if you are an administrator.")
                await safe_edit(context.bot, query.message.chat_id, query.message.message_id, text, parse_mode="HTML")
                return
            if kind == "add":
                await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                                f"🔎 Probing <code>{item['symbol']}</code>…", parse_mode="HTML")
                result = await asyncio.to_thread(wl.add_symbol, item["symbol"])
                record_admin_action(query.from_user.id, "ADD_INSTRUMENT", details=f"symbol={item['symbol']}; instrument={item['instrument']}", success=bool(result.get("added")))
                msg = (f"✅ <b>Added {result['symbol']}</b>\nInstrument: <code>{result['instrument']}</code>\nWatchlist: {result['watchlist_size']}" if result.get("added")
                       else f"⚠️ <b>Not added</b>\n{result.get('reason')}\n{result.get('detail') or result.get('hint') or ''}")
                await safe_send(context.bot, query.message.chat_id, msg, parse_mode="HTML")
                navigation.SESSIONS.pop((query.message.chat_id, query.from_user.id), None)
                return
            if kind == "remove":
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                session["pending_symbol"] = item["symbol"]
                markup = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Confirm removal", callback_data=f"nav:{sid}:confirm"), InlineKeyboardButton("❌ Cancel", callback_data=f"nav:{sid}:close")]])
                await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                                f"⚠️ <b>Confirm removal</b>\nRemove <code>{item['symbol']}</code> from the shared watchlist?", reply_markup=markup, parse_mode="HTML")
                return
        elif action == "confirm":
            symbol = session.get("pending_symbol")
            if not symbol:
                await query.answer("No pending removal.", show_alert=True); return
            result = await asyncio.to_thread(wl.remove_symbol, symbol)
            record_admin_action(query.from_user.id, "REMOVE_INSTRUMENT", details=f"symbol={symbol}", success=bool(result.get("removed")))
            navigation.SESSIONS.pop((query.message.chat_id, query.from_user.id), None)
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                            f"🗑 <b>{symbol}</b> removed. Watchlist: {result.get('watchlist_size', len(cfg.ALL_PAIRS))} assets.", parse_mode="HTML", reply_markup=None)
            return
        else:
            return
        await safe_edit(context.bot, query.message.chat_id, query.message.message_id, text, reply_markup=markup, parse_mode="HTML")
        return
    if data.startswith("adm:"):
        if not is_admin(query.from_user.id):
            await query.answer("Administrator access required.", show_alert=True); return
        parts = data.split(":")
        from bot import admin as admin_ui
        if parts[1] == "users":
            text, markup = admin_ui.users_page(int(parts[2]))
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, text, reply_markup=markup, parse_mode="HTML"); return
        if parts[1] == "audit":
            text, markup = admin_ui.audit_page(int(parts[2]))
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, text, reply_markup=markup, parse_mode="HTML"); return
        if parts[1] == "user":
            from data.access_store import get_access
            uid = int(parts[2]); row = get_access(uid)
            if not row:
                await safe_edit(context.bot, query.message.chat_id, query.message.message_id, "Customer record not found."); return
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("🔒 Revoke access", callback_data=f"adm:revokeconfirm:{uid}")],
                                           [InlineKeyboardButton("◀ Back to users", callback_data="adm:users:0")]])
            effective = admin_ui.role_for_user(uid)
            text = (f"<b>👤 CUSTOMER PROFILE</b>\nID: <code>{uid}</code>\n"
                    f"Status: <b>{effective.upper()}</b>\nPlan: <code>{row.get('plan')}</code>\n"
                    f"Expires: <code>{row.get('paid_until') or 'Not set'}</code>")
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, text, reply_markup=markup, parse_mode="HTML"); return
        if parts[1] == "revokeconfirm":
            uid = int(parts[2])
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Confirm revoke", callback_data=f"adm:revoke:{uid}"),
                                            InlineKeyboardButton("Cancel", callback_data=f"adm:user:{uid}")]])
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                            f"⚠️ <b>Confirm access revocation</b>\nRevoke subscriber <code>{uid}</code>?", reply_markup=markup, parse_mode="HTML"); return
        if parts[1] == "revoke":
            uid = int(parts[2])
            from data.access_store import revoke_subscription, record_admin_action
            changed = revoke_subscription(uid)
            record_admin_action(query.from_user.id, "REVOKE_SUBSCRIPTION", target_user_id=uid, success=changed)
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                            f"{'✅ Access revoked' if changed else 'ℹ️ No active customer record'} for <code>{uid}</code>.", parse_mode="HTML", reply_markup=None); return
    if data.startswith("prefs:"):
        from bot.lifecycle import get_store
        from bot.preferences_cmd import (
            LABELS, preferences_keyboard, preferences_text,
        )
        store = get_store()
        if store is None:
            await safe_edit(
                context.bot, query.message.chat_id,
                query.message.message_id,
                "Notification storage is unavailable.",
            )
            return
        parts = data.split(":")
        if len(parts) == 2 and parts[1] == "close":
            await safe_edit(
                context.bot, query.message.chat_id,
                query.message.message_id,
                "Notification preferences closed.",
                reply_markup=None,
            )
            return
        if len(parts) == 3 and parts[1] == "toggle":
            category = parts[2]
            if category not in LABELS:
                await safe_edit(
                    context.bot, query.message.chat_id,
                    query.message.message_id,
                    "Invalid preference selection.",
                    reply_markup=None,
                )
                return
            user_id = query.from_user.id
            current = store.notification_category_enabled(user_id, category)
            store.set_notification_preference(
                user_id, category, not current
            )
            await safe_edit(
                context.bot, query.message.chat_id,
                query.message.message_id,
                preferences_text(store, user_id),
                parse_mode="HTML",
                reply_markup=preferences_keyboard(store, user_id),
            )
            return
    if data.startswith("alert:"):
        from bot.lifecycle import get_store, subscribe, unsubscribe, alert_chat_ids
        store = get_store()
        if store is None:
            await query.answer("Alert storage unavailable.", show_alert=True); return
        if data == "alert:on":
            subscribe(store, query.message.chat_id, query.from_user.id)
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                            "🔔 <b>Alerts enabled.</b> You will receive future qualifying lifecycle events.\nUse /setups for the current setup overview.", parse_mode="HTML", reply_markup=None)
            active = store.active_setups()
            if active:
                from bot.notifier import render_notification, display_zone_for
                for row in active[:10]:
                    await safe_send(context.bot, query.message.chat_id,
                                    render_notification(row, row.get("state", "ACTIVE"),
                                                        "Current setup snapshot at subscription.",
                                                        zone=display_zone_for(store, query.message.chat_id)),
                                    parse_mode="HTML")
        else:
            unsubscribe(store, query.message.chat_id)
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                            "🔕 <b>Alerts disabled.</b> Pending notifications for this chat have been cancelled.", parse_mode="HTML", reply_markup=None)
        return
    if data.startswith("home:"):
        action = data.split(":", 1)[1]
        if action in {"instruments", "add", "remove"}:
            if action in {"add", "remove"} and not is_admin(query.from_user.id):
                await query.answer("Administrator access required.", show_alert=True); return
            session, (text, markup) = navigation.start_navigation(query.message.chat_id, query.from_user.id, {"instruments":"browse", "add":"add", "remove":"remove"}[action])
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, text, reply_markup=markup, parse_mode="HTML"); return
        if action == "status":
            from types import SimpleNamespace
            await status_cmd(update, SimpleNamespace(args=[]))
            return
        if action == "timezone":
            from types import SimpleNamespace
            from bot import timezone_cmd
            await timezone_cmd.timezone_cmd(update, SimpleNamespace(args=[]))
            return
        if action in {"history", "stats", "briefing", "report", "regime", "quality"}:
            from types import SimpleNamespace
            from bot import diagnostics_cmd, history_cmd, intelligence_cmd
            routed = {
                "history": history_cmd.history_cmd,
                "stats": history_cmd.stats_cmd,
                "briefing": intelligence_cmd.briefing_cmd,
                "report": intelligence_cmd.report_cmd,
                "regime": diagnostics_cmd.regime_cmd,
                "quality": diagnostics_cmd.quality_cmd,
            }
            await routed[action](update, SimpleNamespace(args=[]))
            return
        if action == "setups":
            if not state.ACTIVE_SIGNALS:
                await safe_edit(context.bot, query.message.chat_id, query.message.message_id, "📈 No active setups currently."); return
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, f"📈 <b>ACTIVE SETUPS ({len(state.ACTIVE_SIGNALS)})</b>", parse_mode="HTML")
            for sig in state.ACTIVE_SIGNALS: await safe_send(context.bot, query.message.chat_id, sig.format_telegram())
            return
        if action == "watchlist":
            rows = await asyncio.to_thread(wl.list_watchlist)
            grouped = {}
            for item in rows["watchlist"]: grouped.setdefault(item["category"], []).append(item["symbol"])
            body = "<b>📋 SHARED WATCHLIST</b>\n" + "\n".join(f"<b>{k.upper()}</b>: {', '.join(v)}" for k,v in grouped.items())
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, body or "Watchlist empty.", parse_mode="HTML"); return
        if action == "lastscan":
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, f"🕒 <b>LAST SCAN</b>\n{state.LAST_SCAN_TIME}\n{state.LAST_SCAN_SUMMARY}", parse_mode="HTML"); return
        if action == "alerts":
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup
            markup = InlineKeyboardMarkup([[InlineKeyboardButton("🔔 Alerts ON", callback_data="alert:on"),
                                            InlineKeyboardButton("🔕 Alerts OFF", callback_data="alert:off")]])
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                            "🔔 <b>ALERT SETTINGS</b>\nChoose whether this chat receives lifecycle notifications.",
                            reply_markup=markup, parse_mode="HTML"); return
        if action == "scan":
            await scan(update, context); return
        if action == "scanpair":
            await scanpair_cmd(update, context); return
        if action == "users":
            from bot.admin import users_cmd
            await users_cmd(update, context); return
        if action == "audit":
            from bot.admin import audit_cmd
            await audit_cmd(update, context); return
    if data.startswith(("sp:", "spall:", "spclear:", "spok:", "spcancel:")):
        parts = data.split(":")
        sel_id = parts[1]
        chat_id, user_id = query.message.chat_id, query.from_user.id
        sel_key = (chat_id, user_id)
        selection = state.PAIR_SELECTIONS.get(sel_key)
        if selection is None or selection.selection_id != sel_id:
            await safe_edit(context.bot, chat_id, query.message.message_id, "ℹ️ This selection session has expired.")
            return
        if data.startswith("sp:"):
            sym = parts[2]
            if sym in selection.selected_pairs: selection.selected_pairs.remove(sym)
            else: selection.selected_pairs.add(sym)
            await safe_edit(context.bot, chat_id, query.message.message_id, selection_text(selection), reply_markup=selection_keyboard(selection))
            return
        if data.startswith("spall:"):
            selection.selected_pairs = set(selection.available_pairs)
            await safe_edit(context.bot, chat_id, query.message.message_id, selection_text(selection), reply_markup=selection_keyboard(selection))
            return
        if data.startswith("spclear:"):
            selection.selected_pairs.clear()
            await safe_edit(context.bot, chat_id, query.message.message_id, selection_text(selection), reply_markup=selection_keyboard(selection))
            return
        if data.startswith("spcancel:"):
            state.PAIR_SELECTIONS.pop(sel_key, None)
            await safe_edit(context.bot, chat_id, query.message.message_id, "❌ *SELECTION CANCELLED*\nNo scan was started.")
            return
        if data.startswith("spok:"):
            if not selection.selected_pairs:
                await safe_send(context.bot, chat_id, "⚠️ Please select at least one asset.")
                return
            requested = [pair for pair in selection.available_pairs if pair in selection.selected_pairs and pair in cfg.ALL_PAIRS]
            scan_state = await begin_scan(scan_type="subset")
            if scan_state is None:
                await safe_send(context.bot, chat_id, "⚠️ A scan is already in progress.")
                return
            state.PAIR_SELECTIONS.pop(sel_key, None)
            await safe_edit(context.bot, chat_id, query.message.message_id,
                            f"🔍 *STARTING SUBSET SCAN*\n📡 Selected: {len(requested)} assets",
                            reply_markup=cancel_keyboard(scan_state.scan_id))
            await execute_subset_scan(context, chat_id, requested, query.message, scan_state)
            return
    if data.startswith("cancel:"):
        scan_id = data.split(":", 1)[1]
        active = state.ACTIVE_SCAN
        if active is None or active.scan_id != scan_id:
            await safe_edit(context.bot, query.message.chat_id, query.message.message_id, "ℹ️ This scan is no longer active.")
            return
        cancel_scan(active)
        await safe_edit(context.bot, query.message.chat_id, query.message.message_id,
                        "🛑 *SCAN CANCELLED*\nThe current asset is finishing in the background.")
        return
    if data.startswith("scan:"):
        sym = data.split(":", 1)[1]
        if sym not in cfg.ALL_PAIRS: return
        scan_state = await begin_scan("single", sym)
        if scan_state is None:
            await safe_send(context.bot, query.message.chat_id, "⚠️ Another scan is already running.")
            return
        chat_id = query.message.chat_id
        try:
            await safe_edit(context.bot, chat_id, query.message.message_id, f"🔍 Scanning {sym}...", reply_markup=cancel_keyboard(scan_state.scan_id))
            try: result = await _run_scan(sym)
            except Exception as exc:
                await safe_send(context.bot, chat_id, f"❌ {sym} ERROR: {exc}")
                return
            if scan_state.cancel_event.is_set():
                await safe_send(context.bot, chat_id, f"🛑 {sym} scan cancelled.")
                return
            signals = result.signals or []
            unique_sigs, current_keys = [], set()
            for sig in signals:
                key = signal_key(sig, sym)
                if key in state.ACTIVE_SIGNAL_KEYS or key in current_keys: continue
                current_keys.add(key); unique_sigs.append(sig)
            commit_single_scan(unique_sigs, current_keys)
            state.LAST_SCAN_TIME = format_time()
            state.LAST_SCAN_SUMMARY = f"Scanned {sym}. Found {len(signals)} setup(s); {len(unique_sigs)} new."
            for sig in unique_sigs: await safe_send(context.bot, chat_id, sig.format_telegram())
            if not signals: await safe_send(context.bot, chat_id, f"🔍 {sym}: no setups found.")
            await safe_send(context.bot, chat_id, f"✅ Scan complete for {sym}.\nNew setups: {len(unique_sigs)}")
        finally:
            finish_scan(scan_state)
        await safe_edit(context.bot, chat_id, query.message.message_id, f"✅ {sym} scan finished.")