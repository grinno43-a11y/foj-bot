"""tools/signal_cadence.py

Forward-test viability (ADR-009): are setups spread evenly or clumped?
Clumped = long psychological dry spells live. Bucketing is WEEKLY - the horizon that matters for live dry spells.

TWO MODES
  persisted (DEFAULT, instant)
      Reads reports/backtests/<run>/trades.csv. No provider, no network.
      This is the honest measurement: it uses the trades you actually got.
  fresh (slow, re-fetches everything)
      --start/--end re-runs the pipeline per symbol. Use only when you
      want a window you have never backtested.

    python tools/signal_cadence.py
    python tools/signal_cadence.py --from 20261201-105812_foj
    python tools/signal_cadence.py --start 01-01-2026 --end 30-11-2026

FIXES vs the previous version
  - MAX_ENTRY_WAIT_DAYS import removed (constant no longer exists).
  - Dry spell is counted over a COMPLETE week index, so empty weeks are
    real zeros. The old diff-between-active-weeks method was off by one.
  - Backtester is imported LAZILY, only in fresh mode, so persisted mode
    cannot break when the backtester changes.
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
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

REPORTS = PROJECT_ROOT / "reports" / "backtests"
MODELS = ["M15_OB", "M15_FVG", "M15_INDUCEMENT"]


# ============================================================
# SOURCE
# ============================================================
def resolve_run(source: str | None) -> Path:
    if source:
        p = Path(source)
        if not p.is_absolute():
            p = REPORTS / source
        if p.exists():
            return p
        raise SystemExit(f"Run not found: {p}")
    cands = [d for d in REPORTS.glob("*")
             if d.is_dir() and (d / "trades.csv").exists()]
    if not cands:
        raise SystemExit(f"No run with trades.csv under {REPORTS}")
    return sorted(cands, key=lambda d: d.name)[-1]


def load_persisted(source):
    run = resolve_run(source)
    df = pd.read_csv(run / "trades.csv")
    if df.empty:
        raise SystemExit(f"{run.name}: trades.csv is empty.")
    df["Entry_Time"] = pd.to_datetime(df["Entry_Time"], errors="coerce")
    df = df.dropna(subset=["Entry_Time"])
    lo = df["Entry_Time"].min().normalize()
    hi = df["Entry_Time"].max().normalize()
    if "Exit_Time" in df.columns:
        xt = pd.to_datetime(df["Exit_Time"], errors="coerce").max()
        if pd.notna(xt):
            hi = max(hi, xt.normalize())
    return df, lo, hi, run.name


def run_fresh(start_s, end_s, symbols):
    # Lazy: only fresh mode needs the backtester and a provider.
    from tools.backtest_all_pairs import _process_symbol_inner, parse_cli_date
    from data.market_data import initialize_data, shutdown_data
    import strategy.config as cfg

    end_dt = parse_cli_date(end_s, pd.Timestamp(datetime.now().date()))
    start_dt = parse_cli_date(start_s, end_dt - pd.Timedelta(days=90))
    if start_dt > end_dt:
        start_dt, end_dt = end_dt, start_dt

    pairs = ([s.strip().upper() for s in symbols.split(",") if s.strip()]
             if symbols else list(cfg.ALL_PAIRS))

    class Args:
        """Only the fields _process_symbol_inner actually reads."""
        def __init__(self):
            self.regime = cfg.REGIME_MODE
            self.regime_at = cfg.REGIME_AT
            self.no_arrays = not cfg.FILTER_BAD_ARRAYS
            self.no_reversal = not cfg.ALLOW_REVERSAL_OVERRIDE
            self.min_rr = cfg.MIN_TARGET_RR
            self.max_rr = cfg.MAX_TARGET_RR
            self.min_ob_pips = cfg.MIN_OB_PIPS
            self.ob_engine = None

    fetch_start = start_dt - pd.Timedelta(days=7)
    days = max(1, (end_dt - fetch_start).days)
    args = Args()
    payloads = [{
        "symbol": s, "args": args,
        "start_dt": start_dt, "end_dt": end_dt,
        "fetch_start": fetch_start, "fetch_end": end_dt,
        "h4_fetch": int(days * 6) + 500,
        "h1_fetch": int(days * 24) + 500,
        "m15_fetch": int(days * 96) + 1000,
        "d1_fetch": int(days) + 100,
    } for s in pairs]

    print(f"Fresh run {start_dt:%d-%m-%Y} .. {end_dt:%d-%m-%Y} "
          f"across {len(pairs)} symbols (this re-fetches everything)...")
    rows = []
    initialize_data()
    try:
        for p in payloads:
            res = _process_symbol_inner(p)
            for line in res["log_lines"]:
                print(line)
            if not res["skipped"]:
                rows.extend(res["trades"])
    finally:
        shutdown_data()

    if not rows:
        raise SystemExit("No trades in that window.")
    df = pd.DataFrame(rows)
    df["Entry_Time"] = pd.to_datetime(df["Entry_Time"], errors="coerce")
    df = df.dropna(subset=["Entry_Time"])
    return df, start_dt, end_dt, f"fresh_{start_dt:%Y%m%d}_{end_dt:%Y%m%d}"


# ============================================================
# WEEKLY AGGREGATION  (complete index -> real zeros)
# ============================================================
def weekly_table(df, start_dt, end_dt):
    per = df["Entry_Time"].dt.to_period("W-SUN")
    weeks = pd.period_range(per.min(), per.max(), freq="W-SUN")
    idx = weeks.start_time

    total = per.dt.start_time.value_counts().reindex(idx, fill_value=0).sort_index()

    by_model = pd.DataFrame(index=idx)
    for m in MODELS:
        sub = df[df["Model"].astype(str).str.upper() == m]
        if sub.empty:
            by_model[m] = 0
        else:
            c = (sub["Entry_Time"].dt.to_period("W-SUN").dt.start_time
                 .value_counts().reindex(idx, fill_value=0))
            by_model[m] = c.sort_index()
    other = total - by_model.sum(axis=1)
    if int(other.sum()) > 0:
        by_model["OTHER"] = other

    return idx, total, by_model


def longest_zero_run(series) -> int:
    best = cur = 0
    for v in series:
        if int(v) == 0:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return int(best)


# ============================================================
# MAIN
# ============================================================
def main():
    ap = argparse.ArgumentParser(description="Signal cadence: weekly count and dry spells.")
    ap.add_argument("--from", dest="source", default=None,
                    help="Persisted run id/folder. Default: newest run.")
    ap.add_argument("--start", default=None, help="DD-MM-YYYY -> forces a FRESH run")
    ap.add_argument("--end", default=None)
    ap.add_argument("--symbols", default=None, help="Fresh mode only, comma list")
    ap.add_argument("--no-chart", action="store_true")
    args = ap.parse_args()

    fresh = bool(args.start or args.end)
    if fresh:
        df, lo, hi, label = run_fresh(args.start, args.end, args.symbols)
        out_dir = PROJECT_ROOT / "reports"
    else:
        df, lo, hi, label = load_persisted(args.source)
        out_dir = resolve_run(args.source)

    idx, total, by_model = weekly_table(df, lo, hi)

    n_weeks = len(idx)
    active = int((total > 0).sum())
    empty = n_weeks - active
    pct = 100.0 * active / n_weeks if n_weeks else 0.0
    dry = longest_zero_run(total.to_numpy())
    act = total[total > 0]

    print("=" * 74)
    print(f"CONCENTRATION  |  {label}")
    print(f"Mode        : {'FRESH run' if fresh else 'persisted run (no re-fetch)'}")
    print(f"Window      : {lo:%d-%m-%Y} .. {hi:%d-%m-%Y}")
    print(f"Trades      : {len(df)}")
    print("=" * 74)
    print(f"Weeks in window        : {n_weeks}")
    print(f"Weeks with trades      : {active} ({pct:.1f}%)")
    print(f"Weeks with NOTHING     : {empty}")
    print(f"Longest dry spell      : {dry} consecutive weeks")
    if len(act):
        print(f"Avg per ACTIVE week    : {act.mean():.1f}")
        print(f"Avg per week (all)     : {total.mean():.2f}")
        print(f"Max in one week        : {int(total.max())}")
    print("=" * 74)
    if pct < 50:
        print("HIGHLY CONCENTRATED. Expect long live dry spells.")
    elif pct > 80:
        print("WELL DISTRIBUTED. Signal flow should be consistent.")
    else:
        print("MODERATE. Expect occasional multi-week gaps.")
    if dry >= 3:
        print(f"NOTE: a {dry}-week gap is {dry*7} days with no trade at all.")

    print()
    cols = list(by_model.columns)
    head = f"{'Week of':<12}{'Total':>7}" + "".join(f"{c:>18}" for c in cols)
    print(head)
    print("-" * len(head))
    for w in idx:
        line = f"{w:%Y-%m-%d}  {int(total.loc[w]):>7}"
        line += "".join(f"{int(by_model.loc[w, c]):>18}" for c in cols)
        print(line)

    out_dir.mkdir(parents=True, exist_ok=True)
    tbl = pd.DataFrame({"week_start": idx, "total": total.to_numpy()})
    for c in cols:
        tbl[c] = by_model[c].to_numpy()
    csv_path = out_dir / "weekly_concentration.csv"
    tbl.to_csv(csv_path, index=False)
    print(f"\nTable -> {csv_path}")

    if args.no_chart:
        return

    try:
        plt.style.use("seaborn-v0_8-darkgrid")
    except Exception:
        pass
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(14, 9),
                                 gridspec_kw={"height_ratios": [2, 1]})
    a1.bar(idx, total.to_numpy(), width=5.0, color="#4C72B0",
           edgecolor="black", alpha=0.9, label="Trades per week")
    a1.set_title(f"Weekly concentration — {label}   "
                 f"{active}/{n_weeks} active weeks, longest gap {dry}w",
                 fontsize=13, fontweight="bold")
    a1.set_ylabel("Trades")
    a1.grid(axis="y", linestyle="--", alpha=0.6)
    a1b = a1.twinx()
    a1b.plot(idx, total.cumsum().to_numpy(), color="#C44E52",
             linewidth=2, marker="o", markersize=3, label="Cumulative")
    a1b.set_ylabel("Cumulative", color="#C44E52")
    a1b.tick_params(axis="y", labelcolor="#C44E52")
    h1, l1 = a1.get_legend_handles_labels()
    h2, l2 = a1b.get_legend_handles_labels()
    a1.legend(h1 + h2, l1 + l2, loc="upper left")

    palette = ["#4C72B0", "#55A868", "#DD8452", "#8172B2"]
    bottom = None
    for k, c in enumerate(cols):
        vals = by_model[c].to_numpy()
        a2.bar(idx, vals, width=5.0, bottom=bottom,
               label=c.replace("M15_", ""), color=palette[k % len(palette)],
               edgecolor="black", alpha=0.9)
        bottom = vals if bottom is None else bottom + vals
    a2.set_title("By entry model", fontsize=11)
    a2.set_ylabel("Trades")
    a2.set_xlabel("Week starting (Monday)")
    a2.legend(loc="upper left")
    a2.grid(axis="y", linestyle="--", alpha=0.6)
    fig.autofmt_xdate(rotation=45)
    fig.tight_layout()
    png = out_dir / "weekly_concentration.png"
    fig.savefig(png, dpi=170, bbox_inches="tight")
    plt.close(fig)
    print(f"Chart -> {png}")


if __name__ == "__main__":
    main()