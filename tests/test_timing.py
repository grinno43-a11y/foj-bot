import pandas as pd

from strategy.timing import cisd_confirmation_time, entry_monitoring_bars


def test_cisd_is_actionable_only_after_m15_bar_close():
    bars = pd.DataFrame({
        "time": pd.to_datetime([
            "2026-12-03 10:00:00",
            "2026-12-03 10:15:00",
            "2026-12-03 10:30:00",
        ]),
        "open": [1.0, 1.0, 1.0],
        "high": [1.1, 1.1, 1.1],
        "low": [0.9, 0.9, 0.9],
        "close": [1.0, 1.0, 1.0],
    })
    assert cisd_confirmation_time("2026-12-03 10:00:00") == pd.Timestamp("2026-12-03 10:15:00")
    eligible = entry_monitoring_bars(bars, "2026-12-03 10:00:00")
    assert eligible["time"].tolist() == [
        pd.Timestamp("2026-12-03 10:15:00"),
        pd.Timestamp("2026-12-03 10:30:00"),
    ]


def test_empty_m15_frame_returns_empty_frame():
    bars = pd.DataFrame(columns=["time", "open", "high", "low", "close"])
    assert entry_monitoring_bars(bars, "2026-12-03 10:00:00").empty
