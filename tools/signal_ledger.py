"""tools/signal_ledger.py

Signal outcome ledger. NOT a P&L statement.

WHY IT IS NOT P&L
-----------------
This is a signal bot (ADR-010). It emits alerts; the user places trades
manually. There are no fills, no lot sizes, no broker confirmations, and
no spread / commission / slippage. The only honest unit is R - the
multiple of the structural stop distance.

WHY signals.csv AND NOT trades.csv
----------------------------------
trades.csv holds only what the portfolio simulation TOOK, after the
correlation block and the concurrency cap. The live bot enforces neither.
It also omits every signal that never filled. A MISS (target reached
before entry) and a DEAD (H4 invalidation) both cost 0R but they are real
alerts you would have received. Reading trades.csv hides ~20-25% of the
stream and flatters the result.

OUTCOMES
--------
WIN   filled, target hit          +RR
LOSS  filled, stop hit            -1R
MISS  target hit BEFORE fill       0R  (no position)
DEAD  H4 closed beyond the zone    0R  (no position)
OPEN  filled, unresolved at end    0R  (excluded from R stats)

THE GRAPH
---------
Cumulative R, ordered by EXIT time (when R is realised). Sizing-independent:
a 14-loss streak is -14R whether you risk $250 or 0.5%. Two curves are drawn
when Took_Trade is present:
  ALL SIGNALS      every alert, no portfolio constraints
  PORTFOLIO-TAKEN  the subset the simulation allowed
Panel 2 is drawdown in R, not percent. Panel 3 is per-symbol net R.
The grey rug on panel 1 marks MISS/DEAD alerts - real signals that moved
the curve by nothing.

NO NETWORK. Reads the CSV only. Instant.

    python tools/signal_ledger.py
    python tools/signal_ledger.py --from 20261203-093729_foj_full28_corr_off
    python tools/signal_ledger.py --risk 250     # hypothetical currency
    python tools/signal_ledger.py --no-chart
"""
from __future__ import annotations

import sys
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

REPORTS = PROJECT_ROOT / "reports" / "backtests"

UP = "#26a69a"
DOWN = "#ef5350"
C_ALL = "#1f77b4"
C_TAKEN = "#ff7f0e"
C_GREY = "#9e9e9e"

OUTCOME = {
    "WIN": "WIN",
    "LOSS": "LOSS",
    "EXPIRED_TARGET": "MISS",
    "EXPIRED_INVALIDATED": "DEAD",
    "OPEN": "OPEN",
    "NO_DATA": "NO_DATA",
}


def resolve_run(source):
    if source:
        p = Path(source)
        if not p.is_absolute():
            p = REPORTS / source
        if p.exists():
            return p
        raise SystemExit(f"Run not found: {p}")
    cands = [d for d in REPORTS.glob("*")
             if d.is_dir() and (d / "signals.csv").exists()]
    if not cands:
        cands = [d for d in REPORTS.glob("*")
                 if d.is_dir() and (d / "trades.csv").exists()]
    if not cands:
        raise SystemExit(f"No run with signals.csv under {REPORTS}")
    return sorted(cands, key=lambda d: d.name)[-1]


def load(run: Path):
    sig = run / "signals.csv"
    if sig.exists():
        return pd.read_csv(sig), "signals.csv (every alert)"
    tr = run / "trades.csv"
    if tr.exists():
        print("WARNING: signals.csv absent - falling back to trades.csv.")
        print("         Misses and invalidations are NOT in this file.")
        return pd.read_csv(tr), "trades.csv (taken trades only - partial)"
    raise SystemExit(f"{run.name}: no signals.csv or trades.csv")


def taken_subset(df: pd.DataFrame) -> pd.DataFrame:
    if "Took_Trade" not in df.columns:
        return df.iloc[0:0]
    return df[df["Took_Trade"].astype(str).str.lower().isin(["true", "1"])]


def stats(g: pd.DataFrame) -> dict:
    oc = g["Outcome"]
    w = int((oc == "WIN").sum())
    l = int((oc == "LOSS").sum())
    nf = w + l
    n = int(len(g))
    gross = float(g.loc[g["R_Multiple"] > 0, "R_Multiple"].sum())
    net = gross - l
    return {
        "Signals": n,
        "Filled": nf,
        "W": w,
        "L": l,
        "Win%": round(100.0 * w / nf, 1) if nf else 0.0,
        "Fill%": round(100.0 * nf / n, 1) if n else 0.0,
        "Miss": int((oc == "MISS").sum()),
        "Dead": int((oc == "DEAD").sum()),
        "Open": int((oc == "OPEN").sum()),
        "NetR": round(net, 2),
        "PF": (round(gross / l, 2) if l else None),
        "R/fill": round(net / nf, 3) if nf else 0.0,
        "R/sig": round(net / n, 3) if n else 0.0,
    }


