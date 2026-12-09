import sys
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from strategy.entries import find_m15_entry, _find_ob_candidate
from strategy.order_blocks import OBDirection

ALL_MODELS = ("M15_OB", "M15_FVG", "M15_INDUCEMENT")
IDM_ONLY = ("M15_INDUCEMENT",)
OB_ONLY = ("M15_OB",)


def _m15_from_bars(bars, start="2026-01-01 00:00"):
    """bars are (open, high, low, close) tuples."""
    base = pd.Timestamp(start)
    return pd.DataFrame({
        "time":   [base + pd.Timedelta(minutes=15 * i) for i in range(len(bars))],
        "open":   [b[0] for b in bars],
        "high":   [b[1] for b in bars],
        "low":    [b[2] for b in bars],
        "close":  [b[3] for b in bars],
    })


def _cisd(is_bull, idx=5):
    return SimpleNamespace(
        is_bullish=is_bull,
        direction=OBDirection.BULLISH if is_bull else OBDirection.BEARISH,
        model="STANDARD",
        cisd_bar_index=idx,
        sweep_start_index=0,
        swing_point=SimpleNamespace(pivot_index=0),
    )


def _idm_cisd(is_bull, *, entry_price, entry_idx=5, cisd_idx=9):
    return SimpleNamespace(
        is_bullish=is_bull,
        direction=OBDirection.BULLISH if is_bull else OBDirection.BEARISH,
        model="INDUCEMENT",
        cisd_bar_index=cisd_idx,
        sweep_start_index=0,
        swing_point=SimpleNamespace(pivot_index=0, price=entry_price),
        inducement_point=SimpleNamespace(pivot_index=entry_idx, price=entry_price),
    )


# ============================================================
# M15 OB candidate selection
# ============================================================
def test_ob_candidate_picks_farthest_opposing_candle():
    bars = [
        ( 98.5,  99.0,  97.5,  98.5),   # 0: sweep
        ( 99.5, 100.5,  98.5,  99.0),   # 1: OB A — bearish, high 100.5
        ( 99.0, 101.0, 100.6, 100.8),   # 2: low 100.6 > 100.5 → left
        (100.8, 101.5, 100.8, 101.2),   # 3
        (101.8, 102.0, 101.5, 101.6),   # 4: OB B — bearish, high 102.0
        (101.6, 103.0, 102.2, 102.8),   # 5: CISD
    ]
    df = _m15_from_bars(bars)
    ob = _find_ob_candidate(df, _cisd(True), min_size=0.0005, sweep_idx=0)
    assert ob is not None
    idx, high, low = ob
    assert idx == 1
    assert high == 100.5


def test_ob_candidate_survives_next_bar_overlap_without_gap():
    """Bar 2 opens inside the OB range — continuous market, no gap."""
    bars = [
        ( 98.5,  99.0,  97.5,  98.5),
        (100.0, 100.5,  98.5,  99.0),   # OB high 100.5
        ( 99.0, 100.2,  98.8, 100.0),   # overlaps, not clear yet
        (100.0, 101.5, 100.6, 101.2),   # low 100.6 > 100.5 → LEFT
        (101.2, 102.5, 101.0, 102.0),
        (102.0, 104.0, 101.8, 103.5),
    ]
    df = _m15_from_bars(bars)
    cisd = _cisd(True)
    ob = _find_ob_candidate(df, cisd, min_size=0.0, sweep_idx=0)
    assert ob is not None
    idx, high, low = ob
    assert idx == 1 and high == 100.5

    entry = find_m15_entry(
        df, cisd, sweep_high=99.0, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001, min_ob_pips=0.0,
    )
    assert entry is not None
    assert entry.model == "M15_OB"
    assert entry.entry_price == 100.5


def test_ob_candidate_rejected_when_price_returns_after_leaving():
    bars = [
        ( 98.5,  99.0,  97.5,  98.5),
        (100.0, 100.5,  98.5,  99.0),   # OB high 100.5
        ( 99.0, 101.5, 100.6, 101.2),   # LEFT
        (101.2, 101.5, 100.0, 100.3),   # low 100.0 <= 100.5 → REVISITED
        (100.3, 102.0, 100.2, 101.5),
        (101.5, 104.0, 101.3, 103.5),
    ]
    df = _m15_from_bars(bars)
    assert _find_ob_candidate(df, _cisd(True), min_size=0.0, sweep_idx=0) is None


