"""tools/trades_report.py

Human-readable trade report. Candles fetched LIVE from MT5 (cache retired).

    python tools/trades_report.py --compact
    python tools/trades_report.py --result LOSS --sort mfe
    python tools/trades_report.py --dir BULLISH --regime BULLISH

LIFECYCLE — DEPARTURE AND MITIGATION ARE NOT THE SAME EVENT
----------------------------------------------------------
  H4 OB candle    the anchor candle the zone is built from
  H4 Confirmation close beyond the swing -> the POI becomes valid
  H4 DEPARTURE    price left the zone ENTIRELY (bull: low > ob.high)
  H4 MITIGATION   price RETURNED into the zone (bull: low < ob.high).
                  Diagnostic only; an H4 return is NOT required to progress.
  H1 MITIGATION   first H1 touch after the departure gate. This is where the
                  cascading-anchor state machine actually starts.
  H1 Sweep        the frozen anchor is crossed
  M15 CISD        delivery flips
  Fill / Exit     the order and its outcome
  H4 Invalidation close-only beyond the far side; knowable at that bar +4h

Runs made before these columns existed show 'not persisted' for the new
rows. Re-run the backtest to populate them.
"""
from __future__ import annotations

import sys
import json
import argparse
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd

import strategy.config as cfg
from data.market_data import initialize_data, shutdown_data, get_candles

REPORTS = PROJECT_ROOT / "reports" / "backtests"

try:
    from strategy.pipeline import _effective_pip_size
except Exception:
    def _effective_pip_size(symbol: str, ref_price=None) -> float:
        s = str(symbol).upper()
        if s.endswith("JPY"):
            return 0.01
        if s.startswith("XAU"):
            return 0.1
        if s.startswith("XAG"):
            return 0.001
        return 0.0001

_CHUNK_DAYS = {
    "M1": 7, "M5": 30, "M15": 120, "M30": 240,
    "H1": 365, "H4": 1200, "D1": 4000, "W1": 8000, "MN1": 20000,
}

_SERIES: dict[tuple[str, str], pd.DataFrame | None] = {}
_WINDOW = None
_READY = False

# Columns added when departure/mitigation were separated.
NEW_COLS = ("OB_High", "OB_Low", "Confirmation_Time", "Mitigation_Time",
            "H1_Mitigation_Time", "Sweep_Level", "CISD_Level", "Invalidation_Time")


def provider_name() -> str:
    return str(getattr(cfg, "DATA_PROVIDER", "mt5")).lower()


def _ensure_ready() -> None:
    global _READY
    if not _READY:
        initialize_data()
        _READY = True


def set_window(start, end, pad_pre_days: int = 14, pad_post_days: int = 7) -> None:
    global _WINDOW
    _WINDOW = (pd.Timestamp(start) - pd.Timedelta(days=pad_pre_days),
               pd.Timestamp(end) + pd.Timedelta(days=pad_post_days))


def run_window(run: Path, df: pd.DataFrame):
    mp = run / "meta.json"
    if mp.exists():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
            w = meta.get("window") or []
            if len(w) == 2:
                return pd.Timestamp(w[0]), pd.Timestamp(w[1])
        except Exception:
            pass
    cols = [c for c in ("OB_Time", "Entry_Time", "Exit_Time") if c in df.columns]
    if cols:
        s = pd.concat([pd.to_datetime(df[c], errors="coerce") for c in cols])
        return s.min(), s.max()
    raise SystemExit("Cannot determine run window.")


def load_series(symbol: str, tf: str):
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
        _SERIES[key] = None
        return None

    df = pd.concat(parts, ignore_index=True)
    df["time"] = pd.to_datetime(df["time"])
    df = (df.drop_duplicates(subset=["time"], keep="last")
            .sort_values("time").reset_index(drop=True))
    _SERIES[key] = df
    print(f"  fetched {key[0]} {key[1]}: {len(df)} bars")
    return df


def bar_at(df, t):
    if df is None or df.empty or t is None or pd.isna(t):
        return None, False
    ts = pd.Timestamp(t)
    hit = df[df["time"] == ts]
    if not hit.empty:
        return hit.iloc[0], True
    prior = df[df["time"] <= ts]
    if prior.empty:
        return None, False
    return prior.iloc[-1], False


def decimals_for(pip: float) -> int:
    if pip >= 0.1:
        return 2
    if pip >= 0.01:
        return 3
    return 5


def has(row, col) -> bool:
    return col in row.index and pd.notna(row.get(col))


