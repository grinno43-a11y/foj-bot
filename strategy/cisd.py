from __future__ import annotations

import weakref
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Optional

import numpy as np
import pandas as pd

from strategy.order_blocks import OBDirection
from strategy.zigzag import ZigZagEngine
from strategy.config import (
    ZIGZAG_LOOKBACK, M15_CISD_SWEEP_DELAY_MINUTES,
    CISD_STANDARD_MAX_PIVOTS,
)


@dataclass
class M15CISD:
    direction: OBDirection
    cisd_level: float
    cisd_bar_index: int
    cisd_bar_time: Any
    cisd_bar_close: float
    cisd_bar_high: float
    cisd_bar_low: float
    swing_point: Any = None
    pullback_point: Optional[Any] = None
    model: str = "STANDARD"
    range_high: Optional[float] = None
    range_low: Optional[float] = None
    pivot_count: int = 0
    sweep_start_index: Optional[int] = None
    inducement_point: Optional[Any] = None
    zigzag_prd: int = ZIGZAG_LOOKBACK

    @property
    def is_bullish(self) -> bool:
        return self.direction == OBDirection.BULLISH


def _pivot_object(pivot, global_offset: int, *, is_high: bool) -> SimpleNamespace:
    return SimpleNamespace(
        pivot_index=global_offset + int(pivot.index),
        price=float(pivot.price),
        is_high=is_high,
    )


# ============================================================
# PREPARED FRAME  (perf)
# ============================================================
@dataclass
class M15Prepared:
    times: pd.DatetimeIndex
    highs: np.ndarray
    lows: np.ndarray
    closes: np.ndarray
    n: int


def prepare_m15(m15_df: pd.DataFrame) -> M15Prepared:
    """
    Two costs removed from the per-call path:

    1. pd.to_datetime over the FULL M15 frame (100k+ rows on a multi-year
       run) executed on every invocation.
    2. `sub.iloc[bar_index]` inside the scan loop — pandas scalar row access
       is microseconds each, so a 20k-bar slice cost ~0.2s per call. Reading
       pre-extracted numpy arrays is nanoseconds.
    """
    work = m15_df.reset_index(drop=True)
    return M15Prepared(
        times=pd.DatetimeIndex(pd.to_datetime(work["time"])),
        highs=work["high"].astype(float).to_numpy(),
        lows=work["low"].astype(float).to_numpy(),
        closes=work["close"].astype(float).to_numpy(),
        n=len(work),
    )


class _PreparedCache:
    """Single-entry weakref-identity cache. See liquidity._PreparedCache."""
    __slots__ = ("_ref", "_len", "_last", "_prep")

    def __init__(self):
        self._ref = None
        self._len = -1
        self._last = None
        self._prep = None

    def get(self, df: pd.DataFrame) -> M15Prepared:
        cur = self._ref() if self._ref is not None else None
        n = len(df)
        last = df["time"].iloc[-1] if n else None
        if cur is df and self._len == n and self._last == last and self._prep is not None:
            return self._prep
        prep = prepare_m15(df)
        try:
            self._ref = weakref.ref(df)
        except TypeError:
            self._ref = None
        self._len, self._last, self._prep = n, last, prep
        return prep


_CACHE = _PreparedCache()


def find_m15_cisd(
    m15_df: pd.DataFrame,
    m15_internal_points: Optional[list[Any]] = None,
    *,
    sweep_time: Any,
    direction: OBDirection,
    prd: int = ZIGZAG_LOOKBACK,
    sweep_bar_minutes: int = M15_CISD_SWEEP_DELAY_MINUTES,
    end_time: Any = None,
    prepared: Optional[M15Prepared] = None,
) -> Optional[M15CISD]:
    """
    Find M15 CISD from fresh ZigZag structure formed after the H1 sweep.

    If `end_time` is provided (typically the OB's invalidation_time + 4h),
    the scan stops at that time. Any CISD that would have formed after
    invalidation is not considered — this is both a correctness guarantee
    and a large efficiency win.

    Ordering gate is UNCHANGED and correct by design: a bull requires
    first=HIGH, second=LOW. If a new low appears after the sweep bar closed,
    the raid is still extending, so returning None lets the caller advance
    to the next, deeper sweep event.
    """
    if m15_df.empty or "time" not in m15_df.columns or sweep_time is None:
        return None
    if prd < 2 or sweep_bar_minutes < 1:
        return None

    prep = prepared if prepared is not None else _CACHE.get(m15_df)
    times = prep.times
    highs, lows, closes, n = prep.highs, prep.lows, prep.closes, prep.n

    post_sweep_start = pd.to_datetime(sweep_time) + pd.Timedelta(minutes=sweep_bar_minutes)
    start_idx = int(times.searchsorted(post_sweep_start, side="left"))

    if end_time is not None:
        end_idx = int(times.searchsorted(pd.to_datetime(end_time), side="right"))
    else:
        end_idx = n

    if start_idx >= end_idx:
        return None
    if end_idx - start_idx < 2:
        return None

    sub = pd.DataFrame({
        "high": highs[start_idx:end_idx],
        "low": lows[start_idx:end_idx],
    })

    bullish = direction == OBDirection.BULLISH
    expected_first_is_high = bullish
    expected_second_is_high = not bullish

    first = None
    second = None
    range_high = None
    range_low = None

    for bar_index, active_pivots in ZigZagEngine(prd=prd).process_states(sub):
        if len(active_pivots) < 2:
            continue

        if first is None:
            first = active_pivots[0]
            second = active_pivots[1]
            if (
                first.is_high != expected_first_is_high
                or second.is_high != expected_second_is_high
            ):
                return None
            range_high = max(float(first.price), float(second.price))
            range_low = min(float(first.price), float(second.price))
            continue

        if bar_index <= int(second.index):
            continue

        g = start_idx + bar_index
        close = float(closes[g])
        cisd_level = float(range_high if bullish else range_low)
        range_broken = close > cisd_level if bullish else close < cisd_level
        if not range_broken:
            continue

        # Exclude the break candle's provisional pivot from structure counting
        pivots_before_break = [p for p in active_pivots if p.index < bar_index]
        pivot_count = len(pivots_before_break)

        if pivot_count <= CISD_STANDARD_MAX_PIVOTS:
            model = "STANDARD"
            inducement_point = None
        else:
            model = "INDUCEMENT"
            if bullish:
                eligible = [p for p in pivots_before_break if not p.is_high]
                if not eligible:
                    continue
                inducement_pivot = min(eligible, key=lambda p: float(p.price))
            else:
                eligible = [p for p in pivots_before_break if p.is_high]
                if not eligible:
                    continue
                inducement_pivot = max(eligible, key=lambda p: float(p.price))
            inducement_point = _pivot_object(
                inducement_pivot, start_idx, is_high=not bullish
            )

        protected = _pivot_object(first, start_idx, is_high=first.is_high)
        pullback = _pivot_object(second, start_idx, is_high=second.is_high)

        return M15CISD(
            direction=direction,
            cisd_level=cisd_level,
            cisd_bar_index=g,
            cisd_bar_time=times[g],
            cisd_bar_close=close,
            cisd_bar_high=float(highs[g]),
            cisd_bar_low=float(lows[g]),
            swing_point=protected,
            pullback_point=pullback,
            model=model,
            range_high=range_high,
            range_low=range_low,
            pivot_count=pivot_count,
            sweep_start_index=start_idx,
            inducement_point=inducement_point,
            zigzag_prd=prd,
        )

    return None
