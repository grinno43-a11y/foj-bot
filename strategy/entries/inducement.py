from __future__ import annotations

from typing import Optional

import pandas as pd

from strategy.cisd import M15CISD
from strategy.entries.base import Entry, MODEL_INDUCEMENT, valid_price_direction


def build_inducement_entry(
    df: pd.DataFrame,
    cisd: M15CISD,
    *,
    sweep_high: float,
    sweep_low: float,
    sl_buffer: float,
) -> Optional[Entry]:
    """
    INDUCEMENT model: entry at the inducement pivot price.

    STOP RULE (fixed): the stop is the LOCKED SWEEP EXTREME +/- buffer —
    exactly what the STANDARD model uses, and exactly the level whose
    post-CISD breach invalidates the setup (liquidity.sweep_breached).
    One rule for both models; the stop and the invalidation are the same
    event, one buffer apart.

    Two overrides were removed:

    1. Nearest-FVG-within-30-bars stop. Arbitrary selection (first gap
       found walking backwards), no unfilled check, no relationship to the
       raid. It placed stops inside ordinary noise.

    2. min/max(sweep_extreme, entry_price) fallback. When the entry sat
       beyond the sweep extreme this returned entry +/- buffer — an
       exactly-one-pip stop — and ACCEPTED a geometrically invalid trade.
       ~22 of 61 losers in reports/trades/losers_table_full.txt carry
       exactly-1-pip stops produced by these two paths. The FVG path can
       never produce exactly 1 pip (strict inequality + buffer), so every
       such stop came from the fallback.

    Now: if the entry is not strictly on the correct side of the sweep
    extreme, the setup is REJECTED (None) instead of being given a
    manufactured stop. Rejection is the honest answer — an inducement
    pivot beyond the raid extreme means the sweep/CISD pairing is wrong,
    not that the stop should be 1 pip.
    """
    point = cisd.inducement_point or cisd.swing_point
    if point is None:
        return None

    is_bull = cisd.is_bullish
    entry_price = float(point.price)
    entry_idx = int(point.pivot_index)
    if entry_idx < 0 or entry_idx >= len(df):
        return None

    # Same formula as selector.find_m15_entry — one stop rule, both models.
    stop = float(sweep_low) - sl_buffer if is_bull else float(sweep_high) + sl_buffer

    if not valid_price_direction(is_bull, entry_price, stop):
        return None

    row = df.iloc[entry_idx]
    return Entry(
        direction=cisd.direction,
        model=MODEL_INDUCEMENT,
        entry_price=entry_price,
        sl_price=stop,
        reference_index=entry_idx,
        zone_high=float(row["high"]),
        zone_low=float(row["low"]),
    )