"""Read-only Telegram commands exposing deterministic FOJ intelligence."""
from __future__ import annotations

import html
import math

from bot.lifecycle import get_store
from bot.services.access_control import subscriber_required
import bot.state as state
import strategy.config as cfg


def _safe(value, fallback="—"):
    return html.escape(str(value if value not in (None, "") else fallback))


def _price(value):
    try:
        number = float(value)
        return f"{number:.5f}" if math.isfinite(number) else "—"
    except (TypeError, ValueError, OverflowError):
        return "—"


@subscriber_required
async def regime_cmd(update, context):
    args = context.args or []
    symbol = args[0].strip().upper() if args else (cfg.ALL_PAIRS[0] if cfg.ALL_PAIRS else "")
    if not symbol:
        await update.effective_message.reply_text("Your watchlist is empty. Add an asset before requesting regime analysis.")
        return
    if symbol not in cfg.ALL_PAIRS:
        await update.effective_message.reply_text(
            f"<b>{_safe(symbol)}</b> is not on the watchlist. Use <code>/addpair</code> first.",
            parse_mode="HTML")
        return
    try:
        import asyncio
        from data.market_data import get_candles
        from strategy.market_regime import classify_market_regime
        frame = await asyncio.to_thread(get_candles, symbol, "H4", 100)
        # MT5's final row may be forming; the classifier must only see closed bars.
        closed = frame.iloc[:-1].reset_index(drop=True) if frame is not None and len(frame) > 1 else frame.iloc[0:0]
        result = classify_market_regime(closed, getattr(cfg, "REGIME_LOOKBACK", 50))
        if result["regime"] == "UNKNOWN":
            reason = "Not enough valid closed H4 candles to classify the market."
        else:
            reason = "Calculated from closed H4 candles only; no forming candle or AI judgement used."
        text = (
            f"<b>◈ FOJ TERMINAL  /  MARKET REGIME</b>\n"
            f"<b>{_safe(symbol)} · H4</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            f"Regime: <b>{_safe(result['regime'])}</b>\n"
            f"Normalized slope: <code>{result['slope']:.6f}</code>\n"
            f"ATR ratio: <code>{result['atr_ratio']:.2f}</code>\n\n"
            f"<i>{_safe(reason)}</i>"
        )
        await update.effective_message.reply_text(text, parse_mode="HTML")
    except Exception as exc:
        await update.effective_message.reply_text(
            f"⚠️ Could not read live H4 data for <b>{_safe(symbol)}</b>: <code>{_safe(type(exc).__name__)}</code>\n"
            "Check MT5/bridge status and try again.", parse_mode="HTML")


@subscriber_required
async def quality_cmd(update, context):
    args = context.args or []
    symbol = args[0].strip().upper() if args else None
    signals = [s for s in list(state.ACTIVE_SIGNALS or [])
               if not symbol or str(getattr(s, "instrument", "")).upper() == symbol]
    if not signals:
        store = get_store()
        rows = store.recent_setups(symbol=symbol, limit=10) if store is not None else []
        scored = [row for row in rows if row.get("signal_score") is not None]
        if scored:
            lines = ["<b>◈ FOJ TERMINAL  /  SIGNAL QUALITY</b>",
                     "<i>Persisted setup scores; component ledger is not stored on these history rows.</i>"]
            for row in scored[:10]:
                try:
                    score = float(row["signal_score"])
                    grade = "A" if score >= 80 else "B" if score >= 65 else "C" if score >= 50 else "D"
                    lines.append(f"\n<b>{_safe(row.get('symbol'))} · {_safe(row.get('direction'))}</b> · {_safe(row.get('state'))}\nScore <b>{score:.0f}/85 · Grade {grade}</b> · Regime {_safe(row.get('market_regime'))} · News {_safe(row.get('news_risk'))}")
                except (TypeError, ValueError):
                    continue
            await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")
            return
        suffix = f" for {_safe(symbol)}" if symbol else ""
        await update.effective_message.reply_text(
            f"<b>◈ FOJ TERMINAL  /  SIGNAL QUALITY</b>\nNo current confirmed signal snapshots or persisted scores{suffix}.\n\n"
            "Quality scoring is calculated for complete signals after entry and target validation. "
            "Order-block candidates do not receive invented scores.", parse_mode="HTML")
        return

    from strategy.signal_scoring import score_signal
    lines = ["<b>◈ FOJ TERMINAL  /  SIGNAL QUALITY</b>",
             "<i>Deterministic setup-quality score; not probability of profit.</i>"]
    for sig in signals[:10]:
        ledger = score_signal(sig, {"regime": getattr(sig, "market_regime", "UNKNOWN")},
                              {"risk": getattr(sig, "news_risk", "UNAVAILABLE")})
        direction = getattr(getattr(sig, "direction", None), "value", getattr(sig, "direction", ""))
        lines.append(
            f"\n<b>{_safe(getattr(sig, 'instrument', ''))} · {_safe(direction)}</b>\n"
            f"Score <b>{ledger['score']:.0f}/{ledger['max_score']:.0f} · Grade {ledger['grade']}</b>\n"
            f"R:R <code>1:{float(getattr(sig, 'rr', 0.0)):.2f}</code> · "
            f"Regime <code>{_safe(ledger['regime'])}</code> · News <code>{_safe(ledger['news_risk'])}</code>\n"
            f"OB {ledger['components']['order_block']:.0f} · H1 sweep {ledger['components']['h1_sweep']:.0f} · "
            f"M15 CISD {ledger['components']['m15_cisd']:.0f} · Regime {ledger['components']['market_regime']:.0f} · "
            f"News {ledger['components']['news_context']:+.0f}"
        )
    await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")


