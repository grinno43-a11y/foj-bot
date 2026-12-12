from __future__ import annotations

import html
import uuid
from enum import Enum
from typing import Optional

import strategy.config as cfg
from data.setup_store import SetupStore
from utils.time import format_display_time

STATE_HEADERS = {
    "NEW_OB": "🟠 NEW H4 ORDER BLOCK", "OB_MITIGATED": "🟡 H4 ORDER BLOCK MITIGATED",
    "H1_PULLBACK": "🔵 H1 PULLBACK IDENTIFIED", "H1_SWEEP": "🔵 H1 LIQUIDITY SWEEP",
    "M15_CISD": "🟣 M15 CISD CONFIRMED", "ENTRY_READY": "🟣 ENTRY SETUP READY",
    "ENTRY_TRIGGERED": "🟢 ENTRY TRIGGERED", "TARGET_50_PERCENT": "🎯 50% TARGET PROGRESS",
    "TARGET_HIT": "🏁 TAKE PROFIT HIT", "STOP_LOSS_HIT": "🔴 STOP LOSS HIT",
    "INVALIDATED": "⚪ SETUP INVALIDATED",
}


def _price(value):
    try:
        return f"{float(value):.5f}"
    except (TypeError, ValueError):
        return None


def display_zone_for(store, chat_id) -> str:
    """Per-chat display zone (ADR-046) with the server default as fallback.

    The getattr guard keeps minimal store doubles working: a store without
    display_timezone() simply uses cfg.ALERT_DISPLAY_TZ.
    """
    getter = getattr(store, "display_timezone", None)
    zone = None
    if callable(getter):
        try:
            zone = getter(int(chat_id))
        except Exception:
            zone = None
    return str(zone or getattr(cfg, "ALERT_DISPLAY_TZ", "Africa/Lagos") or "Africa/Lagos")


def _fmt_event_time(value, zone: str | None = None) -> Optional[str]:
    """Format a UTC candle time for display in the recipient's time zone."""
    if not value:
        return None
    try:
        import pandas as pd
        ts = pd.Timestamp(value)
        ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
        zone = str(zone or getattr(cfg, "ALERT_DISPLAY_TZ", "UTC") or "UTC")
        try:
            local = ts.tz_convert(zone)
            label = local.strftime("%Z") or zone
        except Exception:
            local, label = ts, "UTC"
        return f"{local.strftime('%Y-%m-%d %H:%M')} {label}"
    except Exception:
        return None


def _fmt_age(minutes) -> Optional[str]:
    try:
        m = int(float(minutes))
    except (TypeError, ValueError):
        return None
    if m < 1:
        return None
    days, rem = divmod(m, 1440)
    hours, mins = divmod(rem, 60)
    parts = ([f"{days}d"] if days else []) + ([f"{hours}h"] if hours else []) + ([f"{mins}m"] if mins and not days else [])
    return " ".join(parts) or None


