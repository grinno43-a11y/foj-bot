from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

import pandas as pd

from strategy.config import ZIGZAG_LOOKBACK


@dataclass
class ZigZagPoint:
    index: int
    price: float
    is_high: bool


class ZigZagEngine:
    """Trailing-window ZigZag used by the strategy.

    `process()` preserves the existing public behavior. `process_states()` is
    the causal/streaming form: it yields the pivot state known at each bar and
    is used by post-sweep CISD so later bars cannot rewrite earlier decisions.
    """

    def __init__(self, prd: int = ZIGZAG_LOOKBACK):
        if prd < 1:
            raise ValueError("prd must be >= 1")
        self.prd = prd

    def process_states(self, df: pd.DataFrame) -> Iterator[tuple[int, list[ZigZagPoint]]]:
        if len(df) < self.prd:
            return
        highs = df["high"].astype(float).to_numpy()
        lows = df["low"].astype(float).to_numpy()
        zigzag: list[ZigZagPoint] = []
        direction = 0

        for i in range(self.prd - 1, len(df)):
            window_high = highs[i - self.prd + 1 : i + 1]
            window_low = lows[i - self.prd + 1 : i + 1]
            ph = highs[i] == max(window_high)
            pl = lows[i] == min(window_low)

            if ph and not pl:
                direction = 1
            elif pl and not ph:
                direction = -1

            if direction == 1 and ph:
                if not zigzag or zigzag[-1].is_high:
                    if zigzag:
                        zigzag[-1].index = i
                        zigzag[-1].price = float(highs[i])
                    else:
                        zigzag.append(ZigZagPoint(i, float(highs[i]), True))
                else:
                    zigzag.append(ZigZagPoint(i, float(highs[i]), True))
            elif direction == -1 and pl:
                if not zigzag or not zigzag[-1].is_high:
                    if zigzag:
                        zigzag[-1].index = i
                        zigzag[-1].price = float(lows[i])
                    else:
                        zigzag.append(ZigZagPoint(i, float(lows[i]), False))
                else:
                    zigzag.append(ZigZagPoint(i, float(lows[i]), False))

            # Snapshot is detached so later same-side replacements cannot
            # mutate a state already consumed by the CISD detector.
            snapshot = [ZigZagPoint(p.index, p.price, p.is_high) for p in zigzag]
            yield i, snapshot

    def process(self, df: pd.DataFrame) -> list[ZigZagPoint]:
        final: list[ZigZagPoint] = []
        for _, state in self.process_states(df):
            final = state
        return final
