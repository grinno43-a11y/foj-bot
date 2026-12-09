"""
strategy/order_blocks.py
ENGINE "foj" — the H4POIScanner, now multi-lookback.

Spotting mechanism (per lookback, unchanged):
- rolling `length`-bar window drives an os_state flip
- a captured swing high (top_y/top_x) or low (btm_y/btm_x) is armed
- a close beyond that swing fires the POI
- the anchor candle is the extreme low/high searched between the swing
  and the break bar

MULTI-LOOKBACK (config.H4_OB_LOOKBACKS)
---------------------------------------
Each lookback is scanned independently and every zone is tagged with
source_lookback. They are then merged with SHORTEST-WINS dedupe:

  - The shortest lookback is canonical. ALL of its zones are kept,
    including ones that overlap each other (its behaviour is untouched).
  - A longer lookback's zone is dropped only if it OVERLAPS a kept
    canonical zone. Overlap = same direction + price-zone intersection +
    overlapping active lifecycle (confirmation -> invalidation, or end
    of data).
  - Zones never collide across lookbacks in the merged output.

This deliberately decouples the OB spotting window from H4_SWING_LOOKBACK,
which drives FractalStructure only (ADR-026).

CONFIRMATION TIME: every emitted zone carries confirmation_time as well as
confirmation_index. Downstream reads the TIME (setup identity, invalidation
origin); leaving it unset collapsed identities and silently disabled stages.
"""
from __future__ import annotations

from typing import Any, Optional, Sequence, Union

import pandas as pd

import strategy.config as cfg
from strategy.config import H4_SWING_LOOKBACK
from strategy.ob_core import (
    OBDirection,
    OBStatus,
    OrderBlock,
    apply_lifecycle,
    build_zone,
    extract_arrays,
)

__all__ = [
    "OBDirection",
    "OBStatus",
    "OrderBlock",
    "H4POIScanner",
]


class H4POIScanner:
    """FOJ fixed-window fractal swing break, optionally multi-lookback."""

    ENGINE_NAME = "foj"

    def __init__(self, length: Optional[Union[int, Sequence[int]]] = None):
        raw = length
        if raw is None:
            raw = getattr(cfg, "H4_OB_LOOKBACKS", None)
        if raw is None:
            raw = getattr(cfg, "H4_OB_LOOKBACK", None)
        if raw is None:
            raw = H4_SWING_LOOKBACK

        if isinstance(raw, int):
            lengths = [raw]
        else:
            lengths = list(raw)

        cleaned: list[int] = []
        for item in lengths:
            n = int(item)
            if n < 1:
                raise ValueError(f"OB lookback must be >= 1, got {n}")
            if n not in cleaned:
                cleaned.append(n)
        if not cleaned:
            raise ValueError("H4 OB lookbacks cannot be empty")

        # Ascending: shortest first = canonical for overlap dedupe.
        self.lengths = tuple(sorted(cleaned))
        self.length = self.lengths[0]

    def scan(
        self,
        df: pd.DataFrame,
        *,
        bos_events: Optional[list[Any]] = None,
        structure_points: Optional[list[Any]] = None,
    ) -> list[OrderBlock]:
        if df is None or len(df) == 0:
            return []
        if len(self.lengths) == 1:
            return self._scan_single(df, self.lengths[0])
        by_length = {L: self._scan_single(df, L) for L in self.lengths}
        return self._merge_lookbacks(by_length, n=len(df))

    def _scan_single(self, df: pd.DataFrame, length: int) -> list[OrderBlock]:
        if len(df) < length * 2 + 1:
            return []

        working, times, opens, highs, lows, closes, n = extract_arrays(df)
        order_blocks: list[OrderBlock] = []

        os_state = 0
        top_y = None
        top_x = None
        top_crossed = True
        btm_y = None
        btm_x = None
        btm_crossed = True

        for i in range(length, n):
            upper = max(highs[i - length + 1 : i + 1])
            lower = min(lows[i - length + 1 : i + 1])

            prev_os = os_state
            if highs[i - length] > upper:
                os_state = 0
            elif lows[i - length] < lower:
                os_state = 1

            if os_state == 0 and prev_os != 0:
                top_y = highs[i - length]
                top_x = i - length
                top_crossed = False

            if os_state == 1 and prev_os != 1:
                btm_y = lows[i - length]
                btm_x = i - length
                btm_crossed = False

            # ---- Bullish POI ----
            if top_y is not None and closes[i] > top_y and not top_crossed:
                top_crossed = True
                loc = top_x
                minima = highs[top_x]
                maxima = highs[top_x]
                for j in range(top_x, i):
                    if lows[j] <= minima:
                        minima = lows[j]
                        maxima = highs[j]
                        loc = j

                ob_high, ob_low, poi_type = build_zone(
                    opens, closes, highs, lows, loc, is_bull=True, n=n
                )
                order_blocks.append(OrderBlock(
                    direction=OBDirection.BULLISH,
                    index=loc,
                    time=times[loc],
                    high=ob_high,
                    low=ob_low,
                    poi_type=poi_type,
                    pivot_index=top_x,
                    pivot_price=float(top_y),
                    confirmation_index=i,
                    confirmation_time=times[i],
                    source_lookback=length,
                ))

            # ---- Bearish POI ----
            if btm_y is not None and closes[i] < btm_y and not btm_crossed:
                btm_crossed = True
                loc = btm_x
                maxima = lows[btm_x]
                minima = lows[btm_x]
                for j in range(btm_x, i):
                    if highs[j] >= maxima:
                        maxima = highs[j]
                        minima = lows[j]
                        loc = j

                ob_high, ob_low, poi_type = build_zone(
                    opens, closes, highs, lows, loc, is_bull=False, n=n
                )
                order_blocks.append(OrderBlock(
                    direction=OBDirection.BEARISH,
                    index=loc,
                    time=times[loc],
                    high=ob_high,
                    low=ob_low,
                    poi_type=poi_type,
                    pivot_index=btm_x,
                    pivot_price=float(btm_y),
                    confirmation_index=i,
                    confirmation_time=times[i],
                    source_lookback=length,
                ))

        apply_lifecycle(
            order_blocks, highs=highs, lows=lows, closes=closes, times=times, n=n
        )
        order_blocks.sort(key=lambda x: x.index)
        return order_blocks

    def _merge_lookbacks(self, by_length: dict[int, list[OrderBlock]], *, n: int) -> list[OrderBlock]:
        """Shortest lookback is canonical; longer zones survive only if they
        do not overlap a kept canonical zone. Within a single lookback the
        output is unchanged."""
        kept: list[OrderBlock] = []
        canonical = self.lengths[0]
        for length in self.lengths:  # ascending -> canonical processed first
            for ob in by_length.get(length, []):
                if length != canonical:
                    if any(
                        self._overlaps(ob, other, n)
                        for other in kept
                        if other.source_lookback != length
                    ):
                        continue
                kept.append(ob)
        kept.sort(key=lambda x: x.index)
        return kept

    @staticmethod
    def _overlaps(a: OrderBlock, b: OrderBlock, n: int) -> bool:
        """Same direction + price-zone intersection + overlapping active window."""
        if a.direction != b.direction:
            return False
        if max(a.low, b.low) > min(a.high, b.high):
            return False
        a_start = a.confirmation_index if a.confirmation_index is not None else a.index
        b_start = b.confirmation_index if b.confirmation_index is not None else b.index
        a_end = a.invalidation_index if a.invalidation_index is not None else n
        b_end = b.invalidation_index if b.invalidation_index is not None else n
        return a_start < b_end and b_start < a_end