_COLS = ["Signals", "Filled", "W", "L", "Win%", "Fill%",
         "Miss", "Dead", "Open", "NetR", "PF", "R/fill", "R/sig"]


def render(rows: list[tuple[str, dict]], label_w: int = 26) -> list[str]:
    head = f"{'':<{label_w}}" + "".join(f"{c:>9}" for c in _COLS)
    out = [head, "-" * len(head)]
    for name, s in rows:
        line = f"{str(name)[:label_w]:<{label_w}}"
        for c in _COLS:
            v = s[c]
            txt = ("n/a" if s["Filled"] == 0 else "inf") if (c == "PF" and v is None) else (
                f"{v:.2f}" if isinstance(v, float) else str(v))
            line += f"{txt:>9}"
        out.append(line)
    return out


def grouped(df: pd.DataFrame, key, label_w: int) -> list[str]:
    rows = []
    for name, g in df.groupby(key):
        nm = name if isinstance(name, str) else " | ".join(map(str, name))
        rows.append((nm, stats(g)))
    rows.sort(key=lambda r: r[1]["NetR"], reverse=True)
    return render(rows, label_w)


def _filled_curve(df: pd.DataFrame):
    """(times, cumulative R) ordered by EXIT time. Empty if nothing filled."""
    f = df[df["Outcome"].isin(["WIN", "LOSS"])].copy()
    if f.empty:
        return None, None, None
    f["_t"] = pd.to_datetime(f["Exit_Time"], errors="coerce")
    f = f.dropna(subset=["_t"]).sort_values("_t")
    if f.empty:
        return None, None, None
    r = f["R_Multiple"].astype(float).cumsum().to_numpy()
    return f["_t"].to_numpy(), r, f


def r_curve(df: pd.DataFrame) -> list[str]:
    times, r, f = _filled_curve(df)
    if r is None:
        return ["No filled signals."]
    peak = np.maximum.accumulate(r)
    dd = r - peak
    lines = [
        f"Realised R (ordered by exit): {r[-1]:+.2f}R",
        f"Peak R: {peak.max():+.2f}R   Trough R: {r.min():+.2f}R",
        (f"Max drawdown: {dd.min():.2f}R  "
         f"({abs(dd.min()) / peak.max() * 100:.1f}% of peak R)")
        if peak.max() > 0 else f"Max drawdown: {dd.min():.2f}R",
    ]
    streak = worst = 0
    for oc in f["Outcome"]:
        if oc == "LOSS":
            streak += 1
            worst = max(worst, streak)
        else:
            streak = 0
    lines.append(f"Longest loss streak: {worst} consecutive (= -{worst}R)")
    return lines


