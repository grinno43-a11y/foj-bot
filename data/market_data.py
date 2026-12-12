"""data/market_data.py

PURE ONLINE, MT5 ONLY. No cache, no offline mode, no other provider.
"""
from __future__ import annotations

import time
import logging
from datetime import datetime

import pandas as pd

import strategy.config as cfg
from data.providers.base import DataProvider

logger = logging.getLogger(__name__)

_FETCH_ATTEMPTS = 3
_RETRY_SLEEP = 1.0
_RECOVERY_DELAYS = (0.0, 1.0, 2.0)

_TIMEFRAME_DELTA = {
    "M1": pd.Timedelta(minutes=1), "M5": pd.Timedelta(minutes=5),
    "M15": pd.Timedelta(minutes=15), "M30": pd.Timedelta(minutes=30),
    "H1": pd.Timedelta(hours=1), "H4": pd.Timedelta(hours=4),
    "D1": pd.Timedelta(days=1), "W1": pd.Timedelta(days=7),
}


def _closed_candles(df: pd.DataFrame, timeframe: str, *, now=None) -> pd.DataFrame:
    """Keep only bars whose OPEN + timeframe duration is <= UTC now.

    get_candles deliberately returns raw provider bars: the nearest-OB and
    /regime diagnostics keep their own last-row handling (pinned by VPS
    regression tests). Closed-bar enforcement lives at the consumers:
    lifecycle._fetch, fast_monitor, run_pipeline and the H4 diagnostic tools.
    """
    delta = _TIMEFRAME_DELTA.get(str(timeframe).upper())
    if delta is None:
        raise ValueError(f"Unsupported timeframe for closed-bar filtering: {timeframe}")
    if df is None or df.empty:
        return df
    if "time" not in df.columns:
        raise ValueError("Candle DataFrame is missing the time column")
    work = df.copy()
    opens = pd.to_datetime(work["time"], utc=True)
    current = pd.Timestamp.now(tz="UTC") if now is None else pd.to_datetime(now, utc=True)
    return work.loc[(opens + delta <= current).to_numpy()].reset_index(drop=True)


_provider: DataProvider | None = None


def _make_provider() -> DataProvider:
    p = str(cfg.DATA_PROVIDER).lower().strip()
    if p != "mt5":
        raise ValueError(
            f"DATA_PROVIDER={cfg.DATA_PROVIDER!r} is not supported. "
            "MT5 is the only provider; Dukascopy and TwelveData were removed. "
            "Set FOJ_DATA_PROVIDER=mt5."
        )
    from data.providers.mt5_provider import MT5Provider
    return MT5Provider()


def _get() -> DataProvider:
    global _provider
    if _provider is None:
        _provider = _make_provider()
        _provider.initialize()
    return _provider


def initialize_data() -> None:
    _get()


def _provider_health_ok(provider=None) -> bool:
    provider = provider or _provider
    check = getattr(provider, "health_check", None) if provider is not None else None
    return bool(check()) if callable(check) else True


def health_check() -> bool:
    """Check the live provider and perform a bounded shutdown/reinitialize on disconnect."""
    try:
        if _provider is not None and not _provider_health_ok(_provider):
            _recover_data_provider()
        return _provider_health_ok(_get())
    except Exception as exc:
        logger.warning("MT5 health check failed: %s: %s", type(exc).__name__, exc)
        return False


def _recover_data_provider() -> None:
    """Tear down and reinitialize the provider with bounded backoff."""
    last_error = None
    for delay in _RECOVERY_DELAYS:
        if delay:
            time.sleep(delay)
        try:
            shutdown_data()
            initialize_data()
            if _provider_health_ok(_provider):
                logger.warning("Market-data provider recovered successfully.")
                return
            last_error = RuntimeError("provider remains disconnected after initialization")
        except Exception as exc:
            last_error = exc
            logger.warning("Market-data recovery attempt failed: %s: %s",
                           type(exc).__name__, exc)
    raise RuntimeError(f"Market-data provider recovery failed: {last_error}")


