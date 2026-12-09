"""Read-only commands for persisted setup, event and notification history."""
from __future__ import annotations

import html
from telegram import Update
from telegram.ext import ContextTypes

from bot.lifecycle import get_store
from bot.services.access_control import subscriber_required
from strategy.setup_identity import TERMINAL_STATES


_STATE_LABELS = {
    "NEW_OB": ("🟠", "H4 ORDER BLOCK DETECTED"),
    "OB_MITIGATED": ("🟡", "ORDER BLOCK MITIGATED"),
    "H1_SWEEP": ("🔵", "H1 LIQUIDITY SWEEP CONFIRMED"),
    "M15_CISD": ("🟣", "M15 CISD CONFIRMED"),
    "ENTRY_READY": ("🟢", "TRADE PLAN READY"),
    "ENTRY_TRIGGERED": ("🚀", "ENTRY TRIGGERED"),
    "TARGET_50_PERCENT": ("🎯", "50% TARGET REACHED"),
    "TARGET_HIT": ("🏁", "TAKE PROFIT HIT"),
    "STOP_LOSS_HIT": ("🛑", "STOP LOSS HIT"),
    "INVALIDATED": ("⚪", "SETUP INVALIDATED"),
}


def _safe(value, fallback="—"):
    if value is None or value == "":
        return fallback
    return html.escape(str(value))


def _time(value):
    """Display stored ISO timestamps without pretending to know local timezone."""
    if not value:
        return "—"
    return html.escape(str(value).replace("T", " ").replace("+00:00", " UTC").replace("Z", " UTC"))


def _price(value):
    if value is None or value == "":
        return None
    try:
        number = float(value)
        if not (number == number and abs(number) != float("inf")):
            return None
        return f"{number:.5f}"
    except (TypeError, ValueError, OverflowError):
        return None


def _setup_card(row):
    state = str(row.get("state") or "UNKNOWN").upper()
    icon, label = _STATE_LABELS.get(state, ("📌", state.replace("_", " ")))
    direction = str(row.get("direction") or "UNKNOWN").upper()
    tracking_active = bool(row.get("is_active")) and state not in TERMINAL_STATES
    tracking = "🟢 ACTIVE" if tracking_active else "⚪ INACTIVE"
    next_stage = {
        "NEW_OB": "H1 liquidity sweep confirmation",
        "OB_MITIGATED": "H1 liquidity sweep confirmation",
        "H1_SWEEP": "M15 CISD confirmation",
        "M15_CISD": "M15 entry + H4 target validation",
        "ENTRY_READY": "Entry trigger monitoring",
        "ENTRY_TRIGGERED": "Target / stop outcome monitoring",
        "TARGET_50_PERCENT": "Final target / stop outcome",
    }.get(state, "No further stage — setup is closed" if state in TERMINAL_STATES else "Review required")

    low, high = _price(row.get("ob_low")), _price(row.get("ob_high"))
    zone = f"{low or '—'} – {high or '—'}"
    entry, sl, tp = (_price(row.get("entry_price")), _price(row.get("sl_price")),
                     _price(row.get("tp_price")))
    rr = row.get("rr")
    if entry and sl and tp:
        plan = ("<b>TRADE PLAN</b>\n"
                f"Entry  <code>{entry}</code>\n"
                f"Stop   <code>{sl}</code>\n"
                f"Target <code>{tp}</code>")
        try:
            plan += f"\nR:R    <b>1:{float(rr):.2f}</b>" if rr is not None else ""
        except (TypeError, ValueError):
            pass
    elif state in {"NEW_OB", "OB_MITIGATED", "H1_SWEEP", "M15_CISD"}:
        plan = ("<b>TRADE PLAN</b>\n"
                "Entry / SL / TP: <i>Pending confirmation</i>\n"
                "<i>Levels are calculated only after the strategy validates the entry and target.</i>")
    elif state == "INVALIDATED" and not any((entry, sl, tp)):
        plan = ("<b>TRADE PLAN</b>\n"
                "<i>No trade plan generated — setup was invalidated before a complete entry and target were validated.</i>")
    else:
        plan = ("<b>TRADE PLAN</b>\n"
                f"Entry <code>{entry or 'Not recorded'}</code> · "
                f"SL <code>{sl or 'Not recorded'}</code> · TP <code>{tp or 'Not recorded'}</code>\n"
                "<i>Stored trade-level data is incomplete; no levels have been invented.</i>")

    return (
        f"{icon} <b>{_safe(row.get('symbol'))} · {_safe(direction)}</b>\n"
        f"<b>{_safe(label)}</b>\n"
        f"State: {html.escape(state)} · Tracking: {'active' if tracking_active else 'inactive'} ({tracking})\n"
        f"Next stage: <i>{html.escape(next_stage)}</i>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>ORDER BLOCK ZONE</b>\n<code>{zone}</code>\n"
        f"{plan}\n"
        f"<b>TIMELINE</b>\n"
        f"OB candle: <code>{_time(row.get('ob_time'))}</code>\n"
        f"OB confirmed: <code>{_time(row.get('ob_confirmation_time'))}</code>\n"
        f"Recorded in FOJ: <code>{_time(row.get('first_seen'))}</code>\n"
        f"Last refreshed: <code>{_time(row.get('updated_at'))}</code>\n"
        f"ID: <code>{_safe(row.get('setup_id'))}</code>"
    )


