"""tools/check_symbols.py

MT5 symbol audit + live probe. Replaces the Dukascopy attribute audit.

    python tools/check_symbols.py --probe-all
    python tools/check_symbols.py --probe NAS100
    python tools/check_symbols.py --list indices
"""
from __future__ import annotations

import sys
import argparse
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from strategy.config import ALL_PAIRS
import data.symbol_catalog as catalog
from data.market_data import initialize_data, shutdown_data, get_candles, resolve_symbol


def _now() -> pd.Timestamp:
    return pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0))


def _probe(symbol: str) -> tuple[bool, str]:
    end = _now().normalize()
    start = end - pd.Timedelta(days=7)
    try:
        df = get_candles(symbol, "H4", 60, start_date=start, end_date=end)
        if df is None or df.empty:
            return False, "0 bars returned"
        last = df.iloc[-1]
        return True, (f"{len(df)} bars | last {last['time']} | "
                      f"C={float(last['close']):.5f}")
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:150]}"


def main() -> int:
    ap = argparse.ArgumentParser(description="MT5 symbol audit / probe.")
    ap.add_argument("--probe", type=str, default=None)
    ap.add_argument("--probe-all", action="store_true")
    ap.add_argument("--list", type=str, default=None,
                    help="Browse a category: " + ", ".join(catalog.CATEGORIES))
    ap.add_argument("--limit", type=int, default=60)
    args = ap.parse_args()

    initialize_data()
    try:
        print("=" * 88)
        print(f"MT5 UNIVERSE: {catalog.total_instruments()} tradeable symbols")
        print("=" * 88)

        if args.list:
            rows = catalog.browse(args.list, args.limit)
            print(f"\n{args.list.upper()} ({len(rows)} shown)")
            for r in rows:
                print(f"  {r['symbol']:<12} -> {r['instrument']}")
            return 0

        print(f"\n{'Watchlist':<10}{'Broker symbol':<18}{'Category':<10}Verdict")
        print("-" * 88)
        for sym in ALL_PAIRS:
            try:
                broker = resolve_symbol(sym)
                cat = catalog.category_of(broker)
                print(f"{sym:<10}{broker:<18}{cat:<10}RESOLVED")
            except Exception as exc:
                print(f"{sym:<10}{'-':<18}{'-':<10}UNRESOLVED ({type(exc).__name__})")

        if args.probe:
            ok, detail = _probe(args.probe.upper())
            print(f"\nPROBE {args.probe.upper()}: {'OK' if ok else 'FAILED'} — {detail}")

        if args.probe_all:
            print("\n" + "=" * 88)
            print("PROBE ALL — 7 days of H4 per symbol")
            print("=" * 88)
            ok_n = fail_n = 0
            for sym in ALL_PAIRS:
                ok, detail = _probe(sym)
                if ok:
                    ok_n += 1
                    print(f"  OK   {sym:<10} {detail}")
                else:
                    fail_n += 1
                    print(f"  FAIL {sym:<10} {detail}")
            print("-" * 88)
            print(f"OK={ok_n}  FAILED={fail_n}  of {len(ALL_PAIRS)}")
    finally:
        shutdown_data()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())