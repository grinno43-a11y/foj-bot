"""tools/engine_fingerprint.py

Deterministic fingerprint of the H4 OB set over a PINNED window.

WHY PINNED
----------
The old version fetched the most recent N bars, so the fingerprint drifted
every day as new bars arrived. It could only prove neutrality between two
runs on the SAME data window — useless as a regression guard across days.
Default window is fixed; pass --start/--end to pin a different one.

BASELINE RESET
--------------
The digest now includes source_lookback and the window is pinned, so these
hashes are a NEW baseline. They are NOT comparable to the rolling-window
hashes recorded in ADR-025 (EURUSD b4c8cab357c81b43 etc).

    python tools/engine_fingerprint.py --symbol EURUSD
    python tools/engine_fingerprint.py --symbol EURUSD --start 01-01-2026 --end 30-11-2026
"""
from __future__ import annotations

import sys
import hashlib
import argparse
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from data.market_data import initialize_data, shutdown_data, get_candles
from strategy.order_blocks import H4POIScanner

DEFAULT_START = "2026-01-01"
DEFAULT_END = "2026-11-30"


def _parse(s: str) -> pd.Timestamp:
    try:
        return pd.Timestamp(datetime.strptime(s, "%d-%m-%Y"))
    except ValueError:
        return pd.Timestamp(s)


def main() -> int:
    ap = argparse.ArgumentParser(description="Pinned-window H4 OB fingerprint.")
    ap.add_argument("--symbol", default="EURUSD")
    ap.add_argument("--start", default=DEFAULT_START)
    ap.add_argument("--end", default=DEFAULT_END)
    args = ap.parse_args()

    sym = args.symbol.upper()
    start, end = _parse(args.start), _parse(args.end)
    if start > end:
        start, end = end, start

    initialize_data()
    try:
        df = get_candles(sym, "H4", 200000,
                         start_date=start.to_pydatetime(),
                         end_date=end.to_pydatetime()).reset_index(drop=True)
    finally:
        shutdown_data()

    if df.empty:
        print("NO DATA — cannot fingerprint.")
        return 1

    scanner = H4POIScanner()
    obs = scanner.scan(df)

    parts = [
        f"{o.direction.value},{o.index},{o.high:.6f},{o.low:.6f},"
        f"{o.poi_type},{o.confirmation_index},{o.departure_index},"
        f"{o.invalidation_index},{o.source_lookback}"
        for o in obs
    ]
    digest = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]

    print(f"{sym}  window={start:%Y-%m-%d}..{end:%Y-%m-%d}  "
          f"bars={len(df)}  lookbacks={scanner.lengths}  obs={len(obs)}")
    print(f"first={df['time'].iloc[0]}  last={df['time'].iloc[-1]}")
    print(f"fingerprint={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())