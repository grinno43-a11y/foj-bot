from strategy.fractal_structure import StructureState
from strategy.order_blocks import OBDirection
from strategy.pipeline import _regime_allows, _structural_direction_allows


def test_opposite_direction_is_blocked_until_drd_confirms_reversal():
    assert not _structural_direction_allows(StructureState.BULLISH, OBDirection.BEARISH, 'NONE')
    assert not _structural_direction_allows(StructureState.BULLISH, OBDirection.BEARISH, 'BULLISH')
    assert _structural_direction_allows(StructureState.BULLISH, OBDirection.BEARISH, 'BEARISH')


def test_same_direction_and_ranging_state_are_not_blocked_by_reversal_gate():
    assert _structural_direction_allows(StructureState.BULLISH, OBDirection.BULLISH, 'NONE')
    assert _structural_direction_allows(StructureState.RANGING, OBDirection.BEARISH, 'NONE')


def test_unknown_structure_does_not_pass_enabled_regime_filter():
    assert _regime_allows(None, OBDirection.BULLISH, 'none')
    assert not _regime_allows(None, OBDirection.BULLISH, 'direction_match')
    assert not _regime_allows(None, OBDirection.BULLISH, 'no_ranging')
