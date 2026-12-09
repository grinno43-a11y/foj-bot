"""Causal timing helpers shared by live lifecycle and backtesting."""
from __future__ import annotations

from typing import Any
import pandas as pd

from strategy.config import M15_BAR_MINUTES


def cisd_confirmation_time(cisd_bar_open_time: Any) -> pd.Timestamp:
    """A CISD is only known when its 15-minute candle closes."""
    return pd.to_datetime(cisd_bar_open_time) + pd.Timedelta(minutes=M15_BAR_MINUTES)


def entry_monitoring_bars(m15_df: pd.DataFrame, cisd_bar_open_time: Any) -> pd.DataFrame:
    """Return only bars whose OPEN is at/after the CISD candle's close.

    MT5 bars are labelled by OPEN time. If a CISD candle opens at 10:00, it
    closes at 10:15; the 10:00 candle must never be counted for entry fills.
    The 10:15 candle is the first eligible candle.
    """
    if m15_df is None or m15_df.empty or "time" not in m15_df.columns:
        return m15_df.iloc[0:0].copy() if m15_df is not None else pd.DataFrame()
    eligible_at = cisd_confirmation_time(cisd_bar_open_time)
    times = pd.to_datetime(m15_df["time"])
    return m15_df.loc[times >= eligible_at].copy().reset_index(drop=True)
