import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path: sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd
from strategy.order_blocks import (
    H4POIScanner, OBDirection, OBStatus,
)


def _h4_df(bars):
    base = pd.Timestamp("2026-01-01 00:00")
    return pd.DataFrame({
        "time":  [base + pd.Timedelta(hours=4 * i) for i in range(len(bars))],
        "open":  [b[0] for b in bars],
        "high":  [b[1] for b in bars],
        "low":   [b[2] for b in bars],
        "close": [b[3] for b in bars],
    })


# ============================================================
# ============================================================

# ============================================================
# Full scanner: RB vs OB classification
# ============================================================

def _bull_setup_bars(loc_bar, break_bar_low):
    return [
        (100.0, 101.0,  99.0, 100.0),   # 0
        (100.0, 102.0, 100.0, 101.0),   # 1
        (101.0, 103.0, 100.5, 102.0),   # 2
        (102.0, 104.0, 101.5, 103.0),   # 3  top_x=3, top_y=104
        (103.0, 103.5, 102.0, 102.5),   # 4
        (102.5, 102.8, 101.0, 101.5),   # 5
        loc_bar,                        # 6  the candidate
        (100.7, 101.5, 100.2, 100.9),   # 7
        (100.9, 102.5, 100.5, 102.0),   # 8
        (102.0, 103.0, 101.8, 102.6),   # 9
        (102.6, 105.0, break_bar_low, 104.5),   # 10 break (close > 104)
    ]


def test_small_wick_with_no_fvg_is_classified_as_ob():
    # Body 0.5, lower wick 0.5 → 1x body. No FVG. Falls back to OB.
    loc_bar = (101.0, 102.0, 100.0, 100.5)
    bars = _bull_setup_bars(loc_bar, break_bar_low=100.5)
    df = _h4_df(bars)

    obs = H4POIScanner(length=4).scan(df)
    matches = [o for o in obs if o.index == 6]
    assert len(matches) == 1
    ob = matches[0]
    assert ob.direction == OBDirection.BULLISH
    assert ob.poi_type == "OB"
    assert ob.high == 102.0
    assert ob.low == 100.0


# ============================================================
# Lifecycle: INVALIDATED and MITIGATED
# ============================================================

def test_bullish_ob_invalidated_after_close_pierces_low():
    loc_bar = (101.0, 102.0, 100.0, 100.5)
    bars = _bull_setup_bars(loc_bar, break_bar_low=100.5)
    bars.append((104.5, 105.0, 99.0, 99.5))   # idx=11 — close 99.5 < ob.low 100 → invalidated
    df = _h4_df(bars)

    obs = H4POIScanner(length=4).scan(df)
    matches = [o for o in obs if o.index == 6]
    assert len(matches) == 1
    ob = matches[0]
    assert ob.status == OBStatus.INVALIDATED
    assert ob.invalidation_index == 11
    assert ob.invalidation_time is not None


def test_bullish_ob_mitigated_after_leaving_and_returning():
    loc_bar = (101.0, 102.0, 100.0, 100.5)
    bars = _bull_setup_bars(loc_bar, break_bar_low=100.5)
    bars.append((104.5, 106.0, 103.0, 105.5))   # idx=11 — low 103 > ob.high 102 → left
    bars.append((105.5, 105.8, 101.0, 101.5))   # idx=12 — low 101 < ob.high 102 → mitigated
    df = _h4_df(bars)

    obs = H4POIScanner(length=4).scan(df)
    matches = [o for o in obs if o.index == 6]
    assert len(matches) == 1
    ob = matches[0]
    assert ob.status == OBStatus.MITIGATED
    assert ob.mitigation_index == 12
    assert ob.mitigation_time is not None