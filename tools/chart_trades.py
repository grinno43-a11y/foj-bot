"""tools/chart_trades.py

Visual diagnostic for a persisted backtest. Reads trades.csv and fetches
candles LIVE from the configured provider (MT5). The parquet cache is gone.

    python tools/chart_trades.py --equity
    python tools/chart_trades.py --result LOSS --max-mfe 0.5 --sort mfe   # Disease A
    python tools/chart_trades.py --result LOSS --min-mfe 1.0 --sort mfe   # Disease B
    python tools/chart_trades.py --result WIN --sort r

Disease A (MFE near 0): entry was wrong on arrival.
Disease B (MFE > 1):    trade was paid, then gave it back.

DATA LAYER
----------
Window comes from the run's meta.json, padded either side, then fetched in
chunks. One fetch per (symbol, timeframe) per run, memoised. Chunking is
mandatory: a single multi-year M15 copy_rates_range is rejected by MT5 with
"Invalid params".
"""
from __future__ import annotations

import sys
import json
import argparse
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.patches import Rectangle

import strategy.config as cfg
from data.market_data import initialize_data, shutdown_data, get_candles

REPORTS = PROJECT_ROOT / "reports" / "backtests"

UP = "#26a69a"
DOWN = "#ef5350"
C_ENTRY = "#1f77b4"
C_SL = "#d62728"
C_TP = "#2ca02c"

# Max span per copy_rates_range call. M15 is the binding constraint.
_CHUNK_DAYS = {
    "M1": 7, "M5": 30, "M15": 120, "M30": 240,
    "H1": 365, "H4": 1200, "D1": 4000, "W1": 8000, "MN1": 20000,
}

_SERIES: dict[tuple[str, str], pd.DataFrame] = {}
_WINDOW: tuple[pd.Timestamp, pd.Timestamp] | None = None
_READY = False


# ============================================================
# DATA  (live MT5, chunked + memoised)
# ============================================================
def provider_name() -> str:
    return str(getattr(cfg, "DATA_PROVIDER", "mt5")).lower()


def _ensure_ready() -> None:
    global _READY
    if not _READY:
        initialize_data()
        _READY = True


def set_window(start, end, pad_pre_days: int = 14, pad_post_days: int = 7) -> None:
    """H4 panel looks back 30 bars (5d); 14d pre-pad covers it comfortably."""
    global _WINDOW
    _WINDOW = (pd.Timestamp(start) - pd.Timedelta(days=pad_pre_days),
               pd.Timestamp(end) + pd.Timedelta(days=pad_post_days))


def run_window(run: Path, df: pd.DataFrame) -> tuple[pd.Timestamp, pd.Timestamp]:
    mp = run / "meta.json"
    if mp.exists():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
            w = meta.get("window") or []
            if len(w) == 2:
                return pd.Timestamp(w[0]), pd.Timestamp(w[1])
        except Exception:
            pass
    times = []
    for col in ("OB_Time", "Entry_Time", "Exit_Time"):
        if col in df.columns:
            times.append(pd.to_datetime(df[col], errors="coerce"))
    if times:
        s = pd.concat(times)
        return s.min(), s.max()
    raise SystemExit("Cannot determine run window (no meta.json, no timestamps).")


def load_series(symbol: str, tf: str) -> pd.DataFrame:
    key = (str(symbol).upper(), str(tf).upper())
    if key in _SERIES:
        return _SERIES[key]
    if _WINDOW is None:
        raise RuntimeError("set_window() not called")

    _ensure_ready()
    lo, hi = _WINDOW
    step = pd.Timedelta(days=_CHUNK_DAYS.get(key[1], 365))

    parts = []
    cur = lo
    while cur < hi:
        nxt = min(cur + step, hi)
        try:
            d = get_candles(key[0], key[1], count=200000,
                            start_date=cur.to_pydatetime(),
                            end_date=nxt.to_pydatetime())
            if d is not None and len(d):
                parts.append(d)
        except Exception as exc:
            print(f"  warn {key[0]} {key[1]} {cur:%Y-%m-%d}..{nxt:%Y-%m-%d}: "
                  f"{type(exc).__name__}: {str(exc)[:80]}")
        cur = nxt

    if not parts:
        _SERIES[key] = pd.DataFrame()
        raise RuntimeError(f"no bars for {key[0]} {key[1]} in run window")

    df = pd.concat(parts, ignore_index=True)
    df["time"] = pd.to_datetime(df["time"])
    df = (df.drop_duplicates(subset=["time"], keep="last")
            .sort_values("time").reset_index(drop=True))
    _SERIES[key] = df
    print(f"  fetched {key[0]} {key[1]}: {len(df)} bars "
          f"{df['time'].iloc[0]:%Y-%m-%d} .. {df['time'].iloc[-1]:%Y-%m-%d}")
    return df