def _is_terminal_error(exc: Exception) -> bool:
    message = f"{type(exc).__name__}: {exc}".lower()
    return any(token in message for token in (
        "ipc", "terminal", "bridge unavailable", "connection reset",
        "connection aborted", "broken pipe", "eoferror", "not connected",
        "(-10004", "(-10005", "(-10006", "(-10007",
    ))


def shutdown_data() -> None:
    global _provider
    if _provider is not None:
        _provider.shutdown()
        _provider = None


def resolve_symbol(symbol: str) -> str:
    return _get().resolve_symbol(symbol)


def offline_mode() -> bool:
    """Cache/offline is retired. Always online."""
    return False


def get_candles(symbol: str, timeframe: str, count: int = 1000,
                start_date: datetime = None, end_date: datetime = None,
                include_forming: bool = False) -> pd.DataFrame:
    """Live fetch from MT5. start/end -> copy_rates_range, else last `count`."""
    last_err: Exception | None = None
    for attempt in range(1, _FETCH_ATTEMPTS + 1):
        try:
            if _provider is not None:
                if not _provider_health_ok(_provider):
                    _recover_data_provider()
            provider = _get()
            if not _provider_health_ok(provider):
                _recover_data_provider()
            provider = _get()
            df = provider.get_candles(symbol, timeframe, count,
                                      start_date=start_date, end_date=end_date)
        except Exception as exc:
            last_err = exc
            df = None
            if _is_terminal_error(exc) or "disconnected" in str(exc).lower():
                try:
                    logger.warning("%s %s: terminal/IPC fault; attempting provider recovery.",
                                   symbol, timeframe)
                    _recover_data_provider()
                except Exception as recovery_error:
                    last_err = recovery_error

        if df is not None and len(df) > 0:
            return df

        if attempt < _FETCH_ATTEMPTS:
            logger.warning(
                "%s %s: empty/failed on attempt %s (%s). Retrying.",
                symbol, timeframe, attempt, last_err,
            )
            time.sleep(_RETRY_SLEEP)

    if last_err is not None:
        raise RuntimeError(
            f"No data for {symbol} {timeframe} after {_FETCH_ATTEMPTS} attempts: {last_err}"
        )
    raise RuntimeError(
        f"No data for {symbol} {timeframe} after {_FETCH_ATTEMPTS} attempts "
        "(empty response — open the symbol chart in MT5 once, then retry)."
    )


def latest_price(symbol: str, timeframe: str = "M15") -> dict:
    df = get_candles(symbol, timeframe, count=5)
    if df is None or df.empty:
        return {"symbol": symbol.upper(), "price": None, "time": None}
    last = df.iloc[-1]
    return {"symbol": symbol.upper(), "price": float(last["close"]),
            "time": pd.to_datetime(last["time"])}


def get_current_tick(symbol: str) -> dict:
    """Fetch a live MT5 tick directly; this path does not request candles or scan."""
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            if _provider is not None and not _provider_health_ok(_provider):
                _recover_data_provider()
            provider = _get()
            if not _provider_health_ok(provider):
                _recover_data_provider()
            provider = _get()
            getter = getattr(provider, "get_tick", None)
            if not callable(getter):
                raise RuntimeError("Configured MT5 provider does not expose live tick retrieval")
            return getter(symbol)
        except Exception as exc:
            last_err = exc
            if _is_terminal_error(exc) or "disconnected" in str(exc).lower():
                try:
                    _recover_data_provider()
                except Exception as recovery_error:
                    last_err = recovery_error
            if attempt == 0:
                time.sleep(0.25)
    raise RuntimeError(f"Live MT5 tick unavailable for {symbol}: {last_err}") from last_err


def cache_status(symbol: str, timeframe: str) -> dict:
    return {"exists": False, "fresh": False, "last_bar": None,
            "first_bar": None, "bars": 0, "online": True}


def initialize_mt5() -> None:
    initialize_data()


def shutdown_mt5() -> None:
    shutdown_data()