def fmt_t(t) -> str:
    if t is None or pd.isna(t):
        return "-".ljust(18)
    return pd.Timestamp(t).strftime("%d-%b-%Y %H:%M")


def fmt_p(v, dec: int) -> str:
    if v is None or pd.isna(v):
        return "n/a".rjust(dec + 4)
    return f"{float(v):.{dec}f}"


def ohlc_str(row, exact: bool, dec: int, missing="n/a (no bar)") -> str:
    if row is None:
        return missing
    mark = "" if exact else "~"
    return (f"{mark}O {fmt_p(row['open'], dec)}  "
            f"H {fmt_p(row['high'], dec)}  "
            f"L {fmt_p(row['low'], dec)}  "
            f"C {fmt_p(row['close'], dec)}")


def gap_str(a, b) -> str:
    if a is None or b is None or pd.isna(a) or pd.isna(b):
        return "-"
    h = (pd.Timestamp(b) - pd.Timestamp(a)).total_seconds() / 3600.0
    return f"{h:+.1f}h"


def resolve_run(source):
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


def build_block(row, idx: int) -> str:
    sym = str(row["Symbol"]).upper()
    dirn = str(row["Dir"]).upper()
    res = str(row["Result"]).upper()
    entry = float(row["Entry"])
    sl = float(row["SL"])
    tp = float(row["TP"])
    risk = float(row.get("Risk", abs(entry - sl)) or abs(entry - sl))
    pip = _effective_pip_size(sym, entry)
    dec = decimals_for(pip)

    def T(col):
        return pd.to_datetime(row.get(col), errors="coerce") if has(row, col) else pd.NaT

    t_ob   = T("OB_Time")
    t_conf = T("Confirmation_Time")
    t_dep  = T("Departure_Time")
    t_mit  = T("Mitigation_Time")
    t_h1m  = T("H1_Mitigation_Time")
    t_sw   = T("Sweep_Time")
    t_ci   = T("CISD_Time")
    t_fill = T("Entry_Time")
    t_exit = T("Exit_Time")
    t_inv  = T("Invalidation_Time")

    h4 = load_series(sym, "H4")
    h1 = load_series(sym, "H1")
    m15 = load_series(sym, "M15")

    b_ob,  x_ob  = bar_at(h4, t_ob)
    b_cf,  x_cf  = bar_at(h4, t_conf)
    b_dep, x_dep = bar_at(h4, t_dep)
    b_mit, x_mit = bar_at(h4, t_mit)
    b_h1m, x_h1m = bar_at(h1, t_h1m)
    b_sw,  x_sw  = bar_at(h1, t_sw)
    b_ci,  x_ci  = bar_at(m15, t_ci)
    b_inv, x_inv = bar_at(h4, t_inv)

    NP = "not persisted (re-run backtest)"

    rm = float(row.get("R_Multiple", 0) or 0)
    mfe = float(row.get("MFE_R", 0) or 0)
    rr = float(row.get("RR", 0) or 0)
    dur = float(row.get("Duration_H", 0) or 0)
    bal = row.get("Balance_After")
    exit_price = tp if res == "WIN" else sl if res == "LOSS" else None

    W = 100
    o = []
    o.append("=" * W)
    o.append(f"#{idx:03d}  {sym:<8} {dirn:<8} {str(row.get('Model','')):<16}"
             f"{res:<6} {rm:+.2f}R")
    o.append(f"      H4 regime {str(row.get('H4_State','?')):<9}"
             f"Array {str(row.get('Array','?')):<7}"
             f"RR {rr:.2f}   MFE {mfe:.2f}R")
    o.append("-" * W)
    o.append("  EVENT TIMELINE (UTC)            bar OHLC from MT5")
    o.append(f"    H4 OB candle      {fmt_t(t_ob)}   {ohlc_str(b_ob, x_ob, dec)}")
    if has(row, "OB_Low") and has(row, "OB_High"):
        kind = row.get("OB_Type") or "?"
        o.append(f"       zone           {fmt_p(row['OB_Low'], dec)} - "
                 f"{fmt_p(row['OB_High'], dec)}   ({kind})")
    else:
        o.append(f"       zone           {NP}")

    o.append(f"    H4 Confirmation   {fmt_t(t_conf)}   "
             f"{ohlc_str(b_cf, x_cf, dec, NP if pd.isna(t_conf) else 'n/a (no bar)')}")
    o.append(f"    H4 DEPARTURE      {fmt_t(t_dep)}   {ohlc_str(b_dep, x_dep, dec)}")
    o.append(f"       (price LEFT the zone entirely)")
    o.append(f"    H4 MITIGATION     {fmt_t(t_mit)}   "
             f"{ohlc_str(b_mit, x_mit, dec, NP if pd.isna(t_mit) else 'never returned')}")
    o.append(f"       (price RETURNED into the zone - diagnostic, not required)")
    o.append(f"    H1 MITIGATION     {fmt_t(t_h1m)}   "
             f"{ohlc_str(b_h1m, x_h1m, dec, NP if pd.isna(t_h1m) else 'n/a (no bar)')}")
    o.append(f"       (first H1 touch after departure gate - anchor starts here)")
    o.append(f"    H1 Sweep          {fmt_t(t_sw)}   {ohlc_str(b_sw, x_sw, dec)}")
    if has(row, "Sweep_Level"):
        kind = row.get("Sweep_Kind") or "?"
        o.append(f"       anchor         {fmt_p(row['Sweep_Level'], dec)}   "
                 f"raid {fmt_p(row.get('Sweep_Low'), dec)} - "
                 f"{fmt_p(row.get('Sweep_High'), dec)}   ({kind})")
    o.append(f"    M15 CISD          {fmt_t(t_ci)}   {ohlc_str(b_ci, x_ci, dec)}")
    if has(row, "CISD_Level"):
        o.append(f"       level          {fmt_p(row['CISD_Level'], dec)}")
    o.append(f"    Fill              {fmt_t(t_fill)}   @ {fmt_p(entry, dec)}")
    o.append(f"    Exit              {fmt_t(t_exit)}   @ "
             f"{fmt_p(exit_price, dec) if exit_price is not None else 'n/a'}"
             f"  ({'TP' if res == 'WIN' else 'SL' if res == 'LOSS' else res})")
    if not pd.isna(t_inv):
        o.append(f"    H4 Invalidation   {fmt_t(t_inv)}   {ohlc_str(b_inv, x_inv, dec)}")
        o.append(f"       close-only; knowable at {(t_inv + pd.Timedelta(hours=4)):%d-%b-%Y %H:%M}")
    o.append("")
    o.append("  STAGE LAGS")
    o.append(f"    OB -> Confirm     {gap_str(t_ob, t_conf):>10}"
             f"    Confirm -> Depart {gap_str(t_conf, t_dep):>10}")
    o.append(f"    Depart -> H1 Mit  {gap_str(t_dep, t_h1m):>10}"
             f"    H1 Mit -> Sweep   {gap_str(t_h1m, t_sw):>10}")
    o.append(f"    Sweep -> CISD     {gap_str(t_sw, t_ci):>10}"
             f"    CISD -> Fill      {gap_str(t_ci, t_fill):>10}")
    o.append(f"    Fill -> Exit      {gap_str(t_fill, t_exit):>10}"
             f"    Depart -> H4 Mit  {gap_str(t_dep, t_mit):>10}")
    o.append("-" * W)
    o.append(f"  LEVELS   Entry {fmt_p(entry, dec)}   SL {fmt_p(sl, dec)}"
             f"   TP {fmt_p(tp, dec)}")
    o.append(f"           Risk {fmt_p(risk, dec)}  ({risk / pip:.1f} pips)"
             f"   Reward {abs(tp - entry) / pip:.1f} pips")
    bal_s = f"${float(bal):,.2f}" if bal is not None and not pd.isna(bal) else "-"
    o.append(f"  RESULT   {res} {rm:+.2f}R   Duration {dur:.1f}h"
             f"   Balance after {bal_s}")
    o.append(f"  ID       {row.get('Signal_ID','')}")
    o.append("")
    return "\n".join(o)