def test_ob_candidate_rejected_when_price_never_clears_zone():
    bars = [
        ( 98.5,  99.0,  97.5,  98.5),
        (100.0, 100.5,  98.5,  99.0),
        ( 99.0, 100.4,  98.8, 100.0),
        (100.0, 100.4,  99.5, 100.2),
        (100.2, 100.4,  99.8, 100.3),
        (100.3, 100.4,  99.9, 100.35),
    ]
    df = _m15_from_bars(bars)
    assert _find_ob_candidate(df, _cisd(True), min_size=0.0, sweep_idx=0) is None


def test_any_size_ob_is_accepted_with_zero_minimum():
    bars = [
        ( 98.5,  99.0,  97.5,  98.5),
        (100.2, 100.2, 100.0, 100.0),   # TINY bearish OB, range 0.2
        (100.1, 101.5, 100.3, 101.2),   # low 100.3 > 100.2 → LEFT
        (101.2, 102.5, 101.0, 102.0),
        (102.0, 103.0, 101.8, 102.6),
        (102.6, 104.0, 102.4, 103.5),
    ]
    df = _m15_from_bars(bars)
    cisd = _cisd(True)
    assert _find_ob_candidate(df, cisd, min_size=0.0, sweep_idx=0) is not None
    assert _find_ob_candidate(df, cisd, min_size=0.5, sweep_idx=0) is None

    entry = find_m15_entry(
        df, cisd, sweep_high=99.0, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001, min_ob_pips=0.0,
    )
    assert entry is not None and entry.model == "M15_OB"
    assert entry.entry_price == 100.2


def test_bullish_ob_entry_found_and_above_sl():
    bars = [
        ( 98.5,  99.0,  97.5,  98.5),
        ( 99.5, 100.5,  98.5,  99.0),
        ( 99.0, 101.0, 100.6, 100.8),
        (100.8, 102.5, 101.0, 102.3),
        (102.3, 103.0, 101.8, 102.8),
        (102.8, 104.0, 102.5, 103.8),
    ]
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _cisd(True), sweep_high=99.0, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001, min_ob_pips=0.0,
    )
    assert entry is not None and entry.model == "M15_OB"
    assert entry.entry_price == 100.5
    assert entry.sl_price < entry.entry_price


def test_bearish_ob_entry_found_and_below_sl():
    bars = [
        (103.5, 104.0, 103.0, 103.2),
        (102.0, 103.0, 101.8, 102.8),   # OB — bullish, low 101.8
        (101.7, 101.7, 100.0, 100.3),   # high 101.7 < 101.8 → LEFT
        (100.3, 100.5,  99.0,  99.3),
        ( 99.3,  99.5,  98.0,  98.3),
        ( 98.3,  98.5,  96.5,  96.8),
    ]
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _cisd(False), sweep_high=104.0, sweep_low=101.5,
        sl_buffer=0.0001, pip_size=0.0001, min_ob_pips=0.0,
    )
    assert entry is not None and entry.model == "M15_OB"
    assert entry.entry_price == 101.8
    assert entry.sl_price > entry.entry_price


# ============================================================
# INDUCEMENT entry + the locked-sweep-extreme stop
# ============================================================
def test_inducement_entry_uses_inducement_price():
    bars = [(100.0, 100.5, 99.5, 100.0)] * 10
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _idm_cisd(True, entry_price=99.0),
        sweep_high=100.5, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001,
        enabled_models=IDM_ONLY,
    )
    assert entry is not None
    assert entry.model == "M15_INDUCEMENT"
    assert entry.entry_price == 99.0
    assert entry.sl_price < entry.entry_price