@subscriber_required
async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store()
    if store is None:
        await update.effective_message.reply_text("⚠️ Persistent setup storage is unavailable.")
        return

    args = context.args or []
    symbol = args[0].strip().upper() if args else None
    rows = store.recent_setups(symbol=symbol, limit=15)
    title = f"FOJ SETUP ARCHIVE{(' · ' + html.escape(symbol)) if symbol else ''}"
    if not rows:
        await update.effective_message.reply_text(
            f"<b>📚 {title}</b>\nNo persisted setup records matched.", parse_mode="HTML")
        return

    header = (
        f"<b>◈ FOJ TERMINAL  /  SETUP ARCHIVE</b>\n"
        f"<b>{title}</b>  ·  {len(rows)} records\n"
        "<i>Persisted lifecycle records — not candle replay or broker execution.</i>"
    )
    # Keep each Telegram message comfortably below the 4096-character limit.
    cards = [_setup_card(row) for row in rows]
    batch = [header]
    size = len(header)
    for card in cards:
        if batch and size + len(card) + 2 > 3400:
            await update.effective_message.reply_text("\n\n".join(batch), parse_mode="HTML")
            batch, size = [], 0
        batch.append(card)
        size += len(card) + 2
    if batch:
        await update.effective_message.reply_text("\n\n".join(batch), parse_mode="HTML")


@subscriber_required
async def notifications_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    store = get_store()
    if store is None:
        await update.effective_message.reply_text("⚠️ Notification storage is unavailable.")
        return
    rows = store.notification_history(update.effective_chat.id, limit=20)
    if not rows:
        await update.effective_message.reply_text("No notification delivery records are stored for this chat.")
        return
    lines = ["<b>◈ FOJ TERMINAL  /  NOTIFICATION LOG</b>",
             "<b>YOUR NOTIFICATION HISTORY</b>",
             "<i>Actual queued/delivery records, not reconstructed messages.</i>"]
    for row in rows:
        lines.append(
            f"\n<b>{_safe(row.get('event_type'))}</b> · {_safe(row.get('status'))}"
            f"\nEvent: {_time(row.get('event_time'))}"
            f"\nAttempts: {_safe(row.get('attempts'), '0')} · ID: {_safe(row.get('id'))}"
        )
        if row.get("last_error"):
            lines.append(f"Last error: {_safe(str(row['last_error'])[:180])}")
    await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")


