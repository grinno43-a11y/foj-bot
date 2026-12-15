"""data/providers/mt5_provider.py

MT5 provider with broker-name resolution.

TIMEZONE NOTE:
MetaTrader's Python API documents that bar timestamps returned by the
terminal are UTC. Converting epoch seconds with pd.to_datetime(unit="s")
therefore yields naive UTC timestamps. Do NOT add the broker's displayed
server-clock offset to these returned epochs. Broker-specific H4 session
boundaries may still be anchored differently; inspect actual H4/H1/M15 opens
with tools/verify_mt5_timeframes.py. All strategy frames must retain the same
UTC convention for cross-timeframe comparisons.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging

import pandas as pd
import time

logger = logging.getLogger(__name__)
try:
    import MetaTrader5 as mt5          # native Windows
except ImportError:
    from data.providers import mt5_bridge as mt5   # Linux via RPyC


from data.providers.base import DataProvider
from strategy.config import MT5_SUFFIX

_TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1, "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15, "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1, "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1, "W1": mt5.TIMEFRAME_W1,
    "MN1": mt5.TIMEFRAME_MN1,
}

# Canonical -> ordered broker-name candidates. First tradeable hit wins.
_ALIASES: dict[str, tuple[str, ...]] = {
    "NAS100": ("USATECH.IDX", "NAS100", "USTEC", "US100", "NDX"),
    "SP500":  ("USA500.IDX", "SP500", "US500", "SPX500", "SPX"),
    "US30":   ("USA30.IDX", "US30", "DJ30", "DOW"),
    "GER40":  ("DEU.IDX", "GER40", "GER30", "DE40", "DAX"),
    "GER30":  ("DEU.IDX", "GER30", "GER40"),
    "UK100":  ("GBR.IDX", "UK100", "FTSE", "GB100"),
    "JP225":  ("JPN.IDX", "JP225", "JPN225", "NIKKEI"),
    "FRA40":  ("FRA.IDX", "FRA40", "CAC40"),
    "EU50":   ("EUS.IDX", "EU50", "STOXX50"),
    "AUS200": ("AUS.IDX", "AUS200"),
    "XAUUSD": ("XAUUSD", "GOLD"),
    "XAGUSD": ("XAGUSD", "SILVER"),
    "BTCUSD": ("BTCUSD", "BITCOIN"),
    "ETHUSD": ("ETHUSD", "ETHEREUM"),
    "USOIL":  ("LIGHT.CMD", "USOIL", "WTI", "CRUDE", "LIGHT"),
    "UKOIL":  ("BRENT.CMD", "UKOIL", "BRENT"),
    "NATGAS": ("NATGAS.CMD", "NATGAS", "GAS"),
}

# Order matters: empty suffix first (Dukascopy/standard), then configured MT5_SUFFIX, then common variants.
# MT5_SUFFIX is injected at runtime in resolve_symbol() if set.
_SUFFIXES = ("", "m", ".m", "pro", ".pro", "i", ".i", "c", ".c", "raw", ".raw", "ecn", ".ecn", "vip", ".vip")


class MT5Provider(DataProvider):
    def __init__(self):
        self._initialized = False
        self._symbol_cache: dict[str, str] = {}
        self.last_health: dict[str, object] = {"connected": False, "trade_allowed": False}

    def health_check(self) -> bool:
        """Check terminal connectivity without assuming the cached init flag is valid."""
        try:
            info = mt5.terminal_info()
            connected = bool(info is not None and getattr(info, "connected", False))
            trade_allowed = bool(info is not None and getattr(info, "trade_allowed", False))
            self.last_health = {
                "connected": connected,
                "trade_allowed": trade_allowed,
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            return connected
        except Exception:
            logger.exception("MT5 health check failed")
            self.last_health = {"connected": False, "trade_allowed": False}
            return False

    def initialize(self) -> None:
        if self._initialized and self.health_check():
            return
        if self._initialized:
            self.shutdown()
        last_error = None
        for attempt, delay in enumerate((0.0, 1.0, 2.0), start=1):
            if delay:
                time.sleep(delay)
            try:
                if mt5.initialize() and self.health_check():
                    self._initialized = True
                    return
                last_error = mt5.last_error()
            except Exception:
                logger.exception("MT5 initialization attempt failed")
                last_error = "initialization exception"
            self._initialized = False
        raise RuntimeError(f"MT5 initialization/recovery failed after 3 attempts: {last_error}")

    def shutdown(self) -> None:
        if self._initialized:
            mt5.shutdown()
            self._initialized = False

    @staticmethod
    def _tradeable(name: str) -> bool:
        info = mt5.symbol_info(name)
        return info is not None and info.trade_mode != mt5.SYMBOL_TRADE_MODE_DISABLED

    def resolve_symbol(self, symbol: str) -> str:
        base = str(symbol or "").upper().replace("/", "").replace("-", "").strip()
        if not base:
            raise ValueError("Empty symbol")
        if base in self._symbol_cache:
            return self._symbol_cache[base]

        self.initialize()

        candidates: list[str] = []
        for alias in _ALIASES.get(base, ()):
            candidates.extend(f"{alias}{sfx}" for sfx in _SUFFIXES)
        candidates.extend(f"{base}{sfx}" for sfx in _SUFFIXES)
        if MT5_SUFFIX:
            candidates.insert(0, f"{base}{MT5_SUFFIX}")

        for name in candidates:
            if self._tradeable(name):
                self._symbol_cache[base] = name
                return name

        # Last resort: substring scan over the broker's list.
        for s in (mt5.symbols_get() or []):
            if base in s.name.upper() and self._tradeable(s.name):
                self._symbol_cache[base] = s.name
                return s.name

        raise RuntimeError(f"Symbol {symbol} not found in MT5")

    def get_candles(self, symbol: str, timeframe: str, count: int = 500,
                    start_date: datetime | pd.Timestamp | None = None,
                    end_date: datetime | pd.Timestamp | None = None) -> pd.DataFrame:
        self.initialize()
        if not self.health_check():
            self.shutdown()
            self.initialize()
        resolved = self.resolve_symbol(symbol)

        if not mt5.symbol_select(resolved, True):
            raise RuntimeError(f"Failed to select {resolved}: {mt5.last_error()}")
        if timeframe not in _TIMEFRAME_MAP:
            raise ValueError(f"Unsupported timeframe: {timeframe}")

        tf = _TIMEFRAME_MAP[timeframe]

        if (start_date is None) != (end_date is None):
            raise ValueError("start_date and end_date must be supplied together")

        if start_date is not None and end_date is not None:
            # MT5 bar epochs are UTC. Naive inputs are interpreted as UTC;
            # aware inputs are converted to UTC before removing tzinfo for MT5.
            s = pd.Timestamp(start_date)
            e = pd.Timestamp(end_date)
            s = s.tz_localize("UTC") if s.tzinfo is None else s.tz_convert("UTC")
            e = e.tz_localize("UTC") if e.tzinfo is None else e.tz_convert("UTC")
            if s >= e:
                raise ValueError("start_date must be earlier than end_date")
            s = s.tz_localize(None)
            e = e.tz_localize(None)
            rates = mt5.copy_rates_range(resolved, tf,
                                         s.to_pydatetime(), e.to_pydatetime())
        else:
            rates = mt5.copy_rates_from_pos(resolved, tf, 0, count)

        if rates is None or len(rates) == 0:
            raise RuntimeError(
                f"MT5 returned no data for {resolved} {timeframe}: {mt5.last_error()}"
            )

        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s")
        if "tick_volume" not in df.columns:
            df["tick_volume"] = 0
        return df[["time", "open", "high", "low", "close", "tick_volume"]].rename(
            columns={"tick_volume": "volume"}
        )

    def get_tick(self, symbol: str) -> dict:
        """Return the current MT5 tick; never substitute a candle close."""
        self.initialize()
        resolved = self.resolve_symbol(symbol)
        if not mt5.symbol_select(resolved, True):
            raise RuntimeError(f"Failed to select {resolved}: {mt5.last_error()}")
        tick = mt5.symbol_info_tick(resolved)
        if tick is None:
            raise RuntimeError(f"MT5 returned no current tick for {resolved}: {mt5.last_error()}")
        time_msc = getattr(tick, "time_msc", None)
        epoch = (float(time_msc) / 1000.0) if time_msc else float(getattr(tick, "time", 0) or 0)
        if epoch <= 0:
            raise RuntimeError(f"MT5 tick for {resolved} has no valid timestamp")
        stamp = datetime.fromtimestamp(epoch, tz=timezone.utc)
        return {
            "symbol": resolved,
            "bid": float(getattr(tick, "bid", 0.0) or 0.0),
            "ask": float(getattr(tick, "ask", 0.0) or 0.0),
            "last": float(getattr(tick, "last", 0.0) or 0.0),
            "volume": float(getattr(tick, "volume", 0.0) or 0.0),
            "time": stamp.isoformat(),
            "time_msc": int(time_msc) if time_msc else None,
        }
