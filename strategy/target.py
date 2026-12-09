from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Tuple

import pandas as pd

from strategy.order_blocks import OBDirection
from strategy.config import MIN_TARGET_RR


@dataclass
class TargetLiquidity:
    price: float
    source_index: int
    source_time: Any
    source_point_type: str


def _known_time(pivot: Any) -> Any:
    """Time at which the pivot was actually knowable (confirmation, not pivot)."""
    ct = getattr(pivot, "confirmed_time", None)
    return ct if ct is not None else pivot.pivot_time


def find_h4_range(swings: list[Any]) -> Tuple[Optional[float], Optional[float]]:
    if not swings:
        return None, None
    highs = [s for s in swings if s.point_type in {"HH", "LH"}]
    lows = [s for s in swings if s.point_type in {"LL", "HL"}]
    range_high = max(highs, key=lambda x: x.pivot_index).price if highs else None
    range_low = max(lows, key=lambda x: x.pivot_index).price if lows else None
    return range_high, range_low


def find_target_liquidity(
    swings: list[Any],
    *,
    direction: OBDirection,
    entry_price: float,
    sl_price: float,
    range_high: Optional[float] = None,
    range_low: Optional[float] = None,
    before_time: Optional[Any] = None,
    min_rr: float = MIN_TARGET_RR,
) -> Optional[TargetLiquidity]:
    """Select a confirmed H4 swing extreme as the directional target.

    Bullish signals target the highest eligible H4 swing high above entry.
    Bearish signals target the lowest eligible H4 swing low below entry.
    H4 swing points are generated with H4_SWING_LOOKBACK (configured as 3).
    When `before_time` is supplied, only points confirmed strictly before that
    time are eligible; pivot_time alone is not enough to establish availability.

    range_high/range_low are optional legacy bounds. FOJ's live and
    backtest pipelines pass no range bounds: the eligible target is selected
    from the full set of confirmed H4 swing points available before the CISD.
    """
    if not swings:
        return None
    risk = abs(float(entry_price) - float(sl_price))
    if risk <= 0:
        return None

    before = pd.to_datetime(before_time) if before_time is not None else None
    candidates = []
    for pivot in swings:
        ptype = str(getattr(pivot, "point_type", "")).upper()
        price = float(pivot.price)
        known = _known_time(pivot)
        if before is not None:
            if known is None or pd.to_datetime(known) >= before:
                continue

        if direction == OBDirection.BULLISH:
            if ptype not in {"HH", "LH"} or price <= float(entry_price):
                continue
            if range_high is not None and price > float(range_high):
                continue
            rr = (price - float(entry_price)) / risk
        else:
            if ptype not in {"LL", "HL"} or price >= float(entry_price):
                continue
            if range_low is not None and price < float(range_low):
                continue
            rr = (float(entry_price) - price) / risk

        if min_rr > 0 and rr < float(min_rr):
            continue
        candidates.append(pivot)

    if not candidates:
        return None

    best = (max(candidates, key=lambda p: float(p.price))
            if direction == OBDirection.BULLISH
            else min(candidates, key=lambda p: float(p.price)))
    return TargetLiquidity(
        price=float(best.price),
        source_index=int(best.pivot_index),
        source_time=best.pivot_time,
        source_point_type=str(best.point_type),
    )