@subscriber_required
async def verify_cmd(update, context):
    args = context.args or []
    if not args:
        await update.effective_message.reply_text(
            "Usage: <code>/verify EURUSD</code>\nShows the recorded evidence FOJ can use to verify claims about one symbol.",
            parse_mode="HTML")
        return
    symbol = args[0].strip().upper()
    store = get_store()
    try:
        from bot.ai.intelligence import build_signal_intelligence
        calendar = {"status": "unavailable", "reason": "Calendar status not checked."}
        if store is not None:
            try:
                from data.economic_calendar import calendar_sync_status
                sync = calendar_sync_status(store)
                calendar = {"status": "available" if sync.get("available") else "unavailable",
                            "last_sync": sync.get("last_sync"), "reason": sync.get("reason")}
            except Exception as exc:
                calendar = {"status": "query_error", "reason": type(exc).__name__}
        evidence = build_signal_intelligence(symbol, state.ACTIVE_SIGNALS, store, calendar)
        live = evidence.get("active_signal_snapshots", [])
        persisted = evidence.get("persisted_setup_records", [])
        lines = [
            "<b>◈ FOJ TERMINAL  /  EVIDENCE AUDIT</b>",
            f"<b>{_safe(symbol)}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"Scanner snapshots: <b>{len(live)}</b>",
            f"Persisted setup records: <b>{len(persisted)}</b>",
            f"Storage: <code>{_safe(evidence.get('storage_status'))}</code>",
            f"Calendar: <code>{_safe(calendar.get('status'))}</code>",
        ]
        for item in live[:5]:
            lines.append(
                f"\n<b>{_safe(item.get('direction'))} · {_safe(item.get('quality_grade'))}</b> "
                f"Score {_safe(item.get('quality_score'))}/{_safe(item.get('score_max'))}\n"
                f"Entry {_price(item.get('entry'))} · SL {_price(item.get('stop_loss'))} · TP {_price(item.get('take_profit'))} · "
                f"R:R {_safe(item.get('rr'))}"
            )
        from strategy.setup_identity import TERMINAL_STATES
        for item in persisted[:5]:
            item_state = str(item.get("state") or "").upper()
            active = bool(item.get("is_active")) and item_state not in TERMINAL_STATES
            lines.append(
                f"\n• {_safe(item.get('direction'))} · {_safe(item.get('state'))} · "
                f"{'ACTIVE' if active else 'INACTIVE'} · ID <code>{_safe(item.get('setup_id'))}</code>"
            )
        lines.extend([
            "\n<b>EVIDENCE LIMITS</b>",
            "• Scanner snapshots are in-memory and are not a fresh quote.",
            "• Database records are lifecycle history, not candle replay.",
            "• Analytics are not broker-executed P&amp;L.",
            "• Missing or stale sources cannot support a positive claim.",
        ])
        await update.effective_message.reply_text("\n".join(lines)[:3900], parse_mode="HTML")
    except Exception as exc:
        await update.effective_message.reply_text(
            f"⚠️ Evidence audit failed: <code>{_safe(type(exc).__name__)}</code>", parse_mode="HTML")
