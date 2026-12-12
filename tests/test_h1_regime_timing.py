import pandas as pd
from types import SimpleNamespace
from strategy.pipeline import _h1_mitigation_confirmed_at, _state_at
from strategy.fractal_structure import StructureState


def test_h1_mitigation_uses_first_touch_after_departure_close():
    ob = SimpleNamespace(departure_time=pd.Timestamp('2026-01-01 00:00'), high=1.2, low=1.1)
    h1 = pd.DataFrame([
        {'time': pd.Timestamp('2026-01-01 03:00'), 'high': 1.15, 'low': 1.12},
        {'time': pd.Timestamp('2026-01-01 04:00'), 'high': 1.19, 'low': 1.15},
        {'time': pd.Timestamp('2026-01-01 05:00'), 'high': 1.21, 'low': 1.18},
    ])
    assert _h1_mitigation_confirmed_at(ob, h1) == pd.Timestamp('2026-01-01 05:00')


def test_h1_mitigation_waits_when_no_touch_after_departure():
    ob = SimpleNamespace(departure_time=pd.Timestamp('2026-01-01 00:00'), high=1.2, low=1.1)
    h1 = pd.DataFrame([{'time': pd.Timestamp('2026-01-01 04:00'), 'high': 1.09, 'low': 1.05}])
    assert _h1_mitigation_confirmed_at(ob, h1) is None


def test_h4_state_is_not_available_until_h4_candle_closes():
    h4 = pd.DataFrame({'time': [pd.Timestamp('2026-01-01 00:00'), pd.Timestamp('2026-01-01 04:00')]})
    states = [StructureState.BULLISH, StructureState.BEARISH]
    assert _state_at(states, h4, pd.Timestamp('2026-01-01 03:59')) is None
    assert _state_at(states, h4, pd.Timestamp('2026-01-01 04:00')) == StructureState.BULLISH
    assert _state_at(states, h4, pd.Timestamp('2026-01-01 08:00')) == StructureState.BEARISH
