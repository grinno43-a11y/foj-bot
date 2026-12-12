import pandas as pd
from strategy.fractal_structure import FractalStructure, StructureState


def test_fractal_structure_preserves_one_state_per_input_bar_and_warmup():
    df = pd.DataFrame({
        'time': pd.date_range('2026-01-01', periods=12, freq='4h'),
        'high': [1, 2, 3, 2, 1, 2, 3, 2, 1, 2, 3, 2],
        'low':  [0, 1, 2, 1, 0, 1, 2, 1, 0, 1, 2, 1],
        'close':[.5,1.5,2.5,1.5,.5,1.5,2.5,1.5,.5,1.5,2.5,1.5],
    })
    before = df.copy(deep=True)
    states, swings = FractalStructure(length=8).process(df)
    assert len(states) == len(df)
    assert all(s == StructureState.RANGING for s in states[:8])
    pd.testing.assert_frame_equal(df, before)
    assert isinstance(swings, list)


def test_fractal_structure_short_input_is_ranging_without_mutation():
    df = pd.DataFrame({
        'time': pd.date_range('2026-01-01', periods=4, freq='4h'),
        'high': [2, 3, 2, 1], 'low': [1, 2, 1, 0], 'close': [1.5, 2.5, 1.5, .5],
    })
    states, swings = FractalStructure(length=8).process(df)
    assert states == [StructureState.RANGING] * 4
    assert swings == []
