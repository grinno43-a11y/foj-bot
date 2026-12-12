"""tools/inspect_h4_scanner.py

Inspect the H4 OB scanner output with full metadata.

Shows:
- Each POI found (OB type)
- Direction, high/low bounds, pivot index
- Confirmation bar (when the POI was validated)
- Departure bar (when price left the zone)
- Mitigation bar (when price returned)
- Invalidation bar (when the setup died)
- Current status (ACTIVE/MITIGATED/INVALIDATED)

Usage:
    python tools/inspect_h4_scanner.py EURUSD
    python tools/inspect_h4_scanner.py EURUSD --bars 1000
    python tools/inspect_h4_scanner.py EURUSD --status ACTIVE
"""
from __future__ import annotations

import sys
import argparse
from pathlib import Path
from datetime import datetime

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
from data.market_data import initialize_data, shutdown_data, get_candles, _closed_candles
from strategy.order_blocks import H4POIScanner, OBDirection
import strategy.config as cfg


def fmt_time(t):
    """Format timestamp for display."""
    if t is None or pd.isna(t):
        return "-"
    return pd.Timestamp(t).strftime("%d-%b %H:%M")


def main():
    ap = argparse.ArgumentParser(description="Inspect H4 OB scanner output.")
    ap.add_argument("symbol", type=str, help="Symbol to scan (e.g., EURUSD)")
    ap.add_argument("--bars", type=int, default=500,
                    help="Number of H4 bars to fetch (default: 500)")
    ap.add_argument("--status", type=str, default=None,
                    choices=["ACTIVE", "MITIGATED", "INVALIDATED"],
                    help="Filter by status (default: show all)")
    ap.add_argument("--direction", type=str, default=None,
                    choices=["BULLISH", "BEARISH"],
                    help="Filter by direction (default: show all)")
    args = ap.parse_args()

    symbol = args.symbol.upper()
    print("=" * 110)
    print(f"SYMBOL: {symbol}")
    print(f"BARS: {args.bars}")
    print("=" * 110)

    initialize_data()
    try:
        h4 = _closed_candles(get_candles(symbol, "H4", args.bars), "H4").reset_index(drop=True)
    finally:
        shutdown_data()

    if h4.empty:
        print("NO DATA — cannot scan.")
        return

    print(f"Date range: {h4.iloc[0]['time']} -> {h4.iloc[-1]['time']}")
    print(f"Bars fetched: {len(h4)}")
    print()

    scanner = H4POIScanner()
    obs = scanner.scan(h4)

    if not obs:
        print("No POIs found.")
        return

    # Filter by status if requested
    if args.status:
        obs = [ob for ob in obs if ob.status.value == args.status]

    # Filter by direction if requested
    if args.direction:
        obs = [ob for ob in obs if ob.direction.value == args.direction]

    if not obs:
        print(f"No POIs match filter: status={args.status}, direction={args.direction}")
        return

    # Summary counts
    active = sum(1 for o in obs if o.status.value == "ACTIVE")
    mitigated = sum(1 for o in obs if o.status.value == "MITIGATED")
    invalidated = sum(1 for o in obs if o.status.value == "INVALIDATED")
    ob_count = sum(1 for o in obs if o.poi_type == "OB")

    print("=" * 110)
    print(f"TOTAL POIs: {len(obs)}")
    print(f"  Type OB: {ob_count}")
    print(f"  ACTIVE: {active}  |  MITIGATED: {mitigated}  |  INVALIDATED: {invalidated}")
    print("=" * 110)
    print()

    # Detailed table
    print(f"{'#':<3} {'Dir':<8} {'Type':<5} {'POI Low':<12} {'POI High':<12} "
          f"{'Pivot#':<7} {'Conf#':<7} {'Dep#':<7} {'Mitig#':<8} {'Inval#':<8} {'Status':<12}")
    print("-" * 110)

    for k, ob in enumerate(obs, 1):
        dirn = ob.direction.value
        poi_type = ob.poi_type
        low = ob.low
        high = ob.high
        pivot_idx = ob.pivot_index if ob.pivot_index is not None else "-"
        conf_idx = ob.confirmation_index if ob.confirmation_index is not None else "-"
        dep_idx = ob.departure_index if ob.departure_index is not None else "-"
        mitig_idx = ob.mitigation_index if ob.mitigation_index is not None else "-"
        inval_idx = ob.invalidation_index if ob.invalidation_index is not None else "-"
        status = ob.status.value

        print(f"{k:<3} {dirn:<8} {poi_type:<5} {low:<12.5f} {high:<12.5f} "
              f"{str(pivot_idx):<7} {str(conf_idx):<7} {str(dep_idx):<7} "
              f"{str(mitig_idx):<8} {str(inval_idx):<8} {status:<12}")

    print()
    print("=" * 110)
    print("TIMELINE DETAILS")
    print("=" * 110)

    for k, ob in enumerate(obs, 1):
        print(f"\n#{k} {ob.direction.value} {ob.poi_type} [{ob.low:.5f} - {ob.high:.5f}]")
        print(f"  OB Candle:        {fmt_time(ob.time)}")
        print(f"  Confirmation:     {fmt_time(ob.confirmation_time)}")
        print(f"  Departure:        {fmt_time(ob.departure_time)}")
        print(f"  Mitigation:       {fmt_time(ob.mitigation_time)}")
        print(f"  Invalidation:     {fmt_time(ob.invalidation_time)}")

        if ob.departure_time is not None and ob.mitigation_time is not None:
            dep = pd.to_datetime(ob.departure_time)
            mitig = pd.to_datetime(ob.mitigation_time)
            lag_h = (mitig - dep).total_seconds() / 3600
            print(f"  Dep->Mitig lag:   {lag_h:.1f}h")

        if ob.departure_time is not None and ob.invalidation_time is not None:
            dep = pd.to_datetime(ob.departure_time)
            inval = pd.to_datetime(ob.invalidation_time)
            lag_h = (inval - dep).total_seconds() / 3600
            print(f"  Dep->Inval lag:   {lag_h:.1f}h")

        print(f"  Status:           {ob.status.value}")


if __name__ == "__main__":
    main()