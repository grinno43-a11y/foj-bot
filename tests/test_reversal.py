import pandas as pd
from strategy.reversal import detect_reversal_bias


def test_reversal_requires_sufficient_closed_daily_and_h4_history():
    d1 = pd.DataFrame({
        'time': pd.date_range('2026-01-01', periods=4, freq='D'),
        'open': [1]*4, 'high': [2]*4, 'low': [0]*4, 'close': [1]*4,
    })
    h4 = pd.DataFrame({
        'time': pd.date_range('2026-01-01', periods=10, freq='4h'),
        'open': [1]*10, 'high': [2]*10, 'low': [0]*10, 'close': [1]*10,
    })
    result = detect_reversal_bias(d1, h4, '2026-01-10T00:00:00Z')
    assert result.bias == 'NONE'


def test_reversal_does_not_mutate_input_frames():
    d1 = pd.DataFrame(columns=['time', 'open', 'high', 'low', 'close'])
    h4 = pd.DataFrame(columns=['time', 'open', 'high', 'low', 'close'])
    d1_before, h4_before = d1.copy(), h4.copy()
    assert detect_reversal_bias(d1, h4, '2026-01-10T00:00:00Z').bias == 'NONE'
    pd.testing.assert_frame_equal(d1, d1_before)
    pd.testing.assert_frame_equal(h4, h4_before)
