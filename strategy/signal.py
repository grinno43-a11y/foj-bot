from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from strategy.cisd import M15CISD
from strategy.entries import Entry
from strategy.entries.base import MODEL_FVG, MODEL_INDUCEMENT, MODEL_OB
from strategy.liquidity import H1SweepOfPullback
from strategy.order_blocks import OBDirection, OrderBlock
from strategy.target import TargetLiquidity
import strategy.config as cfg

SETUP_MODEL_OB_MITIGATION = "H4_OB_MITIGATION"
SETUP_MODEL_LIQUIDITY_SWEEP = "H4_LIQUIDITY_SWEEP"
CONFIRMATION_CISD = "15M CISD"

# Every model the selector can emit MUST have a pretty label. A missing entry
# fell through to the raw constant, and the single underscore in
# "M15_INDUCEMENT" / "M15_FVG" was enough for Telegram to reject the whole
# message when a parse mode was set. Keyed off entries/base.py so a new model
# cannot drift out of this map.
_ENTRY_MODEL_PRETTY = {
    "OB": "Standard OB",
    MODEL_OB: "M15 Order Block",
    MODEL_FVG: "M15 Fair Value Gap",
    MODEL_INDUCEMENT: "M15 Inducement",
}


@dataclass
class Signal:
    instrument: str
    direction: OBDirection
    setup_model: str
    entry_model: str
    entry_price: float
    sl_price: float
    tp_price: float
    confirmation: str
    risk: float
    reward: float
    rr: float
    ob: Optional[OrderBlock] = None
    h1_sweep: Optional[H1SweepOfPullback] = None
    cisd: Optional[M15CISD] = None
    entry: Optional[Entry] = None
    target: Optional[TargetLiquidity] = None
    quality_score: float = 0.0
    quality_grade: str = "UNRATED"
    market_regime: str = "UNKNOWN"
    news_risk: str = "UNAVAILABLE"
    news_context: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "instrument": self.instrument,
            "direction": self.direction.value,
            "setup_model": self.setup_model,
            "entry_model": self.entry_model,
            "entry": self.entry_price,
            "sl": self.sl_price,
            "tp": self.tp_price,
            "confirmation": self.confirmation,
            "risk": self.risk,
            "reward": self.reward,
            "rr": self.rr,
            "ob_index": self.ob.index if self.ob else None,
            "ob_time": self.ob.time if self.ob else None,
            "ob_zone": (self.ob.low, self.ob.high) if self.ob else None,
            "poi_type": self.ob.poi_type if self.ob else None,
            "cisd_bar_index": self.cisd.cisd_bar_index if self.cisd else None,
            "cisd_bar_time": self.cisd.cisd_bar_time if self.cisd else None,
            "quality_score": self.quality_score, "quality_grade": self.quality_grade,
            "market_regime": self.market_regime, "news_risk": self.news_risk,
            "news_context": self.news_context,
        }

    def format_telegram(self) -> str:
        direction = "BUY" if self.direction == OBDirection.BULLISH else "SELL"
        entry_model_pretty = _ENTRY_MODEL_PRETTY.get(self.entry_model, self.entry_model)
        setup_pretty = self.setup_model.replace("_", " ").title()

        poi_str = ""
        if self.ob and self.ob.poi_type:
            poi_str = f"\nPOI Type:   {self.ob.poi_type}"

        ob_time_str = ""
        if self.ob and self.ob.time is not None:
            import pandas as pd
            try:
                from utils.time import format_display_time
                formatted = format_display_time(pd.to_datetime(self.ob.time))
                ob_time_str = f"\nOB Candle:  {formatted}"
            except Exception:
                ob_time_str = f"\nOB Candle:  {self.ob.time}"

        return (
            f"Direction: {direction}\n"
            f"Instrument: {self.instrument}\n"
            f"Setup Model: {setup_pretty}{poi_str}\n"
            f"Entry Model: {entry_model_pretty}{ob_time_str}\n"
            f"Entry: {self.entry_price:.5f}\n"
            f"Stop Loss: {self.sl_price:.5f}\n"
            f"Take Profit: {self.tp_price:.5f}\n"
            f"R:R = 1:{self.rr:.2f}\n"
            f"Confirmation: {self.confirmation}"
            + f"\nSignal Quality: {self.quality_grade} ({(self.quality_score / max(float(cfg.SIGNAL_SCORE_MAX), 1.0) * 100.0):.0f}/100)"
            + (f"\nMarket Regime: {self.market_regime}" if self.market_regime else "")
            + (f"\nNews Risk: {self.news_risk}" if self.news_risk else "")
            + (f"\nNews Context: {self.news_context}" if self.news_context else "")
        )


def build_signal(
    *,
    instrument: str,
    setup_model: str,
    entry: Entry,
    target: TargetLiquidity,
    cisd: M15CISD,
    ob: Optional[OrderBlock] = None,
    h1_sweep: Optional[H1SweepOfPullback] = None,
) -> Signal:
    if entry is None:
        raise ValueError("entry is required")
    if target is None:
        raise ValueError("target is required")
    if cisd is None:
        raise ValueError("cisd is required")

    if entry.direction == OBDirection.BULLISH:
        if target.price <= entry.entry_price:
            raise ValueError("bullish TP must be above entry")
        if entry.sl_price >= entry.entry_price:
            raise ValueError("bullish SL must be below entry")
    else:
        if target.price >= entry.entry_price:
            raise ValueError("bearish TP must be below entry")
        if entry.sl_price <= entry.entry_price:
            raise ValueError("bearish SL must be above entry")

    if entry.direction != cisd.direction:
        raise ValueError("entry direction does not match CISD")

    risk = abs(entry.entry_price - entry.sl_price)
    reward = abs(target.price - entry.entry_price)
    rr = (reward / risk) if risk > 0 else 0.0

    return Signal(
        instrument=instrument,
        direction=entry.direction,
        setup_model=setup_model,
        entry_model=entry.model,
        entry_price=entry.entry_price,
        sl_price=entry.sl_price,
        tp_price=target.price,
        confirmation=CONFIRMATION_CISD,
        risk=risk,
        reward=reward,
        rr=rr,
        ob=ob,
        h1_sweep=h1_sweep,
        cisd=cisd,
        entry=entry,
        target=target,
    )