def render_notification(setup: dict, state: str, extra: Optional[str] = None,
                        *, zone: str | None = None) -> str:
    """Consistent Telegram HTML notification; dynamic values are escaped.

    ``zone`` is the recipient chat's display timezone (ADR-046); None falls
    back to cfg.ALERT_DISPLAY_TZ. Bodies are rendered at enqueue time, once
    per recipient, so queued rows keep the zone they were created with.
    """
    state = str(getattr(state, "value", state)).upper()
    zone = str(zone or getattr(cfg, "ALERT_DISPLAY_TZ", "Africa/Lagos") or "Africa/Lagos")
    raw_direction = setup.get("direction", "")
    raw_direction = getattr(raw_direction, "value", raw_direction)
    direction = "BUY" if str(raw_direction).upper() == "BULLISH" else "SELL"
    symbol = html.escape(str(setup.get("symbol", "UNKNOWN")))
    lines = [f"<b>{STATE_HEADERS.get(state, html.escape(state))}</b>", "━━━━━━━━━━━━━━━━━━━━",
             f"<b>{symbol} | {direction}</b>",
             f"POI: <code>{html.escape(str(setup.get('poi_type') or 'H4 ORDER BLOCK'))}</code>"]
    if setup.get("ob_low") is not None and setup.get("ob_high") is not None:
        lines.append(f"Zone: <code>{_price(setup['ob_low'])} – {_price(setup['ob_high'])}</code>")
    if setup.get("ob_time"):
        lines.append(f"OB candle: <code>{html.escape(format_display_time(setup['ob_time'], zone=zone))}</code>")
    when = _fmt_event_time(setup.get("event_time"), zone=zone)
    if when and setup.get("event_label"):
        tf = f" ({html.escape(str(setup['event_tf']))})" if setup.get("event_tf") else ""
        lines.append(f"{html.escape(str(setup['event_label']))}: <code>{html.escape(when)}</code>{tf}")
    if setup.get("sweep_level") is not None:
        lines.append(f"Sweep level: <code>{_price(setup['sweep_level'])}</code>")
    for key, label in (("entry_price", "Entry"), ("sl_price", "Stop Loss"), ("tp_price", "Take Profit"), ("halfway_price", "Halfway")):
        value = _price(setup.get(key))
        if value is not None and (key != "halfway_price" or state == "TARGET_50_PERCENT"):
            lines.append(f"{label}: <code>{value}</code>")
    if setup.get("rr") is not None:
        try: lines.append(f"Risk/Reward: <code>1:{float(setup['rr']):.2f}</code>")
        except (TypeError, ValueError): pass
    if state in {"M15_CISD", "ENTRY_READY", "ENTRY_TRIGGERED",
                 "TARGET_50_PERCENT", "TARGET_HIT", "STOP_LOSS_HIT"} and setup.get("signal_score") is not None:
        try:
            score_percent = float(setup.get("signal_score")) / max(float(cfg.SIGNAL_SCORE_MAX), 1.0) * 100.0
            lines.append(
                f"Signal quality: <code>{score_percent:.0f}/100 · {html.escape(str(setup.get('market_regime') or 'UNKNOWN'))}</code>"
            )
        except Exception:
            pass
    if state in {"M15_CISD", "ENTRY_READY", "ENTRY_TRIGGERED",
                 "TARGET_50_PERCENT", "TARGET_HIT", "STOP_LOSS_HIT"} and setup.get("news_risk"):
        lines.append(f"News risk: <code>{html.escape(str(setup['news_risk']))}</code>")
    if state in {"M15_CISD", "ENTRY_READY", "ENTRY_TRIGGERED",
                 "TARGET_50_PERCENT", "TARGET_HIT", "STOP_LOSS_HIT"} and setup.get("news_context"):
        lines.append(f"News context: <i>{html.escape(str(setup['news_context']))}</i>")
    lines.extend(["━━━━━━━━━━━━━━━━━━━━", f"Stage: <code>{html.escape(state)}</code>",
                  f"Signal ID: <code>{html.escape(str(setup.get('setup_id', 'N/A')))}</code>",
                  f"Notification ID: <code>{html.escape(str(setup.get('notification_id') or setup.get('setup_id', 'N/A')))}</code>"])
    if state == "INVALIDATED":
        reason = str(setup.get("exit_reason") or "")
        if reason == "MISSED_TARGET":
            lines.append("<i>MISSED TARGET BEFORE ENTRY — no position was opened.</i>")
        elif reason == "INVALIDATED_BEFORE_FILL":
            lines.append("<i>Invalidated before entry — no position was opened.</i>")
        else:
            lines.append("<i>Setup invalidated. This is not automatically a trade loss.</i>")
    elif state == "STOP_LOSS_HIT":
        lines.append("<i>Entry was triggered and the stop level was reached.</i>")
    late = _fmt_age(setup.get("late_minutes"))
    if late:
        lines.append(f"<i>⏳ Catch-up alert: this happened about {late} ago.</i>")
    if extra:
        lines.extend(["", html.escape(str(extra))])
    return "\n".join(lines)


class DeliveryResult(str, Enum):
    SENT = "sent"
    RETRY = "retry"
    PERMANENT_FAILURE = "permanent_failure"
    UNKNOWN = "unknown"


async def _deliver(bot, chat_id: int, body: str) -> tuple[DeliveryResult, str, Optional[int]]:
    # Lazy import keeps the store/render layer testable without Telegram installed.
    try:
        from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut, TelegramError
        permanent_errors = (Forbidden, BadRequest)
        retry_errors = (RetryAfter, TimedOut, NetworkError, TelegramError)
    except ImportError:  # offline unit tests can use a minimal fake bot
        permanent_errors = ()
        retry_errors = ()
    try:
        await bot.send_message(chat_id=chat_id, text=body, parse_mode="HTML", disable_web_page_preview=True)
        return DeliveryResult.SENT, "", None
    except permanent_errors as exc:
        detail = str(exc)[:400]
        # Old queued rows may contain plain text or unescaped angle brackets.
        # Try one plain-text fallback only for parse/entity failures.
        lowered = detail.lower()
        if any(token in lowered for token in ("parse entities", "can't parse", "unsupported start tag", "unexpected end tag")):
            try:
                import re
                plain = re.sub(r"<[^>]*>", "", body)
                await bot.send_message(chat_id=chat_id, text=plain, disable_web_page_preview=True)
                return DeliveryResult.SENT, "HTML fallback sent", None
            except Exception as fallback_exc:
                return DeliveryResult.PERMANENT_FAILURE, str(fallback_exc)[:400], None
        return DeliveryResult.PERMANENT_FAILURE, detail or "permanent Telegram error", None
    except retry_errors as exc:
        retry_after = getattr(exc, "retry_after", None)
        try: retry_after = max(1, int(retry_after)) if retry_after is not None else None
        except (TypeError, ValueError): retry_after = None
        return DeliveryResult.RETRY, str(exc)[:400] or type(exc).__name__, retry_after
    except Exception as exc:
        return DeliveryResult.UNKNOWN, f"{type(exc).__name__}: {exc}"[:400], None


