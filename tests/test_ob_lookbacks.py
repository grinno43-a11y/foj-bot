"""
Guards for the multi-lookback merge (ADR-026).

Shortest lookback is canonical: every len-3 zone survives, a len-4 zone is
dropped only when it overlaps a kept len-3 zone, and no two zones of
different lookback overlap in the merged output.
"""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from strategy.order_blocks import H4POIScanner


def _h4_df(bars):
    base = pd.Timestamp("2026-01-01 00:00")
    return pd.DataFrame({
        "time":  [base + pd.Timedelta(hours=4 * i) for i in range(len(bars))],
        "open":  [b[0] for b in bars],
        "high":  [b[1] for b in bars],
        "low":   [b[2] for b in bars],
        "close": [b[3] for b in bars],
    })


def _oscillating_df(n=400):
    rng = np.random.default_rng(20261120)
    bars = []
    close = 100.0
    for _ in range(n):
        open_ = close
        close = open_ + float(rng.normal(0.0, 1.2))
        high = max(open_, close) + float(rng.uniform(0.05, 0.8))
        low = min(open_, close) - float(rng.uniform(0.05, 0.8))
        bars.append((open_, high, low, close))
    return _h4_df(bars)


def _key(o):
    return (o.direction, o.index, o.high, o.low)


def test_canonical_lookback_is_the_shortest():
    s = H4POIScanner(length=(4, 3))  # deliberately unordered
    assert s.lengths == (3, 4)
    assert s.length == 3


def test_multi_lookback_tags_source():
    obs = H4POIScanner(length=(3, 4)).scan(_oscillating_df())
    assert len(obs) > 0
    for ob in obs:
        assert ob.source_lookback in (3, 4)


def test_all_len3_zones_are_kept():
    df = _oscillating_df()
    len3 = H4POIScanner(length=3).scan(df)
    combined = H4POIScanner(length=(3, 4)).scan(df)
    assert {_key(o) for o in len3} == {
        _key(o) for o in combined if o.source_lookback == 3
    }


def test_no_cross_lookback_overlap_in_output():
    df = _oscillating_df()
    combined = H4POIScanner(length=(3, 4)).scan(df)
    n = len(df)
    threes = [o for o in combined if o.source_lookback == 3]
    fours = [o for o in combined if o.source_lookback == 4]
    for a in threes:
        for b in fours:
            assert not H4POIScanner._overlaps(a, b, n)


def test_combined_count_is_bounded():
    df = _oscillating_df()
    len3 = H4POIScanner(length=3).scan(df)
    len4 = H4POIScanner(length=4).scan(df)
    combined = H4POIScanner(length=(3, 4)).scan(df)
    assert len(combined) >= len(len3)
    assert len(combined) <= len(len3) + len(len4)


def test_single_lookback_path_is_unchanged():
    df = _oscillating_df()
    a = H4POIScanner(length=3).scan(df)
    b = H4POIScanner(length=(3,)).scan(df)
    assert [_key(o) + (o.poi_type,) for o in a] == [
        _key(o) + (o.poi_type,) for o in b
    ]