@subscriber_required
async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Existing analytics report retained; layout labels are kept concise and branded.
    store = get_store()
    if store is None:
        await update.effective_message.reply_text("⚠️ Persistent setup storage is unavailable.")
        return
    args = context.args or []
    symbol = args[0].strip().upper() if args else None
    summary = store.analytics_summary() if not symbol else None
    performance = store.performance_stats(symbol)
    funnel = store.stage_funnel(symbol)
    rows = store.symbol_performance()
    if symbol:
        rows = [row for row in rows if row["symbol"] == symbol]

    lines = [
        f"<b>◈ FOJ TERMINAL  /  PERFORMANCE{(' · ' + html.escape(symbol)) if symbol else ''}</b>",
        "<b>FOJ PERFORMANCE ANALYTICS</b>",
        "<i>SQLite chart-touch lifecycle metrics, not broker-executed P&amp;L.</i>",
        f"\n<b>OVERVIEW</b>",
        f"Setups: <b>{performance['total_setups']}</b> · Active/open: <b>{performance['active_open']}</b>",
        f"Triggered: <b>{performance['triggered']}</b> · CISD: <b>{performance['total_cisd']}</b>",
        f"Wins: <b>{performance['wins']}</b> · Losses: <b>{performance['losses']}</b>",
        f"Invalidated: <b>{performance['invalidated']}</b> · Win rate: <b>{performance['win_rate']:.1f}%</b>",
        f"Net R: <b>{performance['net_r']:+.2f}R</b> · Fill rate: <b>{performance['fill_rate']:.1f}%</b>",
        f"Average R:R: <b>1:{performance['average_rr_triggered']:.2f}</b>",
    ]
    if "missed_target" in performance or "invalidated_before_fill" in performance:
        lines.append(f"Missed target: {performance.get('missed_target', 0)} · Invalidated before fill: {performance.get('invalidated_before_fill', 0)}")
    if "expectancy_r" in performance:
        lines.append(f"Expectancy: <b>{performance['expectancy_r']:+.2f}R</b>/resolved")
    if "profit_factor" in performance:
        factor = performance["profit_factor"]
        lines.append(f"Profit factor <b>{'undefined (no losses)' if factor is None else f'{factor:.2f}'}</b>")
    if "average_win_r" in performance or "average_loss_r" in performance:
        lines.append(f"Average win/loss: <b>+{performance.get('average_win_r', 0.0):.2f}R / -{performance.get('average_loss_r', 0.0):.2f}R</b>")
    if "max_drawdown_r" in performance:
        lines.append(f"Max drawdown: <b>{performance['max_drawdown_r']:.2f}R</b>")
    if "max_win_streak" in performance or "max_loss_streak" in performance:
        lines.append(f"Max win/loss streak: <b>{performance.get('max_win_streak', 0)}/{performance.get('max_loss_streak', 0)}</b>")
    lines.extend([
        "\n<b>STAGE FUNNEL</b>",
        f"H4: NEW_OB {funnel['H4']['NEW_OB']} → OB_MITIGATED {funnel['H4']['OB_MITIGATED']}",
        f"H1: H1_SWEEP {funnel['H1']['H1_SWEEP']}",
        "M15 · " + " → ".join(f"{key} {value}" for key, value in funnel["M15"].items()),
    ])
    if rows:
        lines.append("\n<b>PAIR BREAKDOWN</b>")
        lines.extend(
            f"• <b>{_safe(row['symbol'])}</b> · {row['setups']} setups · "
            f"W/L {row['wins']}/{row['losses']} · {row['win_rate']:.1f}% · {row['net_r']:+.2f}R"
            for row in rows[:20]
        )
    sessions = store.analytics_by_session(symbol)
    if sessions:
        lines.append("\n<b>SESSIONS · UTC</b>")
        lines.extend(f"• {_safe(row['session'])}: {row['setups']} setups · W/L {row['wins']}/{row['losses']}" for row in sessions)
    regimes = store.analytics_by_regime(symbol)
    if regimes:
        lines.append("\n<b>MARKET REGIMES</b>")
        lines.extend(f"• {_safe(row['regime'])}: {row['setups']} setups · W/L {row['wins']}/{row['losses']}" for row in regimes)
    news_rows = store.analytics_by_news_risk(symbol)
    if news_rows:
        lines.append("\n<b>NEWS RISK</b>")
        lines.extend(f"• {_safe(row['risk'])}: {row['setups']} setups · W/L {row['wins']}/{row['losses']}" for row in news_rows)
    score_method = getattr(store, "analytics_by_score", None)
    score_rows = score_method(symbol) if callable(score_method) else []
    if score_rows:
        lines.append("\n<b>SIGNAL SCORE BANDS</b>")
        lines.extend(f"• {_safe(row['score_band'])}: {row['setups']} setups · W/L {row['wins']}/{row['losses']} · {row['expectancy_r']:+.2f}R" for row in score_rows)
    if summary is not None:
        lines.append(f"\nLifecycle events <b>{summary['total_events']}</b> · Outbox {_safe(summary['notifications_by_status'])}")
    await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")