async def drain_outbox(store: SetupStore, bot, *, limit: int = 20) -> int:
    """Deliver due outbox rows independently per recipient with bounded backoff."""
    sent = 0
    from bot.lifecycle import alert_chat_ids
    allowed = set(alert_chat_ids(store))
    subscribers = {
        int(row["chat_id"]): int(row["user_id"])
        for row in store.alert_subscribers(enabled_only=False)
    }
    operator_chat = str(getattr(cfg, "ALERT_CHAT_ID", "") or "").strip()
    try:
        operator_chat_id = int(operator_chat) if operator_chat else None
    except ValueError:
        operator_chat_id = None
    from bot.preferences_cmd import category_for_event
    # Each drain invocation has a unique lease owner. Rows are claimed atomically
    # so overlapping workers cannot both begin delivery of the same notification.
    worker_id = uuid.uuid4().hex
    claimed_rows = store.claim_pending_notifications(worker_id, limit=limit)
    for row in claimed_rows:
        chat_id = int(row["chat_id"])
        if chat_id not in allowed:
            store.mark_cancelled(
                row["id"], "recipient subscription inactive or unsubscribed", owner=worker_id
            )
            continue
        # Explicit operator broadcast destinations retain existing behaviour.
        if chat_id != operator_chat_id:
            user_id = subscribers.get(chat_id)
            category = category_for_event(row["event_type"])
            if user_id is not None and category is not None:
                if not store.notification_category_enabled(user_id, category):
                    store.mark_cancelled(
                        row["id"], "notification category disabled by user", owner=worker_id
                    )
                    continue
        store.mark_attempt(row["id"], owner=worker_id)
        result, detail, retry_after = await _deliver(bot, int(row["chat_id"]), row["body"])
        if result == DeliveryResult.SENT:
            store.mark_sent(row["id"], owner=worker_id); sent += 1
        elif result == DeliveryResult.PERMANENT_FAILURE:
            store.mark_failed(row["id"], detail or "permanent Telegram delivery error",
                              retryable=False, owner=worker_id)
        else:
            store.mark_failed(row["id"], detail or f"Telegram delivery {result.value}",
                              retryable=True, delay_seconds=retry_after, owner=worker_id)
    return sent


async def send_admin_alert(store: SetupStore, bot, fault_type: str, message: str,
                           *, cooldown_seconds: int = 1800) -> bool:
    """Send a deduplicated HTML alert to configured administrators."""
    from datetime import datetime, timezone
    admins = tuple(getattr(cfg, "TELEGRAM_ADMIN_IDS", ()) or ())
    if not admins or bot is None:
        return False
    key = "health:alert:" + "".join(
        ch.lower() if ch.isalnum() else "_" for ch in str(fault_type)
    )[:80]
    now = datetime.now(timezone.utc)
    previous = store.get_meta(key)
    if previous:
        try:
            old = datetime.fromisoformat(previous)
            if old.tzinfo is None:
                old = old.replace(tzinfo=timezone.utc)
            if (now - old).total_seconds() < max(1, int(cooldown_seconds)):
                return False
        except (TypeError, ValueError):
            pass
    body = (
        "<b>FOJ SYSTEM ALERT</b>\n"
        f"<b>Fault:</b> {html.escape(str(fault_type))}\n"
        f"<b>Details:</b> {html.escape(str(message)[:1500])}\n"
        f"<b>Time:</b> {html.escape(format_display_time(now))}"
    )
    sent = False
    for admin_id in admins:
        try:
            await bot.send_message(chat_id=int(admin_id), text=body, parse_mode="HTML",
                                   disable_web_page_preview=True)
            sent = True
        except Exception as exc:
            logger = __import__("logging").getLogger(__name__)
            logger.warning("Admin alert delivery failed: %s: %s", type(exc).__name__, exc)
    if sent:
        store.set_meta(key, now.isoformat(timespec="seconds"))
    return sent