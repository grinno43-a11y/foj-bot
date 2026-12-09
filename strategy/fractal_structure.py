"""
strategy/fractal_structure.py

Fractal market-structure identification. Canonical module — the old
strategy/lux_structure.py is retired.

ALGORITHM IS VERBATIM. Only the identifiers changed:
    LuxFractalStructure -> FractalStructure
    LuxSwingPoint       -> FractalSwingPoint
StructureState is unchanged.

Do not "tidy" the dh/dl loops or the bullf/bearf conditions. They are the
baseline that produced every recorded backtest. A cosmetic edit here moves
H4 regime, H4 range, equilibrium, the array filter and target bounds.

Old class names are aliased at the bottom so a stale reference to
FractalStructure's old spelling still resolves through this module.
"""
from __future__ import annotations

from enum import Enum
from dataclasses import dataclass
from typing import Any, Optional

import pandas as pd

from strategy.config import H4_SWING_LOOKBACK


class StructureState(str, Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    RANGING = "RANGING"


@dataclass
class FractalSwingPoint:
    point_type: str  # "HH", "LH", "LL", "HL"
    price: float
    pivot_index: int
    pivot_time: Any
    # A pivot at `pivot_index` is only knowable `p` bars later. Anything that
    # filters "structure known as-of time X" MUST use confirmed_time, not
    # pivot_time, or it leaks look-ahead into range/array/target selection.
    confirmed_index: Optional[int] = None
    confirmed_time: Any = None
    hierarchy: str = "INTERNAL"
    status: str = "ACTIVE"


class FractalStructure:
    def __init__(self, length: int = H4_SWING_LOOKBACK):
        self.length = length
        self.p = length // 2

    def process(self, df: pd.DataFrame) -> tuple[list[StructureState], list[FractalSwingPoint]]:
        states = []
        swings = []

        os_state = 0
        upper_val = None
        upper_x = None
        upper_crossed = True
        lower_val = None
        lower_x = None
        lower_crossed = True

        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values
        times = df["time"].values if "time" in df.columns else [None] * len(df)

        length = self.length
        p = self.p

        for i in range(len(df)):
            if i < length:
                states.append(StructureState.RANGING)
                continue

            dh = sum(1 if highs[i-j] > highs[i-j-1] else (-1 if highs[i-j] < highs[i-j-1] else 0) for j in range(0, p))
            dh_p = sum(1 if highs[i-p-j] > highs[i-p-j-1] else (-1 if highs[i-p-j] < highs[i-p-j-1] else 0) for j in range(0, p))
            dl = sum(1 if lows[i-j] > lows[i-j-1] else (-1 if lows[i-j] < lows[i-j-1] else 0) for j in range(0, p))
            dl_p = sum(1 if lows[i-p-j] > lows[i-p-j-1] else (-1 if lows[i-p-j] < lows[i-p-j-1] else 0) for j in range(0, p))

            bullf = (dh == -p) and (dh_p == p) and (highs[i-p] == max(highs[i-length+1:i+1]))
            bearf = (dl == p) and (dl_p == -p) and (lows[i-p] == min(lows[i-length+1:i+1]))

            if bullf:
                upper_val = highs[i-p]
                upper_x = i - p
                upper_crossed = False
                swings.append(FractalSwingPoint("LH", upper_val, upper_x, times[upper_x], i, times[i]))

            if bearf:
                lower_val = lows[i-p]
                lower_x = i - p
                lower_crossed = False
                swings.append(FractalSwingPoint("LL", lower_val, lower_x, times[lower_x], i, times[i]))

            if upper_val is not None and closes[i] > upper_val and not upper_crossed:
                os_state = 1
                upper_crossed = True
                swings.append(FractalSwingPoint("HH", upper_val, upper_x, times[upper_x], i, times[i]))
            elif lower_val is not None and closes[i] < lower_val and not lower_crossed:
                os_state = -1
                lower_crossed = True
                swings.append(FractalSwingPoint("HL", lower_val, lower_x, times[lower_x], i, times[i]))

            if os_state == 1:
                states.append(StructureState.BULLISH)
            elif os_state == -1:
                states.append(StructureState.BEARISH)
            else:
                states.append(StructureState.RANGING)

        return states, swings


# Retired spellings. Same objects, not copies.
LuxFractalStructure = FractalStructure
LuxSwingPoint = FractalSwingPoint

__all__ = [
    "StructureState",
    "FractalSwingPoint",
    "FractalStructure",
    "LuxSwingPoint",
    "LuxFractalStructure",
]