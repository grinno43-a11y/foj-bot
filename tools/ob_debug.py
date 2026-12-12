"""
tools/ob_debug.py

Structural audit for the FOJ H4 order-block engine.

Usage:
    python tools/ob_debug.py EURUSD
    python tools/ob_debug.py EURUSD --bars 1000

BoS was retired in ADR-025, so --ob-engine now accepts only {foj}.
The flag is kept so an explicit engine name still resolves through
strategy.ob_factory rather than being hardcoded here.

Fixes vs the original version:
- passes the string timeframe "H4" (the provider API is string-based;
  the old mt5.TIMEFRAME_H4 int would fail assert_valid)
- uses initialize_data/shutdown_data instead of the MT5-only aliases
- routes engine selection through strategy.ob_factory
"""
import sys
import argparse
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from data.market_data import initialize_data, get_candles, shutdown_data, _closed_candles
from strategy.order_blocks import OBDirection
from strategy.ob_factory import OB_ENGINES, get_ob_scanner, resolve_engine_name


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("symbol", nargs="?", default="EURUSD")
    parser.add_argument("--ob-engine", choices=list(OB_ENGINES), default=None,
                        help="H4 OB engine to audit. Default: config.H4_OB_ENGINE")
    parser.add_argument("--bars", type=int, default=500)
    args = parser.parse_args()

    symbol = args.symbol.upper()
    engine_name = resolve_engine_name(args.ob_engine)

    initialize_data()
    try:
        h4 = _closed_candles(get_candles(symbol, "H4", args.bars), "H4").reset_index(drop=True)
    finally:
        shutdown_data()

    print("=" * 110)
    print("SYMBOL: " + symbol)
    print("ENGINE: " + engine_name)
    print("Bars:   " + str(len(h4)))
    if len(h4):
        print("Range:  " + str(h4.iloc[0]["time"]) + "  ->  " + str(h4.iloc[-1]["time"]))
    print("=" * 110)

    if h4.empty:
        print("No data.")
        return

    obs = get_ob_scanner(engine_name).scan(h4)

    active = sum(1 for o in obs if o.status.value == "ACTIVE")
    mitigated = sum(1 for o in obs if o.status.value == "MITIGATED")
    invalidated = sum(1 for o in obs if o.status.value == "INVALIDATED")
    ob_count = sum(1 for o in obs if o.poi_type == "OB")

    print("\nTotal POIs:  " + str(len(obs)))
    print("  Type OB:      " + str(ob_count))
    print("  ACTIVE:       " + str(active))
    print("  MITIGATED:    " + str(mitigated))
    print("  INVALIDATED:  " + str(invalidated))

    issues = []
    avg_range = float((h4["high"] - h4["low"]).mean()) if len(h4) else 0.0

    for k, ob in enumerate(obs):
        tag = "POI#" + str(k)
        if ob.high < ob.low:
            issues.append(tag + " HIGH < LOW (" + str(ob.high) + " < " + str(ob.low) + ")")
        if ob.index < 0 or ob.index >= len(h4):
            issues.append(tag + " index out of bounds")
        if ob.confirmation_index is not None and ob.confirmation_index <= ob.index:
            issues.append(tag + " confirmation (" + str(ob.confirmation_index) + ") not after POI (" + str(ob.index) + ")")
        # Advisory only. The anchor search starts AT the swing bar, so
        # pivot_index == index is legitimate when the swing candle is
        # itself the extreme. Reported, not treated as a defect.
        if ob.pivot_index is not None and ob.pivot_index >= ob.index:
            issues.append(tag + " [advisory] pivot (" + str(ob.pivot_index) + ") not before POI (" + str(ob.index) + ")")
        ob_range = ob.high - ob.low
        if avg_range > 0 and ob_range > avg_range * 5:
            issues.append(tag + " range " + str(round(ob_range, 5)) + " is >5x avg H4 range")
        if avg_range > 0 and ob_range < avg_range * 0.05:
            issues.append(tag + " range " + str(round(ob_range, 5)) + " is <0.05x avg H4 range")

    if issues:
        print("\nINVARIANT ISSUES (" + str(len(issues)) + "):")
        for line in issues:
            print("  " + line)
    else:
        print("\nNo structural issues found.")

    print("\n" + "=" * 140)
    print(f"{'#':<3} {'Dir':<5} {'Type':<4} {'Pivot#':<7} {'PivotPx':<10} {'POI#':<5} {'POI Low':<10} {'POI High':<10} {'Confirm#':<9} {'Mitig#':<7} {'Invalid#':<9} {'Status':<12}")
    print("=" * 140)

    for k, ob in enumerate(obs):
        d = "BULL" if ob.direction == OBDirection.BULLISH else "BEAR"
        print(
            f"{k:<3} {d:<5} {ob.poi_type:<4} "
            f"{str(ob.pivot_index):<7} {(f'{ob.pivot_price:.5f}' if ob.pivot_price is not None else '-'):<10} "
            f"{ob.index:<5} {ob.low:<10.5f} {ob.high:<10.5f} "
            f"{str(ob.confirmation_index):<9} {str(ob.mitigation_index):<7} {str(ob.invalidation_index):<9} "
            f"{ob.status.value:<12}"
        )

    if obs:
        df = pd.DataFrame({
            "time": [pd.to_datetime(o.time) for o in obs],
            "dir": [o.direction.value for o in obs],
            "type": [o.poi_type for o in obs],
        })
        df["week"] = df["time"].dt.to_period("W")
        print("\nPOI density by week (total / OB):")
        pivot = df.groupby(["week", "type"]).size().unstack(fill_value=0)
        for week, row in pivot.iterrows():
            o = int(row.get("OB", 0))
            print(f"  {week}:  OB={o:>2}")


if __name__ == "__main__":
    main()