# ============================================================
# TIME / AXIS HELPERS
# ============================================================
def xnums(times) -> np.ndarray:
    idx = pd.DatetimeIndex(pd.to_datetime(times))
    return mdates.date2num(idx.to_pydatetime())


def date_axis(ax, minticks=3, maxticks=8, concise=True):
    loc = mdates.AutoDateLocator(minticks=minticks, maxticks=maxticks)
    ax.xaxis.set_major_locator(loc)
    ax.xaxis.set_major_formatter(
        mdates.ConciseDateFormatter(loc) if concise
        else mdates.DateFormatter("%d-%b"))


def resolve_run(source: str | None) -> Path:
    if source:
        p = Path(source)
        if not p.is_absolute():
            p = REPORTS / source
        if p.exists():
            return p
        raise SystemExit(f"Run not found: {p}")
    cands = [d for d in REPORTS.glob("*") if d.is_dir() and (d / "trades.csv").exists()]
    if not cands:
        raise SystemExit(f"No run with trades.csv under {REPORTS}")
    return sorted(cands, key=lambda d: d.name)[-1]


def slice_window(df, t0, t1, pad_pre, pad_post):
    lo = pd.Timestamp(t0) - pd.Timedelta(minutes=pad_pre)
    hi = pd.Timestamp(t1) + pd.Timedelta(minutes=pad_post)
    if hi < lo:
        lo, hi = hi, lo
    return df[(df["time"] >= lo) & (df["time"] <= hi)].reset_index(drop=True)


# ============================================================
# DRAWING
# ============================================================
def draw_candles(ax, df, width_frac=0.62):
    if df.empty:
        return
    x = xnums(df["time"])
    o = df["open"].to_numpy(float)
    h = df["high"].to_numpy(float)
    l = df["low"].to_numpy(float)
    c = df["close"].to_numpy(float)
    step = float(np.median(np.diff(x))) if len(x) > 1 else 1.0 / 96
    w = step * width_frac
    for xi, oi, hi_, li, ci in zip(x, o, h, l, c):
        col = UP if ci >= oi else DOWN
        ax.plot([xi, xi], [li, hi_], color=col, linewidth=0.6, zorder=2)
        top = max(oi, ci)
        height = abs(ci - oi)
        if height <= 0:
            height = max((hi_ - li) * 0.02, 1e-9)
        ax.add_patch(Rectangle((xi - w / 2, top - height), w, height,
                               facecolor=col, edgecolor=col,
                               linewidth=0.4, zorder=3))
    ax.set_xlim(x[0] - step, x[-1] + step)
    pad = (float(h.max()) - float(l.min())) * 0.06 or 0.001
    ax.set_ylim(float(l.min()) - pad, float(h.max()) + pad)


def hline(ax, price, color, label, ls="-"):
    if price is None or not np.isfinite(price):
        return
    ax.axhline(price, color=color, linestyle=ls, linewidth=1.1, zorder=4)
    ax.text(0.998, price, f" {label} {price:.5f} ",
            transform=ax.get_yaxis_transform(), ha="right", va="center",
            fontsize=7, color="white", zorder=6,
            bbox=dict(boxstyle="round,pad=0.18", facecolor=color,
                      edgecolor="none", alpha=0.9))


def vmark(ax, t, color, label, ymax=0.98):
    if t is None or pd.isna(t):
        return
    xn = float(xnums([t])[0])
    x0, x1 = ax.get_xlim()
    if not (x0 <= xn <= x1):
        return
    ax.axvline(xn, color=color, linestyle=":", linewidth=1.0, alpha=0.85, zorder=4)
    ax.text(xn, ymax, f"{label} ", rotation=90, ha="right", va="top",
            fontsize=6.5, color=color, transform=ax.get_xaxis_transform(), zorder=6)