# ============================================================
# GRAPH
# ============================================================
def make_chart(df: pd.DataFrame, run_name: str, out_path: Path):
    times, r, f = _filled_curve(df)
    if r is None:
        print("  chart skipped: no filled signals")
        return None

    x = mdates.date2num(pd.DatetimeIndex(times).to_pydatetime())
    peak = np.maximum.accumulate(r)
    dd = r - peak

    by_sym = (df.groupby("Symbol")["R_Multiple"].sum()
                .sort_values(ascending=True))
    n_sym = max(1, len(by_sym))

    fig = plt.figure(figsize=(15, 8.0 + max(2.0, n_sym * 0.24)))
    gs = fig.add_gridspec(3, 1, height_ratios=[3.0, 1.3, max(2.0, n_sym * 0.24)],
                          hspace=0.28)
    a1 = fig.add_subplot(gs[0])
    a2 = fig.add_subplot(gs[1], sharex=a1)
    a3 = fig.add_subplot(gs[2])

    # ---- panel 1: cumulative R
    a1.plot(x, r, color=C_ALL, linewidth=1.8, label="ALL SIGNALS (cumulative R)")
    a1.plot(x, peak, color=C_GREY, linewidth=0.9, linestyle="--", label="Peak R")
    a1.fill_between(x, r, peak, color=DOWN, alpha=0.12)
    a1.axhline(0, color="black", linewidth=0.7, alpha=0.5)

    tk = taken_subset(df)
    if len(tk):
        tt, tr, _ = _filled_curve(tk)
        if tr is not None:
            tx = mdates.date2num(pd.DatetimeIndex(tt).to_pydatetime())
            a1.plot(tx, tr, color=C_TAKEN, linewidth=1.4, linestyle="-.",
                    label=f"PORTFOLIO-TAKEN ({tr[-1]:+.1f}R)")

    for xi, ri, oc in zip(x, r, f["Outcome"]):
        a1.scatter([xi], [ri], s=16, zorder=5,
                   color=(UP if oc == "WIN" else DOWN))

    # rug: alerts that produced NO R (miss / dead)
    unf = df[df["Outcome"].isin(["MISS", "DEAD"])].copy()
    if len(unf):
        unf["_t"] = pd.to_datetime(unf["CISD_Time"], errors="coerce")
        unf = unf.dropna(subset=["_t"])
        if len(unf):
            ux = mdates.date2num(pd.DatetimeIndex(unf["_t"]).to_pydatetime())
            ymin = float(min(r.min(), 0.0))
            a1.plot(ux, np.full(len(ux), ymin), "|", color=C_GREY,
                    markersize=9, alpha=0.7,
                    label=f"MISS/DEAD alerts ({len(unf)}, 0R)")

    st = stats(df)
    a1.set_title(
        f"Cumulative R — {run_name}\n"
        f"{st['Filled']} filled of {st['Signals']} signals | "
        f"{st['W']}W/{st['L']}L ({st['Win%']:.1f}%) | "
        f"net {r[-1]:+.2f}R | max DD {dd.min():.2f}R | "
        f"PF {'inf' if st['PF'] is None else st['PF']:.2f}",
        fontsize=12, fontweight="bold")
    a1.set_ylabel("Cumulative R")
    a1.grid(alpha=0.25, linestyle="--")
    a1.legend(loc="upper left", fontsize=8)

    # ---- panel 2: drawdown in R
    a2.fill_between(x, dd, 0, color=DOWN, alpha=0.35)
    a2.plot(x, dd, color=DOWN, linewidth=1.0)
    a2.axhline(0, color="black", linewidth=0.7, alpha=0.5)
    a2.set_ylabel("Drawdown (R)")
    a2.grid(alpha=0.25, linestyle="--")
    worst = float(dd.min())
    a2.axhline(worst, color=DOWN, linewidth=0.8, linestyle=":", alpha=0.8)
    a2.text(0.998, worst, f" max {worst:.2f}R ",
            transform=a2.get_yaxis_transform(), ha="right", va="bottom",
            fontsize=8, color=DOWN)

    for ax in (a1, a2):
        loc = mdates.AutoDateLocator(minticks=4, maxticks=10)
        ax.xaxis.set_major_locator(loc)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(loc))
    a2.set_xlabel("Exit time (R realised)")

    # ---- panel 3: per-symbol net R
    vals = by_sym.to_numpy(dtype=float)
    cols = [UP if v > 0 else (DOWN if v < 0 else C_GREY) for v in vals]
    ypos = np.arange(len(vals))
    a3.barh(ypos, vals, color=cols, edgecolor="black", linewidth=0.4, alpha=0.9)
    a3.set_yticks(ypos)
    a3.set_yticklabels(by_sym.index, fontsize=8)
    a3.axvline(0, color="black", linewidth=0.8)
    a3.set_xlabel("Net R (all signals, including 0R misses)")
    a3.set_title("Per-symbol contribution — concentration check",
                 fontsize=11, fontweight="bold")
    a3.grid(axis="x", alpha=0.25, linestyle="--")
    for yi, v in zip(ypos, vals):
        a3.text(v + (0.3 if v >= 0 else -0.3), yi, f"{v:+.1f}",
                va="center", ha="left" if v >= 0 else "right", fontsize=7)

    top = float(vals[-1]) if len(vals) else 0.0
    total = float(vals.sum())
    if total > 0 and top > 0:
        a3.text(0.99, 0.02,
                f"top symbol = {top / total * 100:.0f}% of net R",
                transform=a3.transAxes, ha="right", va="bottom", fontsize=9,
                bbox=dict(boxstyle="round,pad=0.3", facecolor="#fff3cd",
                          edgecolor="none", alpha=0.9))

    fig.savefig(out_path, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return out_path.name


def main():
    ap = argparse.ArgumentParser(description="Signal outcome ledger (R, not P&L).")
    ap.add_argument("--from", dest="source", default=None)
    ap.add_argument("--risk", type=float, default=None,
                    help="Hypothetical flat risk per signal, for a currency column")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--no-chart", action="store_true")
    args = ap.parse_args()

    run = resolve_run(args.source)
    df, src = load(run)
    if df.empty:
        raise SystemExit("No rows.")

    df["Outcome"] = df["Result"].astype(str).str.upper().map(OUTCOME).fillna("OTHER")
    df["R_Multiple"] = pd.to_numeric(df["R_Multiple"], errors="coerce").fillna(0.0)
    if args.risk:
        df["Hypothetical_Cash"] = df["R_Multiple"] * float(args.risk)

    taken = taken_subset(df)

    L = []
    L.append("=" * 118)
    L.append(f"SIGNAL LEDGER   run {run.name}")
    L.append(f"Source: {src}")
    L.append("Unit: R (multiple of structural stop). NOT P&L - signal bot, manual execution.")
    L.append("No spread, commission or slippage. Fills are chart touches, not broker fills.")
    if args.risk:
        L.append(f"Hypothetical cash column at flat {args.risk:,.2f} per signal - ILLUSTRATIVE ONLY.")
    L.append("=" * 118)
    L.append("")
    L.append("OUTCOME MIX")
    mix = df["Outcome"].value_counts()
    for k in ["WIN", "LOSS", "MISS", "DEAD", "OPEN", "NO_DATA", "OTHER"]:
        if k in mix:
            L.append(f"  {k:<8} {int(mix[k]):>5}   ({100.0*mix[k]/len(df):.1f}%)")
    L.append("")
    L.append("ALL SIGNALS  (every alert, no portfolio constraints)")
    L += render([("TOTAL", stats(df))])
    L.append("")
    if len(taken):
        L.append("PORTFOLIO-TAKEN  (simulation subset: correlation + concurrency cap)")
        L += render([("TAKEN", stats(taken))])
        L.append("")
    L.append("BY SYMBOL  (all signals)")
    L += grouped(df, "Symbol", 12)
    L.append("")
    L.append("BY DIRECTION")
    L += grouped(df, "Dir", 12)
    L.append("")
    L.append("BY H4 REGIME")
    L += grouped(df, "H4_State", 12)
    L.append("")
    L.append("BY DIRECTION x REGIME")
    L += grouped(df, ["Dir", "H4_State"], 26)
    L.append("")
    if "Array" in df.columns:
        L.append("BY ARRAY")
        L += grouped(df, "Array", 12)
        L.append("")
    L.append("R CURVE  (all signals)")
    L += r_curve(df)
    L.append("")

    filled = df[df["Outcome"].isin(["WIN", "LOSS"])]
    if len(filled):
        cols = [c for c in ["Symbol", "Dir", "Outcome", "R_Multiple", "MFE_R",
                            "H4_State", "Entry", "SL", "TP", "CISD_Time",
                            "Entry_Time", "Exit_Time", "Signal_ID"] if c in filled.columns]
        srt = filled.sort_values("R_Multiple", ascending=False)
        L.append(f"BEST {args.top} SIGNALS")
        L.append(srt.head(args.top)[cols].to_string(index=False))
        L.append("")
        L.append(f"WORST {args.top} SIGNALS")
        L.append(srt.tail(args.top)[cols].to_string(index=False))
        L.append("")

    txt = run / "signal_ledger.txt"
    txt.write_text("\n".join(L), encoding="utf-8")
    flat_cols = [c for c in ["Signal_ID", "Symbol", "Dir", "Model", "H4_State",
                             "Array", "Outcome", "Result", "R_Multiple", "MFE_R",
                             "RR", "Entry", "SL", "TP", "CISD_Time", "Entry_Time",
                             "Exit_Time", "Duration_H", "Took_Trade", "Skip_Reason",
                             "Hypothetical_Cash"] if c in df.columns]
    csv = run / "signal_ledger.csv"
    df[flat_cols].to_csv(csv, index=False)

    print("\n".join(L))
    print("=" * 118)
    print(f"Ledger -> {txt}")
    print(f"Flat   -> {csv}")

    if not args.no_chart:
        png = make_chart(df, run.name, run / "signal_ledger.png")
        if png:
            print(f"Chart  -> {run / png}")

if __name__ == "__main__":
    main()
