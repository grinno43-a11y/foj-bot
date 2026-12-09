"""Inspect current MT5 candle timestamps for the FOJ feed.

MT5's Python API returns bar times in UTC. This diagnostic does not apply any
server offset; it displays the actual UTC opens supplied by the logged-in
terminal so the operator can verify cross-timeframe session alignment.
Run from the project root: python tools/verify_mt5_timeframes.py [SYMBOL]
"""
from __future__ import annotations

import sys
import pandas as pd

from data.market_data import initialize_data, shutdown_data, get_candles
import strategy.config as cfg


def main() -> int:
    symbol = (sys.argv[1] if len(sys.argv) > 1 else
              (cfg.ALL_PAIRS[0] if cfg.ALL_PAIRS else "EURUSD")).upper()
    initialize_data()
    try:
        print(f"MT5 UTC timestamp inspection | symbol={symbol}")
        now = pd.Timestamp.now(tz="UTC")
        print(f"Local UTC now: {now.isoformat()}")
        for timeframe, count in (("H4", 8), ("H1", 12), ("M15", 16)):
            frame = get_candles(symbol, timeframe, count=count)
            if frame.empty:
                print(f"{timeframe}: NO DATA")
                continue
            stamps = pd.to_datetime(frame["time"], utc=True)
            print(f"\n{timeframe} returned bar opens (UTC):")
            for stamp in stamps.tail(8):
                print("  ", stamp.isoformat())
            diffs = stamps.diff().dropna()
            if not diffs.empty:
                print("  Common spacing:", diffs.mode().iloc[0])
        print("\nNo offset has been applied. Compare the printed opens across frames;")
        print("do not shift raw MT5 epoch timestamps to match the broker clock shown in the terminal.")
        return 0
    finally:
        shutdown_data()


if __name__ == "__main__":
    raise SystemExit(main())
