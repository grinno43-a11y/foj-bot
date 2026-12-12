"""Read-only Telegram commands for fundamental and performance intelligence."""
from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from bot.lifecycle import get_store
from bot.services.access_control import subscriber_required
import strategy.config as cfg
from utils.time import format_display_time


def _safe(value) -> str:
    return html.escape(str(value if value is not None else "—"))


@subscriber_required
async def briefing_cmd(update, context) -> None:
    store = get_store()
    if store is None:
        await update.effective_message.reply_text("⚠️ Persistent data storage is unavailable.")
        return
    from data.economic_calendar import calendar_sync_status
    sync = calendar_sync_status(store)
    synced = sync.get("last_sync")
    if not sync["available"]:
        reason = {
            "calendar_not_synced": "Economic calendar is not synced.",
            "calendar_stale": "Economic calendar data is stale.",
            "invalid_sync_timestamp": "Economic calendar sync timestamp is invalid.",
            "sync_timestamp_in_future": "Economic calendar sync timestamp is invalid (future-dated).",
        }.get(sync["reason"], "Economic calendar is unavailable.")
        await update.effective_message.reply_text(
            "<b>FOJ FUNDAMENTAL BRIEFING</b>\n"
            f"{_safe(reason)} No conclusion about upcoming news can be made.",
            parse_mode="HTML",
        )
        return
    now = datetime.now(timezone.utc)
    events = store.economic_events(
        start=now.isoformat(timespec="seconds"),
        end=(now + timedelta(hours=24)).isoformat(timespec="seconds"),
        limit=40,
    )
    lines = [
        "<b>◈ FOJ TERMINAL  /  NEWS INTELLIGENCE</b>",
        "<b>FUNDAMENTAL BRIEFING · NEXT 24 HOURS</b>",
        f"<i>Calendar last synced: {_safe(format_display_time(synced))}</i>",
    ]
    if not events:
        lines.append("No events are recorded in the next 24 hours in the synced feed.")
    for event in events:
        lines.append(
            f"\n<b>{_safe(event['currency'])} · {_safe(event['impact'])}</b> "
            f"{_safe(event['title'])}\n"
            f"{_safe(format_display_time(event['event_time']))} · "
            f"Forecast: {_safe(event.get('forecast'))} · Previous: {_safe(event.get('previous'))}"
        )
    lines.append("\n<i>Economic events are context, not directional trade signals.</i>")
    await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")


@subscriber_required
async def report_cmd(update, context) -> None:
    store = get_store()
    if store is None:
        await update.effective_message.reply_text("⚠️ Persistent analytics are unavailable.")
        return
    stats = store.performance_stats()
    sessions = store.analytics_by_session()
    regimes = store.analytics_by_regime()
    lines = [
        "<b>◈ FOJ TERMINAL  /  PERFORMANCE REPORT</b>",
        "<b>ALL-TIME STRATEGY PERFORMANCE</b>",
        "<i>All-time recorded lifecycle data; not broker-executed P&amp;L.</i>",
        f"Setups: {stats['total_setups']} · Triggered: {stats['triggered']}",
        f"Wins/Losses: {stats['wins']}/{stats['losses']} · Win rate: {stats['win_rate']:.1f}%",
        f"Net R: {stats['net_r']:+.2f}R · Fill rate: {stats['fill_rate']:.1f}%",
        f"Average R:R: 1:{stats['average_rr_triggered']:.2f}",
    ]
    # Expanded fields are optional for compatibility with older store adapters.
    if "expectancy_r" in stats:
        lines.append(f"Expectancy: {stats['expectancy_r']:+.2f}R/resolved")
    if "profit_factor" in stats:
        factor = stats["profit_factor"]
        factor_label = "undefined (no losses)" if factor is None else f"{factor:.2f}"
        lines.append(f"Profit factor: {factor_label}")
    if "max_drawdown_r" in stats or "max_win_streak" in stats or "max_loss_streak" in stats:
        drawdown = stats.get("max_drawdown_r", 0.0)
        win_streak = stats.get("max_win_streak", 0)
        loss_streak = stats.get("max_loss_streak", 0)
        lines.append(f"Max drawdown: {drawdown:.2f}R · Win/loss streak: {win_streak}/{loss_streak}")
    if sessions:
        lines.extend(["", "<b>Sessions (UTC)</b>"])
        lines.extend(f"• {_safe(r['session'])}: {r['setups']} setups, W/L {r['wins']}/{r['losses']}" for r in sessions)
    if regimes:
        lines.extend(["", "<b>Market regimes</b>"])
        lines.extend(f"• {_safe(r['regime'])}: {r['setups']} setups, W/L {r['wins']}/{r['losses']}" for r in regimes)
    score_method = getattr(store, "analytics_by_score", None)
    score_rows = score_method() if callable(score_method) else []
    if score_rows:
        lines.extend(["", "<b>Signal score bands</b>"])
        lines.extend(
            f"• {_safe(r['score_band'])}: {r['setups']} setups, W/L {r['wins']}/{r['losses']}, "
            f"{r['expectancy_r']:+.2f}R expectancy" for r in score_rows
        )
    await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")