def fmt_time(t):
    return "-" if t is None or pd.isna(t) else pd.Timestamp(t).strftime("%d-%b %H:%M")


# ============================================================
# PER-TRADE CHART
# ============================================================
def chart_one(row, out_dir: Path, pre: int, post: int, with_h4: bool) -> str | None:
    sym = str(row["Symbol"])
    try:
        m15 = load_series(sym, "M15")
    except Exception as exc:
        print(f"  SKIP {sym}: {exc}")
        return None

    entry_t = pd.to_datetime(row.get("Entry_Time"))
    exit_t = pd.to_datetime(row.get("Exit_Time"))
    cisd_t = pd.to_datetime(row.get("CISD_Time"))
    if pd.isna(entry_t):
        return None
    if pd.isna(exit_t):
        exit_t = entry_t + pd.Timedelta(hours=6)

    anchor = cisd_t if not pd.isna(cisd_t) else entry_t
    dur_min = max(0.0, (exit_t - anchor).total_seconds() / 60.0)
    win = slice_window(m15, anchor, exit_t, pre * 15, dur_min + post * 15)
    if win.empty:
        print(f"  SKIP {sym}: no M15 bars in trade window")
        return None

    entry = float(row["Entry"])
    sl = float(row["SL"])
    tp = float(row["TP"])
    is_bull = str(row["Dir"]).upper() == "BULLISH"

    nrows = 2 if with_h4 else 1
    ratios = [3, 1.35] if with_h4 else [1]
    fig, axes = plt.subplots(nrows, 1, figsize=(15, 9 if with_h4 else 6.5),
                             gridspec_kw={"height_ratios": ratios})
    ax = axes[0] if with_h4 else axes

    draw_candles(ax, win)
    lo, hi = ax.get_ylim()
    ax.axhspan(min(entry, sl), max(entry, sl), color=C_SL, alpha=0.07, zorder=1)
    ax.axhspan(min(entry, tp), max(entry, tp), color=C_TP, alpha=0.06, zorder=1)
    ax.set_ylim(lo, hi)

    xn_entry = float(xnums([entry_t])[0])
    xn_exit = float(xnums([exit_t])[0])
    if xn_exit > xn_entry:
        ax.axvspan(xn_entry, xn_exit, color="#888888", alpha=0.08, zorder=1)

    hline(ax, entry, C_ENTRY, "ENTRY")
    hline(ax, sl, C_SL, "SL")
    hline(ax, tp, C_TP, "TP")
    vmark(ax, row.get("Sweep_Time"), "#ff7f0e", "SWEEP")
    vmark(ax, cisd_t, "#9467bd", "CISD")
    vmark(ax, entry_t, C_ENTRY, "FILL")
    vmark(ax, exit_t, "#000000", "EXIT")

    ax.scatter([xn_entry], [entry], marker="^" if is_bull else "v",
               s=110, color=C_ENTRY, edgecolor="black", linewidth=0.7, zorder=7)

    res = str(row["Result"])
    rmult = float(row.get("R_Multiple", 0) or 0)
    mfe = float(row.get("MFE_R", 0) or 0)
    ax.set_title(
        f"{sym}  {row['Dir']}  {row.get('Model','')}  |  {res} {rmult:+.2f}R"
        f"  |  H4 {row.get('H4_State','?')}  |  Array {row.get('Array','?')}"
        f"  |  RR {float(row.get('RR',0)):.2f}  |  MFE {mfe:.2f}R"
        f"  |  {len(win)} M15 bars",
        fontsize=11, fontweight="bold", color=(UP if res == "WIN" else DOWN))
    ax.set_ylabel("M15")
    ax.grid(alpha=0.2, linestyle="--")
    date_axis(ax)

    if with_h4:
        axh = axes[1]
        try:
            h4 = load_series(sym, "H4")
            ob_t = pd.to_datetime(row.get("OB_Time"))
            start = ob_t if not pd.isna(ob_t) else anchor - pd.Timedelta(days=5)
            hw = slice_window(h4, start, exit_t, 30 * 240, 6 * 240)
            if hw.empty:
                raise ValueError("no H4 bars in window")
            draw_candles(axh, hw)
            hline(axh, entry, C_ENTRY, "E")
            hline(axh, sl, C_SL, "SL")
            vmark(axh, ob_t, "#8c564b", "POI")
            vmark(axh, row.get("Departure_Time"), "#17becf", "DEP")
            axh.set_ylabel("H4")
            axh.grid(alpha=0.2, linestyle="--")
            date_axis(axh)
        except Exception as exc:
            axh.text(0.5, 0.5, f"H4 unavailable: {type(exc).__name__}",
                     ha="center", va="center", transform=axh.transAxes, fontsize=9)
            axh.set_xticks([]); axh.set_yticks([])

    footer = (f"OB {fmt_time(row.get('OB_Time'))}   DEP {fmt_time(row.get('Departure_Time'))}"
              f"   SWEEP {fmt_time(row.get('Sweep_Time'))}   CISD {fmt_time(cisd_t)}\n"
              f"FILL {fmt_time(entry_t)}   EXIT {fmt_time(exit_t)}"
              f"   Duration {float(row.get('Duration_H',0) or 0):.1f}h"
              f"   Risk {float(row.get('Risk',0)):.5f}   ID {row.get('Signal_ID','')}")
    fig.text(0.012, 0.008, footer, fontsize=7.5, family="monospace", va="bottom")
    fig.tight_layout(rect=(0, 0.045, 1, 1))

    stamp = entry_t.strftime("%Y%m%d-%H%M")
    sid = str(row.get("Signal_ID", "na")).replace("/", "_")
    fname = f"{res}_{sym}_{row['Dir']}_{stamp}_{sid}.png"
    fig.savefig(out_dir / fname, dpi=110)
    plt.close(fig)
    return fname