def test_inducement_sl_is_sweep_low_minus_buffer_bull():
    bars = [(100.0, 100.5, 99.5, 100.0)] * 10
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _idm_cisd(True, entry_price=99.0),
        sweep_high=100.5, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001,
        enabled_models=IDM_ONLY,
    )
    assert entry is not None
    assert abs(entry.sl_price - (97.5 - 0.0001)) < 1e-9
    assert abs(entry.risk - (99.0 - 97.4999)) < 1e-9


def test_inducement_sl_is_sweep_high_plus_buffer_bear():
    bars = [(101.0, 101.5, 100.5, 101.0)] * 10
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _idm_cisd(False, entry_price=101.0),
        sweep_high=102.5, sweep_low=100.0,
        sl_buffer=0.0001, pip_size=0.0001,
        enabled_models=IDM_ONLY,
    )
    assert entry is not None
    assert abs(entry.sl_price - (102.5 + 0.0001)) < 1e-9
    assert entry.sl_price > entry.entry_price


def test_inducement_rejects_entry_beyond_sweep_extreme_bull():
    bars = [(100.0, 100.5, 99.5, 100.0)] * 10
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _idm_cisd(True, entry_price=97.0),
        sweep_high=100.5, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001,
        enabled_models=IDM_ONLY,
    )
    assert entry is None


def test_inducement_rejects_entry_beyond_sweep_extreme_bear():
    bars = [(101.0, 101.5, 100.5, 101.0)] * 10
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _idm_cisd(False, entry_price=103.0),
        sweep_high=102.5, sweep_low=100.0,
        sl_buffer=0.0001, pip_size=0.0001,
        enabled_models=IDM_ONLY,
    )
    assert entry is None


def test_inducement_sl_ignores_nearby_fvg():
    bars = [
        (100.0, 100.5, 99.5, 100.0),   # 0
        (100.0, 100.5, 99.5, 100.0),   # 1
        (100.0, 100.5, 99.5, 100.0),   # 2
        (100.0, 100.5, 99.5, 100.0),   # 3
        (100.0, 100.5, 99.5, 100.0),   # 4
        (100.0, 100.5, 99.5, 100.0),   # 5
        ( 97.5,  98.0, 97.0,  97.8),   # 6: FVG first candle, high 98.0
        ( 98.0,  98.3, 97.9,  98.2),   # 7
        ( 98.6,  99.2, 98.5,  99.0),   # 8: low 98.5 > 98.0 → bullish FVG
        ( 99.0,  99.5, 98.8,  99.2),   # 9: CISD
    ]
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _idm_cisd(True, entry_price=99.0, entry_idx=8, cisd_idx=9),
        sweep_high=100.5, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001,
        enabled_models=IDM_ONLY,
    )
    assert entry is not None
    assert abs(entry.sl_price - 97.4999) < 1e-9
    assert abs(entry.sl_price - 97.9999) > 1e-6


def test_entry_rejects_when_cisd_index_out_of_bounds():
    bars = [(100.0, 100.5, 99.5, 100.0)] * 5
    df = _m15_from_bars(bars)
    entry = find_m15_entry(
        df, _cisd(True, idx=100),
        sweep_high=100.5, sweep_low=97.5, pip_size=0.0001,
    )
    assert entry is None


# ============================================================
# Option (b): disabled IDM falls through to OB on the same CISD
# ============================================================
def test_disabled_inducement_falls_through_to_ob():
    bars = [
        ( 98.5,  99.0,  97.5,  98.5),
        (100.0, 100.5,  98.5,  99.0),   # valid OB high 100.5
        ( 99.0, 100.2,  98.8, 100.0),
        (100.0, 101.5, 100.6, 101.2),   # clears the OB
        (101.2, 102.5, 101.0, 102.0),
        (102.0, 104.0, 101.8, 103.5),
    ]
    df = _m15_from_bars(bars)
    cisd = _idm_cisd(True, entry_price=99.0, entry_idx=1, cisd_idx=5)

    entry = find_m15_entry(
        df, cisd,
        sweep_high=99.0, sweep_low=97.5,
        sl_buffer=0.0001, pip_size=0.0001,
        enabled_models=OB_ONLY,
    )
    assert entry is not None
    assert entry.model == "M15_OB"
    assert entry.entry_price == 100.5