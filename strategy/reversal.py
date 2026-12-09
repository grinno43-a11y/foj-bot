from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

from strategy.external_structure import ExternalStructure, ExternalSwing
from strategy.config import (
    EXTERNAL_SWING_LOOKBACK, DAILY_REVERSAL_EXPIRY_DAYS,
    REVERSAL_MIN_DAILY_BARS,
)


def _to_utc(value: Any) -> pd.Timestamp:
    """Convert timestamps to UTC. Naive timestamps are interpreted as UTC."""
    return pd.to_datetime(value, utc=True)


@dataclass
class ReversalContext:
    bias: str
    daily_sweep_price: Optional[float] = None
    daily_sweep_time: Any = None
    h4_protected_level: Optional[float] = None
    h4_break_time: Any = None


def detect_reversal_bias(
    d1_df: pd.DataFrame,
    h4_df: pd.DataFrame,
    as_of_time: Any,
    *,
    expiry_days: int = DAILY_REVERSAL_EXPIRY_DAYS,
    ext_lookback: int = EXTERNAL_SWING_LOOKBACK,
) -> ReversalContext:
    """
    Evaluates reversal bias using only data available at as_of_time.

    All timestamps are normalised to UTC before comparisons.
    Naive timestamps are interpreted as UTC.
    """
    if d1_df is None or h4_df is None or as_of_time is None:
        return ReversalContext(bias="NONE")

    if d1_df.empty or h4_df.empty:
        return ReversalContext(bias="NONE")

    if "time" not in d1_df.columns or "time" not in h4_df.columns:
        return ReversalContext(bias="NONE")

    as_of_ts = _to_utc(as_of_time)

    # Work on copies so the caller's DataFrames are not modified.
    d1_work = d1_df.copy()
    h4_work = h4_df.copy()

    d1_work["time"] = pd.to_datetime(d1_work["time"], utc=True)
    h4_work["time"] = pd.to_datetime(h4_work["time"], utc=True)

    # 1. Filter data without look-ahead.
    # Candle timestamps represent candle open times.
    # Only fully closed candles are eligible.
    d1 = d1_work[
        d1_work["time"] + pd.Timedelta(days=1) <= as_of_ts
    ].reset_index(drop=True)

    h4 = h4_work[
        h4_work["time"] + pd.Timedelta(hours=4) <= as_of_ts
    ].reset_index(drop=True)

    if len(d1) < REVERSAL_MIN_DAILY_BARS or len(h4) < ext_lookback + 2:
        return ReversalContext(bias="NONE")

    # 2. Scan daily swings.
    d1_swings = ExternalStructure(length=ext_lookback).process(d1)

    if not d1_swings:
        return ReversalContext(bias="NONE")

    # Latest confirmed D1 swings before as_of_time.
    latest_low = None
    latest_high = None

    for sw in reversed(d1_swings):
        if _to_utc(sw.confirmed_time) > as_of_ts:
            continue

        if sw.point_type in ("LL", "HL") and latest_low is None:
            latest_low = sw

        if sw.point_type in ("HH", "LH") and latest_high is None:
            latest_high = sw

        if latest_low is not None and latest_high is not None:
            break

    sweep = _detect_daily_sweep(
        d1,
        latest_low,
        latest_high,
        expiry_days,
        as_of_ts,
    )

    if sweep is None:
        return ReversalContext(bias="NONE")

    direction, sweep_price, sweep_time, pivot_price = sweep
    sweep_time = _to_utc(sweep_time)

    # 3. Scan H4 structure.
    h4_swings = ExternalStructure(length=ext_lookback).process(h4)

    if not h4_swings:
        return ReversalContext(bias="NONE")

    if direction == "BULLISH":
        protected = ExternalStructure.protected_lh(
            h4_swings,
            sweep_time,
        )
    else:
        protected = ExternalStructure.protected_hl(
            h4_swings,
            sweep_time,
        )

    if protected is None:
        return ReversalContext(
            bias="NONE",
            daily_sweep_price=sweep_price,
            daily_sweep_time=sweep_time,
        )

    # 4. Confirm an H4 close beyond the protected level.
    # The H4 break must occur after the D1 sweep candle has closed.
    sweep_close_time = sweep_time + pd.Timedelta(days=1)

    break_row = _find_h4_break_after(
        h4,
        protected,
        direction,
        sweep_close_time,
    )

    if break_row is None:
        return ReversalContext(
            bias="NONE",
            daily_sweep_price=sweep_price,
            daily_sweep_time=sweep_time,
            h4_protected_level=protected.price,
        )

    return ReversalContext(
        bias=direction,
        daily_sweep_price=sweep_price,
        daily_sweep_time=sweep_time,
        h4_protected_level=protected.price,
        h4_break_time=break_row["time"],
    )


def _detect_daily_sweep(
    d1: pd.DataFrame,
    latest_low: Optional[ExternalSwing],
    latest_high: Optional[ExternalSwing],
    expiry_days: int,
    as_of_time: pd.Timestamp,
) -> Optional[tuple[str, float, Any, float]]:

    as_of_ts = _to_utc(as_of_time)

    n = len(d1)
    look_start = max(0, n - expiry_days)
    look_end = n

    best = None

    for i in range(look_start, look_end):
        row = d1.iloc[i]

        low = float(row["low"])
        high = float(row["high"])
        close = float(row["close"])
        ts = _to_utc(row["time"])

        # Skip candles that had not closed by as_of_time.
        if ts + pd.Timedelta(days=1) > as_of_ts:
            continue

        # Bullish daily sweep.
        if latest_low is not None:
            if low < latest_low.price and close > latest_low.price:
                if _to_utc(latest_low.confirmed_time) < ts:
                    best = (
                        "BULLISH",
                        low,
                        ts,
                        latest_low.price,
                    )

        # Bearish daily sweep.
        if latest_high is not None:
            if high > latest_high.price and close < latest_high.price:
                if _to_utc(latest_high.confirmed_time) < ts:
                    if best is None or ts > best[2]:
                        best = (
                            "BEARISH",
                            high,
                            ts,
                            latest_high.price,
                        )

    return best


def _find_h4_break_after(
    h4: pd.DataFrame,
    protected: ExternalSwing,
    direction: str,
    sweep_close_time: pd.Timestamp,
) -> Optional[dict]:

    sweep_close_ts = _to_utc(sweep_close_time)

    for i in range(len(h4)):
        row = h4.iloc[i]
        ts = _to_utc(row["time"])

        # H4 candle must close AFTER the D1 sweep candle closes.
        if ts + pd.Timedelta(hours=4) <= sweep_close_ts:
            continue

        close = float(row["close"])

        if direction == "BULLISH" and close > protected.price:
            return {
                "index": i,
                "time": ts,
                "close": close,
            }

        if direction == "BEARISH" and close < protected.price:
            return {
                "index": i,
                "time": ts,
                "close": close,
            }

    return None
