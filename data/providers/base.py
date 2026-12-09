from __future__ import annotations

from abc import ABC, abstractmethod
import pandas as pd


class DataProvider(ABC):
    """
    Abstract data provider. Every implementation must:
      - Return DataFrames with columns: time, open, high, low, close, volume
      - Use UTC timestamps
      - Label each bar with its OPEN time (not close time)
      - Return bars in chronological order (oldest first)
    """

    @abstractmethod
    def initialize(self) -> None:
        """Open connections / validate API keys."""

    @abstractmethod
    def shutdown(self) -> None:
        """Cleanly close any connections."""

    @abstractmethod
    def resolve_symbol(self, symbol: str) -> str:
        """Map 'EURUSD' -> provider-specific ticker (e.g. 'EURUSD=X')."""

    @abstractmethod
    def get_candles(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        """
        Return the most recent `count` bars for `symbol` on `timeframe`.
        Timeframe is one of: M1, M5, M15, M30, H1, H4, D1, W1, MN1.
        """