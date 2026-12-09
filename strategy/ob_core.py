"""
strategy/ob_core.py
Shared, engine-agnostic order-block foundations.

Zone construction and lifecycle (departure + mitigation +
close-only invalidation) live here exactly once.

LIFECYCLE STAGES
----------------
DEPARTURE   first bar after confirmation that is ENTIRELY beyond the zone.
            This is the H4 gate: price has demonstrably left the OB.
            Downstream H1 work may not begin until this bar CLOSES.
MITIGATION  first bar back inside the zone after departure. Recorded for
            diagnostics; the H1 stage finds its own mitigation from the
            departure, so an H4 return is NOT required to progress.
INVALIDATION close-only beyond the far side. A wick through that closes
            back inside does not kill the zone.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional, Sequence

import numpy as np
import pandas as pd


# ============================================================
# MODELS
# ============================================================
class OBDirection(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"

class OBStatus(str, Enum):
    ACTIVE = "ACTIVE"
    MITIGATED = "MITIGATED"
    INVALIDATED = "INVALIDATED"

@dataclass
class OrderBlock:
    direction: OBDirection
    index: int
    time: Any
    high: float
    low: float
    poi_type: str = "OB"
    pivot_index: Optional[int] = None
    pivot_price: Optional[float] = None
    confirmation_index: Optional[int] = None
    confirmation_time: Any = None
    source_point_type: Optional[str] = None
    mitigation_index: Optional[int] = None
    mitigation_time: Any = None
    invalidation_index: Optional[int] = None
    invalidation_time: Any = None
    status: OBStatus = OBStatus.ACTIVE
    # H4 departure: the gate into the H1 stage.
    departure_index: Optional[int] = None
    departure_time: Any = None
    # Which spotting lookback produced this zone (multi-lookback dedupe).
    # None for hand-built fixtures and any pre-batch caller.
    source_lookback: Optional[int] = None

    @property
    def midpoint(self) -> float:
        return (self.high + self.low) / 2.0

# ============================================================
# ARRAY EXTRACTION
# ============================================================
def extract_arrays(df: pd.DataFrame):
    work = df.reset_index(drop=True)
    times = work["time"].values if "time" in work.columns else [None] * len(work)
    opens = work["open"].values
    highs = work["high"].values
    lows = work["low"].values
    closes = work["close"].values
    return work, times, opens, highs, lows, closes, len(work)


# ============================================================
# SHARED ZONE BUILDER
# ============================================================
def build_zone(
    opens: np.ndarray,
    closes: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    loc: int,
    *,
    is_bull: bool,
    n: int,
) -> tuple[float, float, str]:
    # Every anchor candle emits a standard OB zone (RB removed).
    loc = int(loc)
    return float(highs[loc]), float(lows[loc]), "OB"

# ============================================================
# SHARED LIFECYCLE
# ============================================================
def apply_lifecycle(
    order_blocks: Sequence[OrderBlock],
    *,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    times: Any,
    n: int,
) -> Sequence[OrderBlock]:
    for ob in order_blocks:
        if ob.confirmation_index is None:
            continue
        start = max(0, int(ob.confirmation_index) + 1)
        is_bull = ob.direction == OBDirection.BULLISH
        for k in range(start, n):
            high = highs[k]
            low = lows[k]
            close = closes[k]
            invalidated = (
                (is_bull and close < ob.low)
                or (not is_bull and close > ob.high)
            )
            if invalidated:
                ob.invalidation_index = k
                ob.invalidation_time = times[k]
                ob.status = OBStatus.INVALIDATED
                break
            is_outside = (
                (is_bull and low > ob.high)
                or (not is_bull and high < ob.low)
            )
            if is_outside:
                if ob.departure_index is None:
                    ob.departure_index = k
                    ob.departure_time = times[k]
                continue
            if ob.departure_index is not None and ob.mitigation_index is None:
                touched = (
                    (is_bull and low < ob.high)
                    or (not is_bull and high > ob.low)
                )
                if touched:
                    ob.mitigation_index = k
                    ob.mitigation_time = times[k]
                    if ob.status == OBStatus.ACTIVE:
                        ob.status = OBStatus.MITIGATED
    return order_blocks
