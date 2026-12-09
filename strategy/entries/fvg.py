from __future__ import annotations

from typing import Optional, Tuple

import pandas as pd

from strategy.config import LEGACY_FVG_STOP_LOOKBACK_BARS

from strategy.cisd import M15CISD


def find_fvg_candidate(
    df: pd.DataFrame, cisd: M15CISD, *, sweep_idx: int
) -> Optional[Tuple[int, float, float]]:
    """
    NEAREST unfilled 3-bar gap between sweep and CISD (last candidate wins).
    Returns (candle_index, lower, upper) or None.

    Note the asymmetry with order_block.find_ob_candidate, which returns the
    FARTHEST. That is intentional and unchanged.
    """
    is_bull = cisd.is_bullish
    end = min(int(cisd.cisd_bar_index), len(df) - 1)
    candidates = []

    for i in range(max(sweep_idx + 2, 2), end + 1):
        old = df.iloc[i - 2]
        current = df.iloc[i]
        if is_bull:
            lower, upper = float(old["high"]), float(current["low"])
            if upper <= lower:
                continue
            later = df.iloc[i + 1 : end + 1]
            if not later.empty and (later["low"].astype(float) <= upper).any():
                continue
        else:
            lower, upper = float(current["high"]), float(old["low"])
            if upper <= lower:
                continue
            later = df.iloc[i + 1 : end + 1]
            if not later.empty and (later["high"].astype(float) >= lower).any():
                continue
        candidates.append((i, lower, upper))

    return candidates[-1] if candidates else None


def find_closest_fvg_stop(
    df: pd.DataFrame, entry_idx: int, is_bull: bool, entry_price: float
) -> Optional[float]:
    """
    Closest FVG to the inducement entry, used as a tight stop.
    Bearish: HIGH of the FVG's first candle. Bullish: LOW of it.

    ⚠️ CURRENTLY CONSUMED BY inducement.build_inducement_entry.
    That cross-model dependency is the thing the package split makes
    visible. The agreed fix removes it — IDM SL becomes the locked sweep
    extreme, same as STANDARD. After that fix this function has no caller
    and can be deleted.
    """
    start = max(0, entry_idx - LEGACY_FVG_STOP_LOOKBACK_BARS)
    for i in range(entry_idx, start + 1, -1):
        if i < 2:
            continue
        c1 = df.iloc[i - 2]
        c3 = df.iloc[i]
        if is_bull:
            if float(c3["low"]) > float(c1["high"]):
                fvg_low = float(c1["high"])
                if fvg_low < entry_price:
                    return fvg_low
        else:
            if float(c3["high"]) < float(c1["low"]):
                fvg_high = float(c1["low"])
                if fvg_high > entry_price:
                    return fvg_high
    return None
