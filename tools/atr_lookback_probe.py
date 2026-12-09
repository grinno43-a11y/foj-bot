"""tools/atr_lookback_probe.py
Read-only probe: what lookback would each symbol want if the ZigZag /
pivot window were normalised by volatility (ATR)?

The strategy uses FIXED bar counts from strategy/config.py
(ZIGZAG_LOOKBACK on M15, H1_PIVOT_LOOKBACK on H1). This estimates, per symbol, the bar count
that makes the window span the same ATR-distance as the reference:

    p_symbol = clamp( round( p_ref * ATR_ref / ATR_symbol ), lo, hi )

If the implied values cluster near the current constants, the fixed
lookbacks are fine. If they span 3..8, that spread IS the mechanical
reason pairs react differently to lookback changes.

    python tools/atr_lookback_probe.py
    python tools/atr_lookback_probe.py --symbols XAUUSD,NZDCAD,EURUSD
    python tools/atr_lookback_probe.py --ref EURUSD --days 120
"""
from __future__ import annotations

import sys
import math
import argparse
from pathlib import Path
from datetime import datetime, timedelta

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

from data.market_data import initialize_data, shutdown_data, get_candles
import strategy.config as cfg

DEFAULT_SYMBOLS = [
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
    "EURGBP", "EURJPY", "GBPJPY", "AUDJPY", "NZDJPY", "CADJPY", "CHFJPY",
    "XAUUSD", "XAGUSD", "BTCUSD", "ETHUSD", "NAS100", "SP500",
]


def atr(df: pd.DataFrame, period: int = 14) -> float:
    """Simple mean of the last `period` true ranges. Estimate-grade is fine."""
    if df is None or df.empty or len(df) < period + 1:
        return float("nan")
    h, l, c = df["high"], df["low"], df["close"]
    pc = c.shift(1)
    tr = pd.concat([(h - l), (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return float(tr.iloc[-period:].mean())


def clamp(x: float, lo: int, hi: int) -> int:
    return int(max(lo, min(hi, round(x))))


def main() -> int:
    ap = argparse.ArgumentParser(description="ATR-normalised lookback probe.")
    ap.add_argument("--symbols", default=None, help="Comma list; default: mixed basket")
    ap.add_argument("--ref", default="EURUSD", help="Anchor symbol for p_ref")
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--m15-prd", type=int, default=cfg.ZIGZAG_LOOKBACK, help="Current ZIGZAG_LOOKBACK from strategy/config.py")
    ap.add_argument("--h1-prd", type=int, default=cfg.H1_PIVOT_LOOKBACK, help="Current H1_PIVOT_LOOKBACK from strategy/config.py")
    ap.add_argument("--atr-period", type=int, default=14)
    args = ap.parse_args()

    syms = ([s.strip().upper() for s in args.symbols.split(",") if s.strip()]
            if args.symbols else list(DEFAULT_SYMBOLS))
    if args.ref.upper() not in syms:
        syms.insert(0, args.ref.upper())

    end = datetime.now()
    start = end - timedelta(days=args.days)

    initialize_data()
    rows: dict = {}
    try:
        for s in syms:
            try:
                m15 = get_candles(s, "M15", 200000, start_date=start, end_date=end)
                h1 = get_candles(s, "H1", 200000, start_date=start, end_date=end)
                rows[s] = {"m15": atr(m15, args.atr_period),
                           "h1": atr(h1, args.atr_period)}
            except Exception as exc:
                rows[s] = {"err": f"{type(exc).__name__}: {str(exc)[:60]}"}
    finally:
        shutdown_data()

    ref = rows.get(args.ref.upper(), {})
    ref_m15, ref_h1 = ref.get("m15", float("nan")), ref.get("h1", float("nan"))
    if math.isnan(ref_m15):
        print(f"Reference {args.ref} has no ATR — cannot normalise.")
        return 1

    print("=" * 92)
    print(f"ATR LOOKBACK PROBE  |  {args.days}d  |  ref = {args.ref.upper()} "
          f"(M15 prd {args.m15_prd}, H1 prd {args.h1_prd})")
    print("=" * 92)
    print(f"{'Symbol':<9}{'M15 ATR':>10}{'vs ref':>8}{'implied':>9}   "
          f"{'H1 ATR':>10}{'vs ref':>8}{'implied':>9}")
    print("-" * 92)
    for s in syms:
        r = rows[s]
        if "err" in r:
            print(f"{s:<9}  FETCH FAILED: {r['err']}")
            continue
        rm, rh = r["m15"], r["h1"]
        im = (clamp(args.m15_prd * ref_m15 / rm, 2, 12)
              if not math.isnan(rm) and rm > 0 else "-")
        ih = (clamp(args.h1_prd * ref_h1 / rh, 2, 8)
              if not math.isnan(rh) and rh > 0 else "-")
        rm_s = f"{rm:.5f}" if not math.isnan(rm) else "-"
        rh_s = f"{rh:.5f}" if not math.isnan(rh) else "-"
        rx_m = f"{ref_m15 / rm:.2f}" if not math.isnan(rm) and rm > 0 else "-"
        rx_h = f"{ref_h1 / rh:.2f}" if not math.isnan(rh) and rh > 0 else "-"
        print(f"{s:<9}{rm_s:>10}{rx_m:>8}{str(im):>9}   "
              f"{rh_s:>10}{rx_h:>8}{str(ih):>9}")
    print("-" * 92)
    print("implied = bar count making the window span the same ATR-distance as ref.")
    print(f"Strategy today: FIXED M15 prd={args.m15_prd}, H1 prd={args.h1_prd} everywhere.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
