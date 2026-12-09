"""tools/mt5_bridge_server.py

Serves MetaTrader5 over loopback so a Linux process can use it without
the Windows-only C extension.

RUNS IN:
  Windows dev PC : native Python (real MT5 terminal)
  Ubuntu VM      : Windows Python inside the Wine prefix

WIRE FORMAT
-----------
Rates cross as plain lists of tuples, never numpy objects. The client
rebuilds the structured array, so pd.DataFrame(rates) yields the same
named columns as native MT5. No numpy version coupling across the wire.

Datetimes cross as integer epoch seconds for the same reason: RPyC brine
does not reliably carry datetime objects.

shutdown() IS DELIBERATELY A NO-OP. The terminal is shared infrastructure;
one client disconnecting must not kill it for the others.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone

import rpyc
from rpyc.utils.server import ThreadedServer

import MetaTrader5 as mt5

_SYM_FIELDS = (
    "name", "description", "path", "basis",
    "currency_base", "currency_profit", "currency_margin",
    "digits", "point", "trade_mode", "trade_calc_mode",
    "volume_min", "volume_max", "volume_step",
    "spread", "visible", "select", "custom",
)


def _rows(rates):
    if rates is None:
        return None
    return [tuple(r) for r in rates.tolist()]


def _sym(s):
    return {f: getattr(s, f, None) for f in _SYM_FIELDS}


def _dt(epoch):
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).replace(tzinfo=None)


class MT5Service(rpyc.Service):
    ALIASES = ["MT5"]

    def exposed_initialize(self, *args, **kwargs):
        return bool(mt5.initialize(*args, **kwargs))

    def exposed_shutdown(self):
        # Intentionally does NOT call mt5.shutdown(). Shared terminal.
        return True

    def exposed_last_error(self):
        return tuple(mt5.last_error())

    def exposed_version(self):
        v = mt5.version()
        return None if v is None else tuple(v)

    def exposed_terminal_info(self):
        t = mt5.terminal_info()
        return None if t is None else dict(t._asdict())

    def exposed_account_info(self):
        a = mt5.account_info()
        return None if a is None else dict(a._asdict())

    def exposed_symbols_get(self, group=None):
        infos = mt5.symbols_get(group) if group else mt5.symbols_get()
        if infos is None:
            return None
        # Projected to plain dicts server-side. Returning netrefs would
        # cost one round-trip per attribute across ~400 symbols.
        return [_sym(s) for s in infos]

    def exposed_symbol_info(self, name):
        s = mt5.symbol_info(name)
        return None if s is None else _sym(s)

    def exposed_symbol_select(self, name, enable=True):
        return bool(mt5.symbol_select(name, enable))

    def exposed_symbol_info_tick(self, name):
        t = mt5.symbol_info_tick(name)
        return None if t is None else dict(t._asdict())

    def exposed_copy_rates_from_pos(self, symbol, timeframe, start_pos, count):
        return _rows(mt5.copy_rates_from_pos(symbol, int(timeframe),
                                             int(start_pos), int(count)))

    def exposed_copy_rates_from(self, symbol, timeframe, date_from_epoch, count):
        return _rows(mt5.copy_rates_from(symbol, int(timeframe),
                                         _dt(date_from_epoch), int(count)))

    def exposed_copy_rates_range(self, symbol, timeframe, from_epoch, to_epoch):
        return _rows(mt5.copy_rates_range(symbol, int(timeframe),
                                          _dt(from_epoch), _dt(to_epoch)))

    def exposed_timeframes(self):
        return {k: getattr(mt5, k) for k in dir(mt5) if k.startswith("TIMEFRAME_")}

    def exposed_trade_modes(self):
        return {k: getattr(mt5, k) for k in dir(mt5) if k.startswith("SYMBOL_TRADE_MODE_")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8001)
    args = ap.parse_args()

    if not mt5.initialize():
        raise SystemExit(f"MT5 initialize failed: {mt5.last_error()}")
    print(f"MT5 ready: {mt5.terminal_info().name}", flush=True)
    print(f"serving on {args.host}:{args.port}", flush=True)

    srv = ThreadedServer(MT5Service, hostname=args.host, port=args.port,
                         protocol_config={"allow_all_attrs": True,
                                          "allow_public_attrs": True})
    try:
        srv.start()
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()