@subscriber_required
async def calendar_cmd(update, context) -> None:
    """Show upcoming calendar events, optionally filtered by impact and/or currency.

    Examples: /calendar, /calendar high, /calendar USD,
    /calendar USD high, /calendar high USD.
    """
    store = get_store()
    if store is None:
        await update.effective_message.reply_text("⚠️ Persistent data storage is unavailable.")
        return

    valid_impacts = {"HIGH", "MEDIUM", "LOW"}
    valid_currencies = {
        "USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "CNY",
        "CNH", "HKD", "SGD", "SEK", "NOK", "MXN", "ZAR", "TRY", "PLN",
        "HUF", "CZK", "RON", "ILS", "INR", "KRW", "BRL", "RUB",
    }
    impact = None
    currency = None
    invalid = []
    for raw_arg in (getattr(context, "args", None) or []):
        arg = str(raw_arg).strip().upper()
        if not arg:
            continue
        if arg in valid_impacts:
            if impact is not None:
                invalid.append(raw_arg)
            else:
                impact = arg
        elif arg in valid_currencies:
            if currency is not None:
                invalid.append(raw_arg)
            else:
                currency = arg
        else:
            invalid.append(raw_arg)

    if invalid:
        await update.effective_message.reply_text(
            "Unrecognised or repeated filter: " + ", ".join(_safe(x) for x in invalid) +
            "\nUse: /calendar [high|medium|low] [currency]\n"
            "Examples: /calendar high, /calendar USD, /calendar USD high.",
            parse_mode="HTML",
        )
        return

    from data.economic_calendar import calendar_sync_status
    sync = calendar_sync_status(store)
    synced = sync.get("last_sync")
    if not sync.get("available"):
        reason = {
            "calendar_not_synced": "Economic calendar is not synced.",
            "calendar_stale": "Economic calendar data is stale.",
            "invalid_sync_timestamp": "Economic calendar sync timestamp is invalid.",
            "sync_timestamp_in_future": "Economic calendar sync timestamp is invalid (future-dated).",
        }.get(sync.get("reason"), "Economic calendar is unavailable.")
        await update.effective_message.reply_text(
            f"<b>FOJ ECONOMIC CALENDAR</b>\n{_safe(reason)}",
            parse_mode="HTML",
        )
        return

    now = datetime.now(timezone.utc)
    events = store.economic_events(
        start=now.isoformat(timespec="seconds"),
        end=(now + timedelta(days=7)).isoformat(timespec="seconds"),
        limit=200,
    )
    if impact:
        events = [e for e in events if str(e.get("impact") or "").strip().upper() == impact]
    if currency:
        events = [e for e in events if str(e.get("currency") or "").strip().upper() == currency]

    def event_sort_key(event):
        value = event.get("event_time")
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except (TypeError, ValueError):
            return datetime.max.replace(tzinfo=timezone.utc)

    events.sort(key=event_sort_key)
    filters = []
    if impact:
        filters.append(impact)
    if currency:
        filters.append(currency)
    filter_label = " · ".join(filters) if filters else "ALL CURRENCIES / ALL IMPACTS"
    lines = [
        "<b>◈ FOJ TERMINAL  /  ECONOMIC CALENDAR</b>",
        f"<b>NEXT 7 DAYS · {_safe(filter_label)}</b>",
        f"<i>Last synced: {_safe(format_display_time(synced))} · Times in WAT</i>",
    ]
    if not events:
        lines.append("No upcoming events match those filters.")
    else:
        for event in events[:45]:
            lines.append(
                f"\n<b>{_safe(event.get('currency'))} · {_safe(event.get('impact'))}</b> "
                f"{_safe(event.get('title'))}\n"
                f"{_safe(format_display_time(event.get('event_time')))} · "
                f"Forecast: {_safe(event.get('forecast'))} · Previous: {_safe(event.get('previous'))}"
            )
        if len(events) > 45:
            lines.append(f"\nShowing the first 45 of {len(events)} matching events.")
    lines.append("\n<i>Calendar events are context, not directional trade signals. Alerts remain alert-only.</i>")
    await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")
