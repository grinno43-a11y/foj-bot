"""data/providers/mt5_bridge.py

Remote MetaTrader5 over RPyC. Drop-in replacement for `import MetaTrader5`
on platforms with no C extension (Linux).

WHY THE STRUCTURED ARRAY MATTERS
--------------------------------
mt5_provider does pd.DataFrame(rates) and then reads df["time"], df["close"].
A plain list of tuples would give integer column names 0..7 and break every
caller. This rebuilds MT5's exact rates dtype, so the DataFrame is identical
to native. That is what makes it a true drop-in rather than a rewrite.

symbols_get returns attribute-access objects because symbol_catalog reads
s.name / s.description / s.trade_mode.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import rpyc

_HOST = os.getenv("MT5_BRIDGE_HOST", "127.0.0.1")
_PORT = int(os.getenv("MT5_BRIDGE_PORT", "8001"))
_TIMEOUT = int(os.getenv("MT5_BRIDGE_TIMEOUT", "120"))

RATE_DTYPE = np.dtype([
    ("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"),
    ("close", "<f8"), ("tick_volume", "<u8"), ("spread", "<i4"),
    ("real_volume", "<u8"),
])

TIMEFRAME_M1 = 1;   TIMEFRAME_M2 = 2;   TIMEFRAME_M3 = 3
TIMEFRAME_M4 = 4;   TIMEFRAME_M5 = 5;   TIMEFRAME_M6 = 6
TIMEFRAME_M10 = 10; TIMEFRAME_M12 = 12; TIMEFRAME_M15 = 15
TIMEFRAME_M20 = 20; TIMEFRAME_M30 = 30
TIMEFRAME_H1 = 16385; TIMEFRAME_H2 = 16386; TIMEFRAME_H3 = 16387
TIMEFRAME_H4 = 16388; TIMEFRAME_H6 = 16390; TIMEFRAME_H8 = 16392
TIMEFRAME_H12 = 16396
TIMEFRAME_D1 = 16408; TIMEFRAME_W1 = 32769; TIMEFRAME_MN1 = 49153

SYMBOL_TRADE_MODE_DISABLED = 0
SYMBOL_TRADE_MODE_LONGONLY = 1
SYMBOL_TRADE_MODE_SHORTONLY = 2
SYMBOL_TRADE_MODE_CLOSEONLY = 3
SYMBOL_TRADE_MODE_FULL = 4

_lock = threading.RLock()
_conn = None
_last_error = (0, "ok")


def _connect():
    return rpyc.connect(_HOST, _PORT, config={
        "allow_all_attrs": True,
        "allow_public_attrs": True,
        "sync_request_timeout": _TIMEOUT,
    })


def _root():
    global _conn
    with _lock:
        if _conn is None:
            _conn = _connect()
        else:
            try:
                _conn.ping()
            except Exception:
                try:
                    _conn.close()
                except Exception:
                    pass
                _conn = _connect()
        return _conn.root


def _call(name, *args):
    """One transparent reconnect. A bridge restart must not kill a scan."""
    global _conn, _last_error
    for attempt in (0, 1):
        try:
            return getattr(_root(), name)(*args)
        except (EOFError, ConnectionError, OSError, AttributeError) as exc:
            with _lock:
                try:
                    if _conn is not None:
                        _conn.close()
                except Exception:
                    pass
                _conn = None
            if attempt:
                _last_error = (-1, f"bridge unavailable: {type(exc).__name__}: {exc}")
                raise
    return None


def _epoch(dt):
    if isinstance(dt, (int, float)):
        return int(dt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _array(rows):
    if rows is None:
        return None
    if len(rows) == 0:
        return np.empty(0, dtype=RATE_DTYPE)
    return np.array([tuple(r) for r in rows], dtype=RATE_DTYPE)


# ---- API surface used by this project ----
def initialize(*args, **kwargs):
    try:
        return bool(_call("initialize"))
    except Exception:
        return False


def shutdown():
    """Close our connection only. Never shut down the shared terminal."""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None
    return True


def last_error():
    try:
        return tuple(_call("last_error"))
    except Exception:
        return _last_error


def version():
    return _call("version")


def terminal_info():
    d = _call("terminal_info")
    return None if d is None else SimpleNamespace(**dict(d))


def account_info():
    d = _call("account_info")
    return None if d is None else SimpleNamespace(**dict(d))


def symbols_get(group=None):
    rows = _call("symbols_get", group)
    if rows is None:
        return None
    return tuple(SimpleNamespace(**dict(r)) for r in rows)


def symbol_info(name):
    d = _call("symbol_info", name)
    return None if d is None else SimpleNamespace(**dict(d))


def symbol_select(name, enable=True):
    return bool(_call("symbol_select", name, enable))


def symbol_info_tick(name):
    d = _call("symbol_info_tick", name)
    return None if d is None else SimpleNamespace(**dict(d))


def copy_rates_from_pos(symbol, timeframe, start_pos, count):
    return _array(_call("copy_rates_from_pos", symbol, int(timeframe),
                        int(start_pos), int(count)))


def copy_rates_from(symbol, timeframe, date_from, count):
    return _array(_call("copy_rates_from", symbol, int(timeframe),
                        _epoch(date_from), int(count)))


def copy_rates_range(symbol, timeframe, date_from, date_to):
    return _array(_call("copy_rates_range", symbol, int(timeframe),
                        _epoch(date_from), _epoch(date_to)))