def compact_line(row, idx: int) -> str:
    sym = str(row["Symbol"]).upper()
    entry = float(row["Entry"])
    pip = _effective_pip_size(sym, entry)
    dec = decimals_for(pip)

    def T(c):
        return pd.to_datetime(row.get(c), errors="coerce") if has(row, c) else pd.NaT

    return (f"{idx:>3} {sym:<7}{str(row['Dir'])[:4]:<5}"
            f"{str(row['Result']):<5}{float(row.get('R_Multiple',0)):>6.2f}R"
            f"{float(row.get('MFE_R',0)):>6.2f} "
            f"{fmt_t(T('OB_Time'))} {fmt_t(T('Departure_Time'))} "
            f"{fmt_t(T('H1_Mitigation_Time'))} {fmt_t(T('Sweep_Time'))} "
            f"{fmt_t(T('CISD_Time'))} {fmt_t(T('Entry_Time'))}"
            f"{fmt_p(entry,dec):>10}{fmt_p(float(row['SL']),dec):>10}"
            f"{fmt_p(float(row['TP']),dec):>10}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="source", default=None)
    ap.add_argument("--result", default=None)
    ap.add_argument("--symbol", default=None)
    ap.add_argument("--dir", default=None)
    ap.add_argument("--regime", default=None)
    ap.add_argument("--max-mfe", type=float, default=None)
    ap.add_argument("--min-mfe", type=float, default=None)
    ap.add_argument("--sort", default="time", choices=["time", "r", "mfe", "symbol"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--pad-pre-days", type=int, default=14)
    ap.add_argument("--pad-post-days", type=int, default=7)
    args = ap.parse_args()

    run = resolve_run(args.source)
    df_all = pd.read_csv(run / "trades.csv")
    if df_all.empty:
        raise SystemExit("trades.csv is empty.")

    missing = [c for c in NEW_COLS if c not in df_all.columns]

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
    if args.max_mfe is not None:
        df = df[pd.to_numeric(df["MFE_R"], errors="coerce") <= args.max_mfe]
    if args.min_mfe is not None:
        df = df[pd.to_numeric(df["MFE_R"], errors="coerce") >= args.min_mfe]
    if df.empty:
        raise SystemExit("No trades match those filters.")

    keymap = {"time": "Entry_Time", "r": "R_Multiple", "mfe": "MFE_R", "symbol": "Symbol"}
    k = keymap[args.sort]
    df = df.copy()
    df["_k"] = (pd.to_datetime(df[k]) if k == "Entry_Time"
                else df[k].astype(str) if k == "Symbol"
                else pd.to_numeric(df[k], errors="coerce"))
    df = df.sort_values("_k").drop(columns=["_k"])
    if args.limit > 0:
        df = df.head(args.limit)

    print("=" * 78)
    print(f"Run      : {run.name}")
    print(f"Provider : {provider_name()}  (LIVE fetch)")
    print(f"Window   : {w0:%Y-%m-%d} .. {w1:%Y-%m-%d}")
    print(f"Trades   : {len(df)} of {total}")
    if missing:
        print(f"NOTE     : older run, {len(missing)} lifecycle columns absent.")
        print( "           Re-run the backtest to populate them.")
    print("=" * 78)

    try:
        header = [
            "=" * 100,
            f"TRADE REPORT   run {run.name}",
            f"Trades {len(df)} of {total}   provider {provider_name()} (live MT5)",
            "All timestamps UTC. Levels exactly as simulated (no spread/commission).",
            "",
            "DEPARTURE != MITIGATION:",
            "  H4 DEPARTURE  price left the zone entirely.",
            "  H4 MITIGATION price returned into the zone (diagnostic, not required).",
            "  H1 MITIGATION first H1 touch after the departure gate; the anchor",
            "                state machine starts here.",
            "",
            "Bar OHLC is fetched from MT5 at each timestamp. '~' marks a fallback",
            "to the prior bar. Zone/anchor/CISD levels come from the CSV.",
            "=" * 100,
            "",
        ]
        blocks = [build_block(r, i) for i, (_, r) in enumerate(df.iterrows(), 1)]
        (run / "trades_report.txt").write_text(
            "\n".join(header) + "\n".join(blocks), encoding="utf-8")

        chead = (f"{'#':>3} {'Sym':<7}{'Dir':<5}{'Res':<5}{'R':>7}{'MFE':>6} "
                 f"{'OB':<19}{'Depart':<19}{'H1Mit':<19}{'Sweep':<19}"
                 f"{'CISD':<19}{'Fill':<19}"
                 f"{'Entry':>10}{'SL':>10}{'TP':>10}\n" + "-" * 170)
        clines = [compact_line(r, i) for i, (_, r) in enumerate(df.iterrows(), 1)]
        (run / "trades_compact.txt").write_text(
            chead + "\n" + "\n".join(clines) + "\n", encoding="utf-8")
    finally:
        try:
            shutdown_data()
        except Exception:
            pass

    print("=" * 78)
    print(f"Output : {run}")
    print("  trades_report.txt    full lifecycle blocks")
    print("  trades_compact.txt   one line per trade")
    print()
    if args.compact:
        print(chead)
        for line in clines:
            print(line)


if __name__ == "__main__":
    main()