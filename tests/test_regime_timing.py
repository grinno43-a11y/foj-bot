import pandas as pd

from strategy.pipeline import _state_at, _h1_mitigation_confirmed_at, _structural_direction_allows, _regime_allows
from strategy.fractal_structure import StructureState
from strategy.order_blocks import OrderBlock, OBDirection


def _ob():
    return OrderBlock(
        direction=OBDirection.BULLISH, index=0,
        time=pd.Timestamp('2026-01-01 00:00:00'), high=1.105,
        low=1.100, poi_type='OB', departure_index=1,
        departure_time=pd.Timestamp('2026-01-01 04:00:00'),
    )


def test_h4_state_not_available_until_candle_close():
    h4 = pd.DataFrame({'time': pd.to_datetime([
        '2026-01-01 00:00:00', '2026-01-01 04:00:00'
    ])})
    states = [StructureState.BULLISH, StructureState.BEARISH]
    assert _state_at(states, h4, '2026-01-01 03:59:59+00:00') is None
    assert _state_at(states, h4, '2026-01-01 04:00:00+00:00') == StructureState.BULLISH
    assert _state_at(states, h4, '2026-01-01 07:59:59+00:00') == StructureState.BULLISH
    assert _state_at(states, h4, '2026-01-01 08:00:00+00:00') == StructureState.BEARISH


def test_h1_mitigation_starts_after_h4_departure_close_and_confirms_at_h1_close():
    ob = _ob()
    h1 = pd.DataFrame({
        'time': pd.to_datetime([
            '2026-01-01 07:00:00',  # before departure candle close: ignored
            '2026-01-01 08:00:00',  # first eligible touch
            '2026-01-01 09:00:00',
        ]),
        'low': [1.102, 1.104, 1.101],
        'high': [1.106, 1.108, 1.107],
    })
    assert _h1_mitigation_confirmed_at(ob, h1) == pd.Timestamp('2026-01-01 09:00:00')


def test_h1_mitigation_waits_when_no_touch_exists():
    ob = _ob()
    h1 = pd.DataFrame({
        'time': pd.to_datetime(['2026-01-01 08:00:00']),
        'low': [1.110], 'high': [1.115],
    })
    assert _h1_mitigation_confirmed_at(ob, h1) is None


def test_opposite_structural_direction_requires_matching_drd_confirmation():
    assert not _structural_direction_allows(
        StructureState.BULLISH, OBDirection.BEARISH, "NONE"
    )
    assert not _structural_direction_allows(
        StructureState.BULLISH, OBDirection.BEARISH, "BULLISH"
    )
    assert _structural_direction_allows(
        StructureState.BULLISH, OBDirection.BEARISH, "BEARISH"
    )
    assert _structural_direction_allows(
        StructureState.BULLISH, OBDirection.BULLISH, "NONE"
    )
    assert _structural_direction_allows(
        StructureState.RANGING, OBDirection.BEARISH, "NONE"
    )


def test_unknown_regime_does_not_silently_pass_enabled_filter():
    assert _regime_allows(None, OBDirection.BULLISH, "none")
    assert not _regime_allows(None, OBDirection.BULLISH, "direction_match")
    assert not _regime_allows(None, OBDirection.BULLISH, "no_ranging")
