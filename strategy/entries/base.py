from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from strategy.order_blocks import OBDirection

# Model names. Single source of truth — signal.py's pretty-map and the
# backtest's ENTRY MODEL BREAKDOWN both key off these strings.
MODEL_OB = "M15_OB"
MODEL_FVG = "M15_FVG"
MODEL_INDUCEMENT = "M15_INDUCEMENT"

DEFAULT_ENTRY_PREFERENCE = (MODEL_OB, MODEL_FVG)


@dataclass
class Entry:
    direction: OBDirection
    model: str
    entry_price: float
    sl_price: float
    ob_candle_index: Optional[int] = None
    ob_high: Optional[float] = None
    ob_low: Optional[float] = None
    reference_index: Optional[int] = None
    zone_high: Optional[float] = None
    zone_low: Optional[float] = None

    @property
    def is_bullish(self) -> bool:
        return self.direction == OBDirection.BULLISH

    @property
    def risk(self) -> float:
        return abs(self.entry_price - self.sl_price)


def valid_price_direction(is_bull: bool, entry: float, stop: float) -> bool:
    """SL must sit below entry for a buy, above for a sell."""
    return stop < entry if is_bull else stop > entry