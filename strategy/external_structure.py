from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

from strategy.config import (
    EXTERNAL_SWING_LOOKBACK, EXTERNAL_STRUCTURE_MIN_LOOKBACK,
)


def _to_utc(value: Any) -> pd.Timestamp:
    """Convert a timestamp to UTC. Naive timestamps are interpreted as UTC."""
    return pd.to_datetime(value, utc=True)


@dataclass
class ExternalSwing:
    point_type: str
    price: float
    pivot_index: int
    pivot_time: Any
    confirmed_index: int
    confirmed_time: Any
    broken: bool = False
    broken_index: Optional[int] = None
    broken_time: Any = None


class ExternalStructure:
    def __init__(self, length: int = EXTERNAL_SWING_LOOKBACK):
        self.length = max(EXTERNAL_STRUCTURE_MIN_LOOKBACK, length)
        self.p = self.length // 2

    def process(self, df: pd.DataFrame) -> list[ExternalSwing]:
        if df.empty or "time" not in df.columns:
            return []

        work = df.reset_index(drop=True).copy()

        # Preserve pandas timestamps and standardise all times to UTC.
        work["time"] = pd.to_datetime(work["time"], utc=True)

        times = work["time"]
        highs = work["high"].values
        lows = work["low"].values
        closes = work["close"].values

        n = len(work)
        swings: list[ExternalSwing] = []

        last_high_swing: Optional[ExternalSwing] = None
        last_low_swing: Optional[ExternalSwing] = None

        # --- Phase 1: Detect confirmed pivots ---
        for i in range(self.p, n - self.p):
            window_highs = highs[i - self.p : i + self.p + 1]
            window_lows = lows[i - self.p : i + self.p + 1]

            is_pivot_high = highs[i] == window_highs.max()
            is_pivot_low = lows[i] == window_lows.min()

            confirmed_idx = i + self.p
            confirmed_time = times.iloc[confirmed_idx]

            if is_pivot_high and not is_pivot_low:
                if last_high_swing is None or highs[i] > last_high_swing.price:
                    point_type = "HH"
                else:
                    point_type = "LH"

                sw = ExternalSwing(
                    point_type=point_type,
                    price=float(highs[i]),
                    pivot_index=i,
                    pivot_time=times.iloc[i],
                    confirmed_index=confirmed_idx,
                    confirmed_time=confirmed_time,
                )

                swings.append(sw)
                last_high_swing = sw

            elif is_pivot_low and not is_pivot_high:
                if last_low_swing is None or lows[i] < last_low_swing.price:
                    point_type = "LL"
                else:
                    point_type = "HL"

                sw = ExternalSwing(
                    point_type=point_type,
                    price=float(lows[i]),
                    pivot_index=i,
                    pivot_time=times.iloc[i],
                    confirmed_index=confirmed_idx,
                    confirmed_time=confirmed_time,
                )

                swings.append(sw)
                last_low_swing = sw

        # --- Phase 2: Mark pivots broken by a later close ---
        for sw in swings:
            # A swing can only break AFTER its confirmation.
            start_k = sw.confirmed_index + 1

            for k in range(start_k, n):
                close = closes[k]

                if sw.point_type in ("HH", "LH"):
                    if close > sw.price:
                        sw.broken = True
                        sw.broken_index = k
                        sw.broken_time = times.iloc[k]
                        break

                else:  # LL or HL
                    if close < sw.price:
                        sw.broken = True
                        sw.broken_index = k
                        sw.broken_time = times.iloc[k]
                        break

        return swings

    # -------- Convenience helpers --------

    @staticmethod
    def protected_lh(
        swings: list[ExternalSwing],
        as_of_time: Any,
    ) -> Optional[ExternalSwing]:
        """Most recent unbroken LH confirmed before as_of_time."""
        as_of_ts = _to_utc(as_of_time)
        best = None

        for sw in swings:
            if sw.point_type != "LH":
                continue

            if _to_utc(sw.confirmed_time) > as_of_ts:
                continue

            if (
                sw.broken
                and sw.broken_time is not None
                and _to_utc(sw.broken_time) <= as_of_ts
            ):
                continue

            best = sw

        return best

    @staticmethod
    def protected_hl(
        swings: list[ExternalSwing],
        as_of_time: Any,
    ) -> Optional[ExternalSwing]:
        """Most recent unbroken HL confirmed before as_of_time."""
        as_of_ts = _to_utc(as_of_time)
        best = None

        for sw in swings:
            if sw.point_type != "HL":
                continue

            if _to_utc(sw.confirmed_time) > as_of_ts:
                continue

            if (
                sw.broken
                and sw.broken_time is not None
                and _to_utc(sw.broken_time) <= as_of_ts
            ):
                continue

            best = sw

        return best