# ============================================================
# CONTACT SHEET
# ============================================================
def contact_sheet(rows, out_dir: Path, cols: int, pre: int, post: int, tag: str):
    if not rows:
        return None
    n = len(rows)
    cols = max(1, min(cols, n))
    nrows = int(np.ceil(n / cols))
    fig, axes = plt.subplots(nrows, cols, figsize=(cols * 4.6, nrows * 3.1),
                             squeeze=False)
    for k, row in enumerate(rows):
        ax = axes[k // cols][k % cols]
        try:
            m15 = load_series(str(row["Symbol"]), "M15")
            et = pd.to_datetime(row.get("Entry_Time"))
            xt = pd.to_datetime(row.get("Exit_Time"))
            ct = pd.to_datetime(row.get("CISD_Time"))
            if pd.isna(xt):
                xt = et + pd.Timedelta(hours=6)
            anchor = ct if not pd.isna(ct) else et
            dur = max(0.0, (xt - anchor).total_seconds() / 60.0)
            win = slice_window(m15, anchor, xt, pre * 15, dur + post * 15)
            if win.empty:
                raise ValueError("no bars")
            draw_candles(ax, win, width_frac=0.7)
            for price, col in ((float(row["Entry"]), C_ENTRY),
                               (float(row["SL"]), C_SL),
                               (float(row["TP"]), C_TP)):
                ax.axhline(price, color=col, linewidth=0.8, alpha=0.9)
            ax.scatter([float(xnums([et])[0])], [float(row["Entry"])],
                       marker="^" if str(row["Dir"]).upper() == "BULLISH" else "v",
                       s=45, color=C_ENTRY, edgecolor="black", linewidth=0.4, zorder=7)
            res = str(row["Result"])
            ax.set_title(f"{row['Symbol']} {str(row['Dir'])[:4]} {res} "
                         f"{float(row.get('R_Multiple',0)):+.1f}R | "
                         f"{str(row.get('H4_State','?'))[:4]} | "
                         f"MFE {float(row.get('MFE_R',0)):.1f}",
                         fontsize=7.5, color=(UP if res == "WIN" else DOWN))
            ax.tick_params(labelsize=6)
            date_axis(ax, minticks=2, maxticks=4, concise=False)
        except Exception as exc:
            ax.text(0.5, 0.5, f"{row.get('Symbol','?')}\n{type(exc).__name__}",
                    ha="center", va="center", transform=ax.transAxes, fontsize=7)
            ax.set_xticks([]); ax.set_yticks([])
    for k in range(n, nrows * cols):
        axes[k // cols][k % cols].axis("off")
    fig.suptitle(f"Trade contact sheet - {tag}  ({n} trades)",
                 fontsize=12, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    name = f"_sheet_{tag}.png"
    fig.savefig(out_dir / name, dpi=105)
    plt.close(fig)
    return name


def equity_chart(df, out_dir: Path):
    if "Balance_After" not in df.columns:
        return None
    d = df.dropna(subset=["Balance_After"]).copy()
    if d.empty:
        return None
    d["Entry_Time"] = pd.to_datetime(d["Entry_Time"])
    d = d.sort_values("Entry_Time")
    bal = d["Balance_After"].astype(float).to_numpy()
    x = xnums(d["Entry_Time"])
    peak = np.maximum.accumulate(bal)
    dd = (bal - peak) / peak * 100

    fig, (a1, a2) = plt.subplots(2, 1, figsize=(14, 7),
                                 gridspec_kw={"height_ratios": [2, 1]}, sharex=True)
    a1.plot(x, bal, color="#1f77b4", linewidth=1.5)
    a1.plot(x, peak, color="#999999", linewidth=0.9, linestyle="--")
    a1.fill_between(x, bal, peak, color=C_SL, alpha=0.12)
    for xi, bi, res in zip(x, bal, d["Result"]):
        a1.scatter([xi], [bi], s=18, color=(UP if res == "WIN" else DOWN), zorder=5)
    a1.set_ylabel("Balance")
    a1.set_title("Equity curve and drawdown", fontsize=11, fontweight="bold")
    a1.grid(alpha=0.25, linestyle="--")
    date_axis(a1)
    a2.fill_between(x, dd, 0, color=C_SL, alpha=0.35)
    a2.plot(x, dd, color=C_SL, linewidth=1.0)
    a2.set_ylabel("Drawdown %")
    a2.grid(alpha=0.25, linestyle="--")
    date_axis(a2)
    fig.tight_layout()
    fig.savefig(out_dir / "_equity.png", dpi=110)
    plt.close(fig)
    return "_equity.png"


# ============================================================
# MAIN
# ============================================================
def main():
    ap = argparse.ArgumentParser(description="Render backtest trades as charts.")
    ap.add_argument("--from", dest="source", default=None)
    ap.add_argument("--result", default=None)
    ap.add_argument("--symbol", default=None)
    ap.add_argument("--dir", default=None)
    ap.add_argument("--regime", default=None)
    ap.add_argument("--model", default=None)
    ap.add_argument("--max-mfe", type=float, default=None,
                    help="Disease A: MFE_R <= this (never ran in favour)")
    ap.add_argument("--min-mfe", type=float, default=None,
                    help="Disease B: MFE_R >= this (gave back profit)")
    ap.add_argument("--sort", default="time", choices=["time", "r", "mfe", "symbol"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--pre", type=int, default=80)
    ap.add_argument("--post", type=int, default=32)
    ap.add_argument("--pad-pre-days", type=int, default=14)
    ap.add_argument("--pad-post-days", type=int, default=7)
    ap.add_argument("--no-h4", action="store_true")
    ap.add_argument("--no-sheet", action="store_true")
    ap.add_argument("--no-equity", action="store_true")
    ap.add_argument("--sheet-cols", type=int, default=4)
    ap.add_argument("--sheet-max", type=int, default=48)
    ap.add_argument("--equity", action="store_true")
    args = ap.parse_args()

    run = resolve_run(args.source)
    trades_path = run / "trades.csv"
    if not trades_path.exists():
        raise SystemExit(f"No trades.csv in {run}")
    df_all = pd.read_csv(trades_path)
    if df_all.empty:
        raise SystemExit("trades.csv is empty - nothing to chart.")

    w0, w1 = run_window(run, df_all)
    set_window(w0, w1, args.pad_pre_days, args.pad_post_days)

    df = df_all
    total = len(df)
    if args.result:
        df = df[df["Result"].astype(str).str.upper() == args.result.upper()]
    if args.symbol:
        toks = [t.strip().upper() for t in args.symbol.split(",") if t.strip()]
        df = df[df["Symbol"].astype(str).str.upper().isin(toks)]
    if args.dir:
        df = df[df["Dir"].astype(str).str.upper() == args.dir.upper()]
    if args.regime:
        df = df[df["H4_State"].astype(str).str.upper() == args.regime.upper()]
    if args.model:
        df = df[df["Model"].astype(str).str.upper() == args.model.upper()]
    if args.max_mfe is not None:
        df = df[pd.to_numeric(df["MFE_R"], errors="coerce") <= args.max_mfe]
    if args.min_mfe is not None:
        df = df[pd.to_numeric(df["MFE_R"], errors="coerce") >= args.min_mfe]
    if df.empty:
        raise SystemExit("No trades match those filters.")

    keymap = {"time": "Entry_Time", "r": "R_Multiple", "mfe": "MFE_R", "symbol": "Symbol"}
    key = keymap[args.sort]
    df = df.copy()
    if key == "Entry_Time":
        df["_k"] = pd.to_datetime(df[key])
    elif key == "Symbol":
        df["_k"] = df[key].astype(str)
    else:
        df["_k"] = pd.to_numeric(df[key], errors="coerce")
    df = df.sort_values("_k").drop(columns=["_k"])
    if args.limit > 0:
        df = df.head(args.limit)

    out_dir = run / "charts"
    out_dir.mkdir(parents=True, exist_ok=True)

    tag_parts = [args.result or "all"]
    if args.max_mfe is not None:
        tag_parts.append(f"diseaseA_mfe{args.max_mfe:g}")
    if args.min_mfe is not None:
        tag_parts.append(f"diseaseB_mfe{args.min_mfe:g}")
    if args.dir:
        tag_parts.append(args.dir.lower())
    if args.regime:
        tag_parts.append(f"h4{args.regime.lower()}")
    if args.symbol:
        tag_parts.append(args.symbol.lower().replace(",", "-"))
    tag = "_".join(tag_parts)

    print("=" * 74)
    print(f"Run      : {run.name}")
    print(f"Provider : {provider_name()}  (LIVE fetch, no cache)")
    print(f"Window   : {w0:%Y-%m-%d} .. {w1:%Y-%m-%d} "
          f"(+{args.pad_pre_days}d / +{args.pad_post_days}d pad)")
    print(f"Trades   : {len(df)} of {total}")
    print(f"Output   : {out_dir}")
    print("=" * 74)

    made, index = [], []
    try:
        for i, (_, row) in enumerate(df.iterrows(), 1):
            fname = chart_one(row, out_dir, args.pre, args.post, not args.no_h4)
            if fname:
                made.append(fname)
                index.append({
                    "file": fname, "Symbol": row.get("Symbol"), "Dir": row.get("Dir"),
                    "Result": row.get("Result"), "R_Multiple": row.get("R_Multiple"),
                    "MFE_R": row.get("MFE_R"), "H4_State": row.get("H4_State"),
                    "Array": row.get("Array"), "RR": row.get("RR"),
                    "Entry_Time": row.get("Entry_Time"),
                    "Duration_H": row.get("Duration_H"), "Signal_ID": row.get("Signal_ID")})
                print(f"  [{i:>3}/{len(df)}] {fname}")

        if index:
            pd.DataFrame(index).to_csv(out_dir / "index.csv", index=False)

        if not args.no_sheet:
            sheet = contact_sheet(df.head(args.sheet_max).to_dict("records"),
                                  out_dir, args.sheet_cols, args.pre, args.post, tag)
            if sheet:
                print(f"  contact sheet -> {sheet}")

        if args.equity or not args.no_equity:
            eq = equity_chart(df_all, out_dir)
            if eq:
                print(f"  equity curve  -> {eq}")
    finally:
        try:
            shutdown_data()
        except Exception:
            pass

    print("=" * 74)
    print(f"Wrote {len(made)} charts + index.csv")
    print("=" * 74)


if __name__ == "__main__":
    main()