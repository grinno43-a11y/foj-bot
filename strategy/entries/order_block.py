from __future__ import annotations

from typing import Optional, Tuple

import pandas as pd

from strategy.cisd import M15CISD


def find_ob_candidate(
    df: pd.DataFrame, cisd: M15CISD, *, min_size: float, sweep_idx: int
) -> Optional[Tuple[int, float, float]]:
    """
    Farthest unmitigated opposing candle between the sweep and the CISD.

    Iterates FORWARDS so the earliest (farthest from CISD in time) valid OB
    wins. Returns (candle_index, high, low), or None.

    An OB is offerable only if price LEFT the zone and never returned to the
    entry edge before the CISD bar — the same has_left -> mitigation lifecycle
    the H4 scanner uses.

    Two rules that are easy to get wrong, both covered by tests:

    1. min_size == 0 means NO minimum. Any opposing candle qualifies, however
       small. Guarding with `min_size > 0` keeps that case from being treated
       as a real threshold.

    2. The revisit scan must start AFTER price clears the zone, not at i+1.
       The candle immediately following an OB opens inside the OB's range, so
       scanning from i+1 trips on the very next bar and rejects every
       candidate in a continuous market. That silently disabled M15_OB
       entirely — 0 OB entries across 77 trades — while the old unit tests
       still passed because their fixtures used artificial gaps.
    """
    is_bull = cisd.is_bullish
    end = min(int(cisd.cisd_bar_index), len(df) - 1)
    swing_idx = getattr(cisd.swing_point, "pivot_index", sweep_idx)
    start = max(sweep_idx, int(swing_idx) - 12, 0)

    opens = df["open"].astype(float).to_numpy()
    highs = df["high"].astype(float).to_numpy()
    lows = df["low"].astype(float).to_numpy()
    closes = df["close"].astype(float).to_numpy()

    for i in range(start, end):
        o, c = float(opens[i]), float(closes[i])
        high, low = float(highs[i]), float(lows[i])

        opposing = c < o if is_bull else c > o
        if not opposing:
            continue
        if min_size > 0 and (high - low) < min_size:
            continue

        # 1. Price must fully clear the entry edge after the OB candle.
        leave_idx = None
        for j in range(i + 1, end + 1):
            cleared = (lows[j] > high) if is_bull else (highs[j] < low)
            if cleared:
                leave_idx = j
                break
        if leave_idx is None:
            continue        # never left the zone -> not an unmitigated OB

        # 2. It must never trade back to that edge before the CISD bar.
        revisited = False
        for j in range(leave_idx + 1, end + 1):
            touched = (lows[j] <= high) if is_bull else (highs[j] >= low)
            if touched:
                revisited = True
                break
        if revisited:
            continue

        return i, high, low

    return None