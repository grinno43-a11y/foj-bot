import pandas as pd
from data.market_data import _closed_candles


def test_closed_candle_filter_keeps_only_fully_closed_bars():
    df = pd.DataFrame({
        'time': pd.to_datetime([
            '2026-01-01 00:00:00',
            '2026-01-01 04:00:00',
            '2026-01-01 08:00:00',
        ]),
        'close': [1, 2, 3],
    })
    result = _closed_candles(df, 'H4', now='2026-01-01 09:00:00+00:00')
    assert result['close'].tolist() == [1, 2]


def test_closed_candle_filter_rejects_unknown_timeframe():
    try:
        _closed_candles(pd.DataFrame({'time': []}), 'Q1')
    except ValueError:
        return
    raise AssertionError('unknown timeframe should be rejected')
