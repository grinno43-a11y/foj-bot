"""
Guards for the single FOJ H4 OB engine.

BoS was retired in ADR-025, so the two-engine parity framing is gone.
What remains protects the invariants that were actually broken once:

- confirmation_time must be populated on REAL scanner output. Both engines
  once emitted confirmation_index but never confirmation_time; every
  downstream consumer reads the TIME, so setup identity collapsed and
  stages silently disabled while hand-built unit fixtures still passed.
- departure must precede mitigation (the H4 gate).
- invalidation is CLOSE-ONLY, both directions.
- every zone must match the shared builder.
- retired engine names must raise, not silently fall back.
"""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd
import pytest

from strategy.ob_core import (
    OBDirection, OBStatus, OrderBlock,
    apply_lifecycle, build_zone, extract_arrays,
)
from strategy.order_blocks import H4POIScanner
from strategy.ob_factory import OB_ENGINES, get_ob_scanner, resolve_engine_name
from strategy.setup_identity import make_setup_id, setup_id_for_ob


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
    """Deterministic, non-degenerate OHLC series exercising the scanner."""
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


# ============================================================
# Factory / naming
# ============================================================
def test_factory_resolves_foj():
    assert isinstance(get_ob_scanner("foj"), H4POIScanner)


def test_factory_default_matches_config():
    import strategy.config as cfg
    assert resolve_engine_name(None) == resolve_engine_name(cfg.H4_OB_ENGINE)


def test_factory_rejects_unknown_engine():
    with pytest.raises(ValueError):
        get_ob_scanner("nope")


def test_factory_rejects_retired_bos():
    for name in ("bos", "B", "pine", "TradingFinder"):
        with pytest.raises(ValueError):
            get_ob_scanner(name)


def test_legacy_fractal_name_still_resolves():
    """An old config or --ob-engine fractal must not break a run."""
    assert resolve_engine_name("fractal") == "foj"
    assert isinstance(get_ob_scanner("fractal"), H4POIScanner)


def test_engine_names_are_canonical():
    assert resolve_engine_name("A") == "foj"
    assert set(OB_ENGINES) == {"foj"}


def test_scanner_engine_name_matches_config():
    """The class attribute and the registry cannot drift apart."""
    assert H4POIScanner.ENGINE_NAME == resolve_engine_name(None)


# ============================================================
# Shared zone builder
# ============================================================
def test_every_zone_matches_shared_builder():
    df = _oscillating_df()
    _, _, opens, highs, lows, closes, n = extract_arrays(df)
    obs = get_ob_scanner().scan(df)
    assert len(obs) > 0
    for ob in obs:
        is_bull = ob.direction == OBDirection.BULLISH
        hi, lo, kind = build_zone(
            opens, closes, highs, lows, ob.index, is_bull=is_bull, n=n
        )
        assert (ob.high, ob.low, ob.poi_type) == (hi, lo, kind), (
            f"zone at idx {ob.index} does not match the shared builder"
        )


# ============================================================
# CONFIRMATION TIME — the field every downstream stage reads
# ============================================================
def test_confirmation_time_is_populated_for_every_zone():
    df = _oscillating_df()
    times = pd.to_datetime(df["time"])
    obs = get_ob_scanner().scan(df)
    assert len(obs) > 0
    for ob in obs:
        assert ob.confirmation_index is not None
        assert ob.confirmation_time is not None, (
            f"zone at idx {ob.index} has no confirmation_time"
        )
        assert pd.Timestamp(ob.confirmation_time) == times.iloc[ob.confirmation_index]
        assert pd.Timestamp(ob.confirmation_time) > pd.Timestamp(ob.time)


def test_setup_identity_includes_confirmation():
    obs = get_ob_scanner().scan(_oscillating_df())
    assert len(obs) > 0
    for ob in obs:
        with_conf = setup_id_for_ob("EURUSD", ob)
        without_conf = make_setup_id("EURUSD", ob.direction, ob.time, None)
        assert with_conf != without_conf, "setup id ignores confirmation"


def test_departure_precedes_mitigation():
    """The H4 gate must exist before any H4 return is recorded."""
    obs = get_ob_scanner().scan(_oscillating_df())
    for ob in obs:
        if ob.mitigation_index is not None:
            assert ob.departure_index is not None
            assert ob.departure_index < ob.mitigation_index
            assert ob.departure_time is not None


# ============================================================
# CLOSE-ONLY INVALIDATION (locked rule, both directions)
# ============================================================
def _run_lifecycle(ob, bars):
    df = _h4_df(bars)
    _, times, opens, highs, lows, closes, n = extract_arrays(df)
    apply_lifecycle([ob], highs=highs, lows=lows, closes=closes, times=times, n=n)
    return ob


def test_bullish_wick_through_zone_that_closes_inside_does_not_invalidate():
    bars = [
        (105.0, 106.0, 104.0, 105.5),
        (105.5, 106.0, 103.0, 105.0),
        (105.0, 105.5,  99.0, 101.0),
    ]
    ob = OrderBlock(direction=OBDirection.BULLISH, index=0, time=None,
                    high=102.0, low=100.0, confirmation_index=0)
    _run_lifecycle(ob, bars)
    assert ob.invalidation_index is None
    assert ob.status != OBStatus.INVALIDATED
    assert ob.mitigation_index == 2


def test_bullish_close_below_zone_invalidates():
    bars = [
        (105.0, 106.0, 104.0, 105.5),
        (105.5, 106.0, 103.0, 105.0),
        (105.0, 105.5,  99.0,  99.5),
    ]
    ob = OrderBlock(direction=OBDirection.BULLISH, index=0, time=None,
                    high=102.0, low=100.0, confirmation_index=0)
    _run_lifecycle(ob, bars)
    assert ob.status == OBStatus.INVALIDATED
    assert ob.invalidation_index == 2


def test_bearish_wick_through_zone_that_closes_inside_does_not_invalidate():
    bars = [
        (95.0, 96.0, 94.0, 95.5),
        (95.5, 97.0, 94.0, 95.0),
        (95.0, 101.0, 94.5, 99.0),
    ]
    ob = OrderBlock(direction=OBDirection.BEARISH, index=0, time=None,
                    high=100.0, low=98.0, confirmation_index=0)
    _run_lifecycle(ob, bars)
    assert ob.invalidation_index is None
    assert ob.status != OBStatus.INVALIDATED
    assert ob.mitigation_index == 2


def test_bearish_close_above_zone_invalidates():
    bars = [
        (95.0, 96.0, 94.0, 95.5),
        (95.5, 97.0, 94.0, 95.0),
        (95.0, 101.0, 94.5, 100.5),
    ]
    ob = OrderBlock(direction=OBDirection.BEARISH, index=0, time=None,
                    high=100.0, low=98.0, confirmation_index=0)
    _run_lifecycle(ob, bars)
    assert ob.status == OBStatus.INVALIDATED
    assert ob.invalidation_index == 2


def test_mitigation_requires_leaving_then_returning():
    bars = [
        (101.0, 101.5, 100.5, 101.0),
        (101.0, 101.5, 100.5, 101.0),
        (105.0, 106.0, 103.0, 105.5),
        (105.5, 105.8, 101.0, 101.5),
    ]
    ob = OrderBlock(direction=OBDirection.BULLISH, index=0, time=None,
                    high=102.0, low=100.0, confirmation_index=0)
    _run_lifecycle(ob, bars)
    assert ob.departure_index == 2
    assert ob.mitigation_index == 3
    assert ob.status == OBStatus.MITIGATED