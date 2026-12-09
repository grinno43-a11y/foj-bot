"""tests/test_notify_events.py
Event derivation from synthetic bars. No MT5.
These pin the semantics you care about: a miss is not a win, a dead setup
is not a loss, and SL beats TP inside one bar.
"""
import pandas as pd
import pytest
from types import SimpleNamespace

from bot.lifecycle import _entry_events
from strategy.order_blocks import OBDirection
from strategy.setup_identity import SetupState

CISD = "2026-01-01T00:00:00"


def _m15(rows):
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close"])
    df["time"] = pd.to_datetime(df["time"])
    return df


def _sig(direction=OBDirection.BULLISH, entry=1.00, sl=0.99, tp=1.05):
    return SimpleNamespace(direction=direction, entry_price=entry, sl_price=sl,
                           tp_price=tp, cisd=SimpleNamespace(cisd_bar_time=CISD))


def _states(events):
    return [s for s, *_ in events]


def test_bull_fill_on_low_touch():
    m = _m15([(CISD, 1, 1.01, 0.995, 1.0), ("2026-01-01T00:15:00", 1, 1.01, 0.999, 1.005)])
    assert SetupState.ENTRY_TRIGGERED in _states(_entry_events(_sig(), m, None))


def test_bear_fill_on_high_touch():
    m = _m15([(CISD, 1, 1.01, 0.99, 1.0), ("2026-01-01T00:15:00", 1, 1.001, 0.99, 0.995)])
    ev = _entry_events(_sig(direction=OBDirection.BEARISH), m, None)
    assert SetupState.ENTRY_TRIGGERED in _states(ev)


def test_tp_before_fill_is_miss_not_target():
    # price rockets to TP without ever touching entry
    m = _m15([(CISD, 1, 1.01, 0.99, 1.0), ("2026-01-01T00:15:00", 1, 1.06, 1.01, 1.05)])
    ev = _entry_events(_sig(), m, None)
    st = _states(ev)
    assert SetupState.INVALIDATED in st
    assert SetupState.TARGET_HIT not in st
    assert SetupState.ENTRY_TRIGGERED not in st


def test_invalidation_before_fill_is_dead():
    m = _m15([(CISD, 1, 1.01, 0.99, 1.0), ("2026-01-01T00:15:00", 1, 1.0, 0.98, 0.985)])
    inv = pd.Timestamp("2026-01-01T00:10:00")
    ev = _entry_events(_sig(), m, inv)
    st = _states(ev)
    assert SetupState.INVALIDATED in st
    assert SetupState.ENTRY_TRIGGERED not in st


def test_sl_checked_before_tp_same_bar():
    # one bar spans both SL and TP -> must be a LOSS, conservatively
    m = _m15([(CISD, 1, 1.01, 0.995, 1.0),
              ("2026-01-01T00:15:00", 1, 1.06, 0.985, 1.0)])
    ev = _entry_events(_sig(), m, None)
    st = _states(ev)
    assert SetupState.STOP_LOSS_HIT in st
    assert SetupState.TARGET_HIT not in st


def test_halfway_fires_once():
    m = _m15([(CISD, 1, 1.01, 0.995, 1.0),
              ("2026-01-01T00:15:00", 1, 1.03, 0.999, 1.02),
              ("2026-01-01T00:30:00", 1, 1.04, 1.02, 1.03),
              ("2026-01-01T00:45:00", 1, 1.05, 1.03, 1.04)])
    ev = _entry_events(_sig(), m, None)
    assert _states(ev).count(SetupState.TARGET_50_PERCENT) == 1


def test_no_touch_no_events():
    # bull fills on low<=entry, so a no-fill bull needs lows ABOVE entry
    # and highs BELOW tp.
    m = _m15([(CISD, 1, 1.010, 1.002, 1.006), ("2026-01-01T00:15:00", 1, 1.012, 1.003, 1.008)])
    assert _entry_events(_sig(), m, None) == []