"""Read-only replay of lifecycle events already recorded for a setup."""

from __future__ import annotations

import html
import json

from bot.lifecycle import get_store
from bot.services.access_control import subscriber_required


def _safe(value, fallback="-"):
    if value is None or value == "":
        return fallback
    return html.escape(str(value))


def _payload_text(raw):
    if raw is None or raw == "":
        return ""

    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        rendered = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        rendered = str(raw)

    return html.escape(rendered)


@subscriber_required
async def replay_cmd(update, context):
    args = context.args or []

    if not args:
        await update.effective_message.reply_text(
            "Usage: <code>/replay setup_id</code>\n"
            "Get a setup ID from <code>/history</code>.",
            parse_mode="HTML",
        )
        return

    setup_id = str(args[0]).strip()

    if not setup_id:
        await update.effective_message.reply_text(
            "Please provide a setup ID from <code>/history</code>.",
            parse_mode="HTML",
        )
        return

    store = get_store()

    if store is None:
        await update.effective_message.reply_text(
            "Storage is unavailable."
        )
        return

    setup = store.get(setup_id)

    if setup is None:
        await update.effective_message.reply_text(
            "No recorded setup was found for that ID."
        )
        return

    events = store.replay_events(setup_id)

    # Sort defensively, even if the storage implementation
    # or a test double returns events out of order.
    events = sorted(
        events,
        key=lambda event: (
            str(event.get("event_time") or ""),
            str(event.get("id") or ""),
        ),
    )

    if not events:
        await update.effective_message.reply_text(
            "This setup exists, but it has no recorded lifecycle events yet."
        )
        return

    lines = [
        "<b>RECORDED LIFECYCLE REPLAY</b>",
        f"<b>{_safe(setup.get('symbol'))}</b> | {_safe(setup.get('direction'))}",
        f"Current stored state: <b>{_safe(setup.get('state'))}</b>",
        f"Setup ID: <code>{_safe(setup_id)}</code>",
        "",
        "<i>Chronological database events only; not candle-by-candle "
        "market replay or a backtest.</i>",
        "",
    ]

    for index, event in enumerate(events, start=1):
        lines.append(
            f"<b>{index}. {_safe(event.get('event_type'))}</b>"
        )
        lines.append(
            f"Time: {_safe(event.get('event_time'))}"
        )

        payload = _payload_text(event.get("payload"))

        if payload:
            lines.append(f"Data: <code>{payload}</code>")

        lines.append("")

    output = "\n".join(lines).strip()

    if len(output) > 3900:
        output = (
            output[:3820]
            + "\n\n<i>Replay truncated to fit Telegram's message limit.</i>"
        )

    await update.effective_message.reply_text(
        output,
        parse_mode="HTML",
    )