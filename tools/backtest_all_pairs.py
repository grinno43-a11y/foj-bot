from __future__ import annotations
import sys
import io
import csv
import json
import argparse
import logging
from pathlib import Path
from dataclasses import fields as dc_fields
from datetime import datetime
from multiprocessing import Pool, cpu_count
import pandas as pd
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from utils.logger import log
from data.market_data import initialize_data, shutdown_data, get_candles
try:
    from data.market_data import offline_mode
except ImportError:
    def offline_mode() -> bool:
        return False

try:
    from tools.notify import notify
except Exception:
    def notify(kind: str = "complete", label: str = "", enabled: bool = True) -> None:
        pass

import strategy.config as cfg
from strategy.config import (
    H4_SWING_LOOKBACK,
    EXTERNAL_SWING_LOOKBACK, DAILY_REVERSAL_EXPIRY_DAYS,
    MIN_TARGET_RR, MAX_TARGET_RR,
    ALL_PAIRS, MIN_OB_PIPS,
    REGIME_MODE, REGIME_AT, FILTER_BAD_ARRAYS, ALLOW_REVERSAL_OVERRIDE,
    STARTING_BALANCE, RISK_MODE, FIXED_RISK_AMOUNT, RISK_PERCENT,
    DATA_PROVIDER,
    MAX_CONCURRENT_TRADES, CORRELATION_FILTER,
)
from strategy.fractal_structure import FractalStructure, StructureState
from strategy.order_blocks import OBDirection, OrderBlock
from strategy.ob_factory import OB_ENGINES, get_ob_scanner, resolve_engine_name
from strategy.entries import find_m15_entry
from strategy.target import find_h4_range, find_target_liquidity
from strategy.timing import entry_monitoring_bars
from strategy.reversal import detect_reversal_bias
from strategy.pipeline import (
    _state_at, _regime_allows, _find_ultimate_sweep,
    _invalidation_confirmed_at, _effective_pip_size,
    _h1_mitigation_confirmed_at,
)

# ============================================================
# SCHEMA
# ============================================================
FUNNEL_KEYS = [
    "h4_obs", "no_departure", "invalidated_before_departure",
    "trend_filtered", "array_filtered", "no_h4_range",
    "no_h1_sweep", "invalidated_before_cisd", "no_cisd",
    "no_entry", "no_target", "rr_out_of_band", "duplicate_cisd", "signals",
    "expired_target", "expired_invalidated",
    "entered_open", "entered_win", "entered_loss",
]

COUNTER_KEYS = [
    "inval_before_dep", "inval_before_cisd",
    "trend_filtered", "array_filtered", "reversal_overrides",
    "target_rejected", "rr_out_of_band",
    "exp_tp", "exp_inval",
]

SIGNAL_COLUMNS = [
    "Signal_ID", "Symbol", "Dir", "Model", "Array", "H4_State",
    "OB_Time", "OB_Index", "Departure_Time", "Sweep_Time",
    "CISD_Time", "CISD_Index",
    "Entry", "SL", "TP", "Risk", "RR",
    "Result", "Entry_Time", "Exit_Time", "Duration_H", "MFE_R", "R_Multiple",
    "Took_Trade", "Skip_Reason", "Balance_After",
]

ENTERED = ("WIN", "LOSS")
CRYPTO_BASES = {"BTC", "ETH", "LTC", "BCH", "XLM", "ADA", "UNI", "TRX"}

_OB_FIELDS = {f.name for f in dc_fields(OrderBlock)} | set(vars(OrderBlock).keys())
_HAS_DEPARTURE = "departure_time" in _OB_FIELDS

REPORTS_DIR = PROJECT_ROOT / "reports" / "backtests"
INDEX_PATH = PROJECT_ROOT / "reports" / "backtest_index.csv"

# ============================================================
# SYMBOL GROUPS — interactive or --group selection
# Edit the lists below to match exactly what you trade.
# ============================================================
SYMBOL_GROUPS = {
    "A": ("FOREX — 28 majors and crosses", [
        "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
        "EURGBP", "EURJPY", "EURCHF", "EURCAD", "EURAUD", "EURNZD",
        "GBPJPY", "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD",
        "AUDJPY", "NZDJPY", "CADJPY", "CHFJPY",
        "AUDCHF", "AUDCAD", "AUDNZD", "NZDCHF", "NZDCAD", "CADCHF",
    ]),
    "B": ("CRYPTO", ["BTCUSD", "ETHUSD"]),
    "C": ("INDICES", ["NAS100", "SP500", "US30", "GER40", "UK100", "JP225"]),
    "D": ("COMMODITIES", ["XAUUSD", "XAGUSD", "USOIL"]),
}

_GROUP_NAMES = {
    "FOREX": "A", "FX": "A",
    "CRYPTO": "B",
    "INDICES": "C", "INDEX": "C", "INDEXES": "C",
    "COMMODITIES": "D", "COMMODS": "D", "METALS": "D",
    "ALL": "E", "EVERYTHING": "E",
}


def _all_group_symbols():
    out = []
    for _, syms in SYMBOL_GROUPS.items():
        for s in syms[1]:
            if s not in out:
                out.append(s)
    return out


def _group_from_name(name):
    key = _GROUP_NAMES.get(str(name or "").strip().upper())
    if key is None:
        return None
    if key == "E":
        return _all_group_symbols()
    return list(SYMBOL_GROUPS[key][1])


def prompt_group_selection():
    print("=" * 64)
    print("SYMBOL GROUP SELECTION")
    print("=" * 64)
    for key, (label, syms) in SYMBOL_GROUPS.items():
        print(f"  {key}. {label}  ({len(syms)})")
        print(f"       {', '.join(syms)}")
    print(f"  E. ALL GROUPS  ({len(_all_group_symbols())} symbols)")
    print("=" * 64)
    while True:
        raw = input("Choose A/B/C/D (combine with commas, e.g. A,C) or E for all: ").strip().upper()
        if not raw:
            continue
        if raw in ("E", "ALL"):
            chosen = _all_group_symbols()
        else:
            keys = [k.strip() for k in raw.replace(";", ",").split(",") if k.strip()]
            bad = [k for k in keys if k not in SYMBOL_GROUPS]
            if bad:
                print(f"  Unknown option(s): {', '.join(bad)}. Use A/B/C/D/E.")
                continue
            chosen = []
            for k in keys:
                for s in SYMBOL_GROUPS[k][1]:
                    if s not in chosen:
                        chosen.append(s)
        print(f"  -> {len(chosen)} symbols: {', '.join(chosen)}")
        confirm = input("  Proceed? [Y/n]: ").strip().lower()
        if confirm in ("", "y", "yes"):
            return chosen


def _select_active_pairs(args):
    # 1. Explicit --symbols wins outright.
    if args.symbols:
        override = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if override:
            cfg.ALL_PAIRS = override
            log.info(f"Watchlist overridden via --symbols: {len(override)} assets")
            return override
    # 2. --group name (scripted, skips the menu).
    if getattr(args, "group", None):
        syms = _group_from_name(args.group)
        if syms:
            cfg.ALL_PAIRS = syms
            log.info(f"Group '{args.group}' selected: {len(syms)} assets")
            return syms
        log.warning(f"Unknown --group '{args.group}' — showing menu instead")
    # 3. Interactive menu — ALWAYS shown when no --symbols/--group.
    chosen = prompt_group_selection()
    if chosen:
        cfg.ALL_PAIRS = chosen
        log.info(f"Group selection: {len(chosen)} assets")
        return chosen
    # 4. Fallback to the full watchlist.
    return list(ALL_PAIRS)


# ============================================================
# LOG CAPTURE
# ============================================================
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.raw: list[str] = []
        self.full: list[str] = []
        self.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))

    def emit(self, record):
        try:
            self.raw.append(record.getMessage())
            self.full.append(self.format(record))
        except Exception:
            pass


# ============================================================
# DATES / HELPERS
# ============================================================
def prompt_date(prompt_text, default_date, min_date=None, max_date=None):
    while True:
        disp = default_date.strftime("%d-%m-%Y")
        val = input(f"{prompt_text} (DD-MM-YYYY) [{disp}]: ").strip() or disp
        try:
            ts = pd.Timestamp(datetime.strptime(val, "%d-%m-%Y"))
            if min_date and ts < min_date:
                print(f"  Warning: cannot be earlier than {min_date:%d-%m-%Y}.")
                continue
            if max_date and ts > max_date:
                print(f"  Warning: cannot be later than {max_date:%d-%m-%Y}.")
                continue
            return ts
        except ValueError:
            print("  Warning: invalid format. Use DD-MM-YYYY.")


def parse_cli_date(date_str, fallback_ts):
    if not date_str:
        return fallback_ts
    try:
        return pd.Timestamp(datetime.strptime(date_str, "%d-%m-%Y"))
    except ValueError:
        return pd.to_datetime(date_str)


def fetch_data(symbol, timeframe, count, start_date=None, end_date=None):
    try:
        return get_candles(symbol, timeframe, count,
                           start_date=start_date, end_date=end_date)
    except Exception as exc:
        log.debug(f"Exception fetching {symbol} {timeframe}", exc_info=True)
        msg = f"  !! [{symbol} {timeframe}] Failed: {type(exc).__name__}: {str(exc)[:120]}"
        print(msg)
        log.warning(msg)
        return pd.DataFrame()


def calculate_max_streak(series, target_val):
    best = cur = 0
    for v in series:
        if v == target_val:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return int(best)


def _known_before(pivot, when) -> bool:
    ct = getattr(pivot, "confirmed_time", None)
    ref = ct if ct is not None else getattr(pivot, "pivot_time", None)
    return False if ref is None else pd.to_datetime(ref) <= pd.to_datetime(when)


def _iso(v):
    if v is None:
        return None
    try:
        return pd.to_datetime(v).strftime("%Y-%m-%dT%H:%M:%S")
    except Exception:
        return str(v)


def _jnum(v):
    if v is None:
        return None
    if isinstance(v, (int, str, bool)):
        return v
    f = float(v)
    return None if (np.isnan(f) or np.isinf(f)) else round(f, 6)


# ============================================================
# TRADE SIMULATION  (NO TIME EXPIRY)
# ============================================================
def simulate_trade(direction, entry, sl, tp, start_time, m15_df,
                   invalidation_confirmed_at=None):
    """
    NO TIME EXPIRY. A pending order waits indefinitely for a fill.
    The only two ways a pending signal dies:
      - EXPIRED_INVALIDATED: H4 close confirmed beyond the OB (setup dead)
      - EXPIRED_TARGET:      TP reached before the entry ever filled (a miss)

    Per-bar order while pending: invalidation -> fill -> TP.
    A bar that both fills and reaches TP is a WIN, never an expiry.
    """
    is_bull = direction == OBDirection.BULLISH
    entered, entry_time = False, None
    max_favorable = entry
    start_ts = pd.to_datetime(start_time)

    eligible = entry_monitoring_bars(m15_df, start_ts)
    if eligible.empty:
        return "NO_DATA", None, None, 0.0

    times = eligible["time"].values
    highs = eligible["high"].values
    lows = eligible["low"].values

    for i in range(len(times)):
        now = times[i]
        now_ts = pd.to_datetime(now)

        if not entered:
            if (invalidation_confirmed_at is not None
                    and now_ts > invalidation_confirmed_at):
                return "EXPIRED_INVALIDATED", None, None, 0.0

            filled = (lows[i] <= entry) if is_bull else (highs[i] >= entry)
            if filled:
                entered, entry_time = True, now
            else:
                if (highs[i] >= tp) if is_bull else (lows[i] <= tp):
                    return "EXPIRED_TARGET", None, None, 0.0
                continue

        if is_bull:
            if highs[i] > max_favorable:
                max_favorable = highs[i]
            if lows[i] <= sl:
                return "LOSS", entry_time, now, max_favorable
            if highs[i] >= tp:
                return "WIN", entry_time, now, max_favorable
        else:
            if lows[i] < max_favorable:
                max_favorable = lows[i]
            if highs[i] >= sl:
                return "LOSS", entry_time, now, max_favorable
            if lows[i] <= tp:
                return "WIN", entry_time, now, max_favorable

    return "OPEN", entry_time, None, max_favorable


# ============================================================
# WORKER
# ============================================================
def _process_symbol_inner(payload):
    symbol = payload["symbol"]
    args = payload["args"]
    start_dt = pd.Timestamp(payload["start_dt"])
    end_dt = pd.Timestamp(payload["end_dt"])
    fetch_start = pd.Timestamp(payload["fetch_start"])
    fetch_end = pd.Timestamp(payload["fetch_end"])

    engine_name = resolve_engine_name(getattr(args, "ob_engine", None))

    funnel = {k: 0 for k in FUNNEL_KEYS}
    counters = {k: 0 for k in COUNTER_KEYS}
    signals: list[dict] = []
    trades: list[dict] = []
    log_lines = [f"\n[{symbol}] Fetching data... (OB engine: {engine_name})"]

    filter_arrays = not args.no_arrays
    min_rr = float(getattr(args, "min_rr", MIN_TARGET_RR) or 0.0)
    max_rr = float(getattr(args, "max_rr", MAX_TARGET_RR) or 0.0)

    def _empty(reason):
        return {"symbol": symbol, "trades": [], "signals": [],
                "funnel": funnel, "counters": counters, "skipped": reason,
                "log_lines": log_lines, "ob_engine": engine_name}

    h4 = fetch_data(symbol, "H4", payload["h4_fetch"], fetch_start, fetch_end)
    h1 = fetch_data(symbol, "H1", payload["h1_fetch"], fetch_start, fetch_end)
    m15 = fetch_data(symbol, "M15", payload["m15_fetch"], fetch_start, fetch_end)
    d1 = fetch_data(symbol, "D1", payload["d1_fetch"], fetch_start, fetch_end)

    if h4.empty or h1.empty or m15.empty or d1.empty:
        log_lines.append("  -> SKIPPING: Missing data")
        return _empty("missing_data")

    h4 = h4[(h4["time"] >= start_dt) & (h4["time"] <= end_dt)].reset_index(drop=True)
    h1 = h1[(h1["time"] >= start_dt) & (h1["time"] <= end_dt)].reset_index(drop=True)
    m15 = m15[(m15["time"] >= start_dt) & (m15["time"] <= end_dt)].reset_index(drop=True)
    d1 = d1[(d1["time"] >= start_dt) & (d1["time"] <= end_dt)].reset_index(drop=True)

    if h4.empty or h1.empty or m15.empty:
        log_lines.append("  -> SKIPPING: No data in date range")
        return _empty("empty_range")

    pip_size = _effective_pip_size(symbol, float(m15.iloc[-1]["close"]))

    h4_states, h4_swings = FractalStructure(length=H4_SWING_LOOKBACK).process(h4)

    obs = get_ob_scanner(engine_name).scan(h4)
    funnel["h4_obs"] = len(obs)

    seen_cisd = set()
    for ob in obs:
        if _HAS_DEPARTURE:
            departure_time = getattr(ob, "departure_time", None)
            departure_index = getattr(ob, "departure_index", None)
        else:
            departure_time = ob.mitigation_time
            departure_index = ob.mitigation_index

        if departure_time is None:
            funnel["no_departure"] += 1
            continue

        if (ob.invalidation_index is not None and departure_index is not None
                and ob.invalidation_index <= departure_index):
            counters["inval_before_dep"] += 1
            funnel["invalidated_before_departure"] += 1
            continue

        departure_eval_time = pd.to_datetime(departure_time) + pd.Timedelta(hours=4)
        mitigation_eval_time = _h1_mitigation_confirmed_at(ob, h1)
        if args.regime_at in ("mitigation", "both"):
            eval_time = mitigation_eval_time
        else:
            eval_time = departure_eval_time
        if args.regime_at in ("mitigation", "both") and mitigation_eval_time is None:
            funnel["no_h1_sweep"] += 1
            continue
        if eval_time is None:
            continue

        regime_at_dep = _state_at(h4_states, h4, departure_eval_time)
        regime_at_mit = _state_at(h4_states, h4, mitigation_eval_time)
        regime_str = regime_at_mit.value if regime_at_mit else "UNKNOWN"

        reversal_ctx = None
        if not args.no_reversal:
            reversal_ctx = detect_reversal_bias(
                d1, h4, as_of_time=eval_time,
                expiry_days=DAILY_REVERSAL_EXPIRY_DAYS,
                ext_lookback=EXTERNAL_SWING_LOOKBACK,
            )

        # Opposite-direction OBs remain blocked by the H4 structural bias
        # until the existing DRD detector confirms that reversal direction.
        if regime_at_dep in (StructureState.BULLISH, StructureState.BEARISH):
            if regime_at_dep.value != ob.direction.value:
                if reversal_ctx is None or reversal_ctx.bias != ob.direction.value:
                    counters["trend_filtered"] += 1
                    funnel["trend_filtered"] += 1
                    continue
                counters["reversal_overrides"] += 1

        states_to_check = []
        if args.regime_at in ("departure", "both"):
            states_to_check.append(regime_at_dep)
        if args.regime_at in ("mitigation", "both"):
            states_to_check.append(regime_at_mit)
        rejected = [state for state in states_to_check
                    if not _regime_allows(state, ob.direction, args.regime)]
        if args.regime != "none" and rejected:
            if reversal_ctx is None or reversal_ctx.bias != ob.direction.value:
                counters["trend_filtered"] += 1
                funnel["trend_filtered"] += 1
                continue
            counters["reversal_overrides"] += 1

        pts_before = [p for p in h4_swings if _known_before(p, departure_eval_time)]
        range_high, range_low = find_h4_range(pts_before)
        if range_high is None or range_low is None:
            funnel["no_h4_range"] += 1
            continue

        eq = (range_high + range_low) / 2.0
        is_discount = ((ob.high + ob.low) / 2.0) < eq

        if filter_arrays:
            bad = ((ob.direction == OBDirection.BULLISH and not is_discount)
                   or (ob.direction == OBDirection.BEARISH and is_discount))
            if bad:
                counters["array_filtered"] += 1
                funnel["array_filtered"] += 1
                continue

        sweep, cisd, reason = _find_ultimate_sweep(ob, h1, m15)
        if reason == "invalidated_before_cisd":
            counters["inval_before_cisd"] += 1
            funnel["invalidated_before_cisd"] += 1
            continue
        if sweep is None or cisd is None:
            funnel["no_h1_sweep" if reason == "no_sweep" else "no_cisd"] += 1
            continue

        key = (ob.direction, cisd.cisd_bar_index)
        if key in seen_cisd:
            funnel["duplicate_cisd"] += 1
            continue
        seen_cisd.add(key)

        entry = find_m15_entry(
            m15, cisd,
            sweep_high=sweep.sweep_high, sweep_low=sweep.sweep_low,
            sl_buffer=pip_size, pip_size=pip_size,
            min_ob_pips=args.min_ob_pips,
        )
        if entry is None:
            funnel["no_entry"] += 1
            continue

        target = find_target_liquidity(
            h4_swings, direction=ob.direction,
            entry_price=entry.entry_price, sl_price=entry.sl_price,
            range_high=None, range_low=None,
            before_time=cisd.cisd_bar_time, min_rr=min_rr,
        )
        if target is None:
            counters["target_rejected"] += 1
            funnel["no_target"] += 1
            continue

        risk = abs(entry.entry_price - entry.sl_price)
        if risk <= 0:
            funnel["no_target"] += 1
            continue

        rr = abs(target.price - entry.entry_price) / risk
        if max_rr > 0 and rr > max_rr:
            counters["rr_out_of_band"] += 1
            funnel["rr_out_of_band"] += 1
            continue

        funnel["signals"] += 1

        tag, entry_time, exit_time, mfe = simulate_trade(
            ob.direction, entry.entry_price, entry.sl_price, target.price,
            cisd.cisd_bar_time, m15, _invalidation_confirmed_at(ob),
        )

        if tag == "EXPIRED_TARGET":
            counters["exp_tp"] += 1; funnel["expired_target"] += 1
        elif tag == "EXPIRED_INVALIDATED":
            counters["exp_inval"] += 1; funnel["expired_invalidated"] += 1
        elif tag in ("OPEN", "NO_DATA"):
            funnel["entered_open"] += 1
        elif tag == "WIN":
            funnel["entered_win"] += 1
        elif tag == "LOSS":
            funnel["entered_loss"] += 1

        dur = None
        if entry_time is not None and exit_time is not None:
            dur = (pd.to_datetime(exit_time) - pd.to_datetime(entry_time)).total_seconds() / 3600.0

        row = {
            "Signal_ID": f"{symbol}-{ob.index}-{cisd.cisd_bar_index}",
            "Symbol": symbol,
            "Dir": ob.direction.value,
            "Model": entry.model,
            "Array": ("Ideal" if (is_discount and ob.direction == OBDirection.BULLISH)
                      or (not is_discount and ob.direction == OBDirection.BEARISH)
                      else "Bad"),
            "H4_State": regime_str,
            "OB_Time": _iso(ob.time),
            "OB_Index": ob.index,
            "Departure_Time": _iso(departure_time),
            "Sweep_Time": _iso(sweep.sweep_time),
            "CISD_Time": _iso(cisd.cisd_bar_time),
            "CISD_Index": cisd.cisd_bar_index,
            "Entry": entry.entry_price,
            "SL": entry.sl_price,
            "TP": target.price,
            "Risk": risk,
            "RR": rr,
            "Result": tag,
            "Entry_Time": entry_time,
            "Exit_Time": exit_time,
            "Duration_H": dur,
            "MFE_R": (abs(mfe - entry.entry_price) / risk) if tag in ENTERED else 0.0,
            "R_Multiple": (rr if tag == "WIN" else -1.0) if tag in ENTERED else 0.0,
            "Took_Trade": False,
            "Skip_Reason": "" if tag in ENTERED else tag,
            "Balance_After": None,
        }
        signals.append(row)
        if tag in ENTERED:
            trades.append(row)

    log_lines.append(f"  -> {len(trades)} trades / {len(signals)} signals")
    return {"symbol": symbol, "trades": trades, "signals": signals,
            "funnel": funnel, "counters": counters, "skipped": None,
            "log_lines": log_lines, "ob_engine": engine_name}


def _process_symbol_worker(payload):
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        result = _process_symbol_inner(payload)
    finally:
        sys.stdout = old
    stray = buf.getvalue().splitlines()
    if stray:
        result["log_lines"] = stray + result["log_lines"]
    return result


# ============================================================
# ARTIFACTS
# ============================================================
def _write_json(path: Path, obj: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")


def _write_signals(path: Path, rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=SIGNAL_COLUMNS).to_csv(path, index=False)


def _append_index(row: dict):
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    new = not INDEX_PATH.exists() or INDEX_PATH.stat().st_size == 0
    with open(INDEX_PATH, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(row.keys()))
        if new:
            w.writeheader()
        w.writerow(row)


def _group_stats(df: pd.DataFrame, key) -> list[dict]:
    out = []
    for name, g in df.groupby(key):
        w = int((g["Result"] == "WIN").sum())
        l = int((g["Result"] == "LOSS").sum())
        gp = float(g.loc[g["R_Multiple"] > 0, "R_Multiple"].sum())
        out.append({
            "name": name if isinstance(name, str) else " | ".join(map(str, name)),
            "trades": int(len(g)), "wins": w, "losses": l,
            "win_pct": round(100.0 * w / len(g), 2),
            "net_r": round(gp - l, 3),
            "pf": _jnum(gp / l) if l else None,
        })
    return out


# ============================================================
# ARGS
# ============================================================
def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--start", type=str, default=None)
    p.add_argument("--end", type=str, default=None)
    p.add_argument("--symbols", type=str, default=None,
                   help="Comma-separated symbols to backtest (overrides watchlist.txt)")
    p.add_argument("--group", type=str, default=None,
                   help="Symbol group: forex|crypto|indices|commodities|all. Skips the menu.")
    p.add_argument("--regime", choices=["none", "no_ranging", "direction_match"],
                   default=REGIME_MODE)
    p.add_argument("--regime-at", choices=["departure", "mitigation", "both"],
                   default=REGIME_AT)
    p.add_argument("--no-arrays", action="store_true", default=not FILTER_BAD_ARRAYS)
    p.add_argument("--no-reversal", action="store_true",
                   default=not ALLOW_REVERSAL_OVERRIDE)
    p.add_argument("--min-rr", type=float, default=MIN_TARGET_RR)
    p.add_argument("--max-rr", type=float, default=MAX_TARGET_RR)
    p.add_argument("--min-ob-pips", type=float, default=MIN_OB_PIPS)
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--ob-engine", choices=list(OB_ENGINES), default=None)
    p.add_argument("--tag", type=str, default=None, help="Label appended to run_id")
    p.add_argument("--no-export", action="store_true", help="Skip artifact writing")
    p.add_argument("--no-sound", action="store_true", help="Silence the end-of-run beep")
    return p.parse_args()


# ============================================================
# MAIN
# ============================================================
def main():
    args = parse_args()
    engine_name = resolve_engine_name(args.ob_engine)
    enabled_models = tuple(getattr(cfg, "ENABLED_ENTRY_MODELS",
                                   ("M15_OB", "M15_FVG", "M15_INDUCEMENT")))

    active_pairs = _select_active_pairs(args)

    ABS_MIN = pd.Timestamp("2016-01-01")
    ABS_MAX = pd.Timestamp(datetime.now().date())

    start_dt = parse_cli_date(args.start, pd.Timestamp("2026-01-01"))
    end_dt = parse_cli_date(args.end, ABS_MAX)

    if not args.start or not args.end:
        print("=" * 60); print("DATE SELECTION"); print("=" * 60)
        if not args.start:
            start_dt = prompt_date("Enter Start Date", start_dt, ABS_MIN, ABS_MAX)
        if not args.end:
            end_dt = prompt_date("Enter End Date  ", end_dt, start_dt, ABS_MAX)

    fetch_start = start_dt - pd.Timedelta(days=7)
    fetch_end = end_dt

    workers = args.workers or max(1, cpu_count() - 1)
    max_conc = MAX_CONCURRENT_TRADES
    use_corr = CORRELATION_FILTER
    risk_label = ("FIXED Risk" if RISK_MODE.upper() == "FIXED"
                  else f"{RISK_PERCENT * 100:.0f}% Risk")
    band_max = f"{args.max_rr}" if args.max_rr > 0 else "unbounded"

    run_id = f"{datetime.now():%Y%m%d-%H%M%S}_{engine_name}"
    if args.tag:
        run_id += f"_{args.tag}"
    run_dir = REPORTS_DIR / run_id

    cap = _Capture()
    if not args.no_export:
        log.addHandler(cap)

    meta = {
        "run_id": run_id,
        "status": "running",
        "started_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "finished_at": None,
        "engine": engine_name,
        "data_provider": DATA_PROVIDER,
        "offline": bool(offline_mode()),
        "window": [start_dt.strftime("%Y-%m-%d"), end_dt.strftime("%Y-%m-%d")],
        "fetch_buffer": [fetch_start.strftime("%Y-%m-%d"), fetch_end.strftime("%Y-%m-%d")],
        "workers": workers,
        "symbols": list(active_pairs),
        "args": {k: v for k, v in vars(args).items()},
        "resolved": {
            "regime": args.regime, "regime_at": args.regime_at,
            "array_filter": not args.no_arrays,
            "reversal": not args.no_reversal,
            "min_ob_pips": args.min_ob_pips,
            "min_rr": args.min_rr, "max_rr": args.max_rr,
            "enabled_entry_models": list(enabled_models),
            "risk_mode": RISK_MODE, "fixed_risk": FIXED_RISK_AMOUNT,
            "risk_percent": RISK_PERCENT, "starting_balance": STARTING_BALANCE,
            "departure_gate_native": _HAS_DEPARTURE,
            "max_concurrent": max_conc, "correlation_filter": use_corr,
            "lookbacks": {
                "h4_ob": list(getattr(cfg, "H4_OB_LOOKBACKS", ())),
                "h4_swing": H4_SWING_LOOKBACK,
                "target_swing_timeframe": "H4",
                "h1_pivot": getattr(cfg, "H1_PIVOT_LOOKBACK", None),
                "zigzag": getattr(cfg, "ZIGZAG_LOOKBACK", None),
            },
        },
        "pairs_backtested": [], "pairs_skipped": [],
        "funnel": {}, "counters": {}, "warnings": [],
    }

    if not _HAS_DEPARTURE:
        meta["warnings"].append(
            "OrderBlock has no departure_time; fell back to mitigation_time.")

    if not args.no_export:
        _write_json(run_dir / "meta.json", meta)

    all_signals: list[dict] = []
    total_funnel = {k: 0 for k in FUNNEL_KEYS}
    total_counters = {k: 0 for k in COUNTER_KEYS}
    engines_seen = set()
    df_exec = pd.DataFrame()
    metrics: dict = {}
    pool = None

    days = max(1, (fetch_end - fetch_start).days)
    payloads = [{
        "symbol": s, "args": args,
        "start_dt": start_dt, "end_dt": end_dt,
        "fetch_start": fetch_start, "fetch_end": fetch_end,
        "h4_fetch": int(days * 6) + 500,
        "h1_fetch": int(days * 24) + 500,
        "m15_fetch": int(days * 96) + 1000,
        "d1_fetch": int(days) + 100,
    } for s in active_pairs]

    try:
        log.info(f"Run ID: {run_id}")
        log.info(f"Backtest Window: {start_dt:%d-%m-%Y} to {end_dt:%d-%m-%Y}")
        log.info(f"Download Buffer: {fetch_start:%d-%m-%Y} to {fetch_end:%d-%m-%Y}")
        log.info("=" * 80)
        log.info("RESOLVED CONFIG (live parity)")
        log.info(f"  H4 OB engine   : {engine_name}")
        log.info(f"  Entry models   : {', '.join(enabled_models)}")
        log.info(f"  Regime         : {args.regime} (at {args.regime_at})")
        log.info(f"  Array filter   : {'ON' if not args.no_arrays else 'OFF'}")
        log.info(f"  Reversal       : {'OFF' if args.no_reversal else 'ON'}")
        log.info(f"  Min OB pips    : {args.min_ob_pips}")
        log.info(f"  Min stop       : NONE (geometry only)")
        log.info(f"  Target RR band : {args.min_rr} .. {band_max}")
        log.info(f"  Pending expiry : INVALIDATION + MISS ONLY (no time limit)")
        log.info(f"  Risk           : {RISK_MODE.upper()} ({FIXED_RISK_AMOUNT})")
        log.info(f"  Portfolio      : max {max_conc} concurrent | correlation {'ON' if use_corr else 'OFF'}")
        log.info(f"  Start balance  : ${STARTING_BALANCE:,.2f}")
        log.info(f"  Assets         : {len(active_pairs)} | Workers: {workers}")
        if offline_mode():
            log.info("  Data mode      : OFFLINE (cache only, no network)")
        if not _HAS_DEPARTURE:
            log.warning("  Warning: No departure_time on OrderBlock - using mitigation_time")
        log.info("=" * 80)

        log.info("Initializing data provider...")
        initialize_data()

        log.info(f"PROCESSING {len(active_pairs)} SYMBOLS  |  OB ENGINE: {engine_name}")
        log.info("=" * 80)

        if workers == 1 or len(payloads) < 2:
            results = (_process_symbol_worker(p) for p in payloads)
        else:
            pool = Pool(processes=workers)
            results = pool.imap_unordered(_process_symbol_worker, payloads, chunksize=1)

        for res in results:
            for line in res["log_lines"]:
                log.info(line)
            engines_seen.add(res.get("ob_engine", engine_name))
            for k, v in res["funnel"].items():
                total_funnel[k] += v
            for k, v in res["counters"].items():
                total_counters[k] += v
            if res["skipped"]:
                meta["pairs_skipped"].append(res["symbol"])
                continue
            meta["pairs_backtested"].append(res["symbol"])
            all_signals.extend(res["signals"])

        meta["funnel"] = total_funnel
        meta["counters"] = total_counters

        if engines_seen and engines_seen != {engine_name}:
            msg = f"Workers reported mixed engines: {sorted(engines_seen)}"
            meta["warnings"].append(msg)
            log.warning(f"  Warning: {msg}")

        if not args.no_export:
            _write_signals(run_dir / "signals.csv", all_signals)
            meta["status"] = "simulating"
            _write_json(run_dir / "meta.json", meta)

        # ==================== REPORTING ====================
        log.info("")
        log.info(f"H4 OB ENGINE: {engine_name}")
        log.info(f"Pairs backtested: {len(meta['pairs_backtested'])}/{len(active_pairs)}")
        if meta["pairs_skipped"]:
            log.info(f"Pairs skipped: {', '.join(meta['pairs_skipped'])}")

        entered = [s for s in all_signals if s["Result"] in ENTERED]
        entered.sort(key=lambda x: x["Entry_Time"])
        span_days = None
        if entered:
            t0 = pd.to_datetime(min(s["Entry_Time"] for s in entered))
            t1 = pd.to_datetime(max(s["Exit_Time"] for s in entered))
            span_days = (t1 - t0).days
            meta["duration"] = {"first_entry": _iso(t0), "last_exit": _iso(t1),
                                "span_days": span_days}
            log.info("BACKTEST DURATION:")
            log.info(f"  First entry: {t0:%d-%m-%Y}")
            log.info(f"  Last exit:   {t1:%d-%m-%Y}")
            log.info(f"  Span: {span_days} days ({span_days / 365.25:.1f} years)")

        log.info("=" * 80)
        log.info("STAGE FUNNEL (setup attrition)")
        log.info("=" * 80)
        for k in FUNNEL_KEYS:
            log.info(f"  {k:<32} {total_funnel[k]:>6}")
        if total_funnel["h4_obs"] > 0:
            ent = (total_funnel["entered_win"] + total_funnel["entered_loss"]
                   + total_funnel["entered_open"])
            log.info(f"  {'survival_to_entry':<32} {ent:>6} "
                     f"({100.0 * ent / total_funnel['h4_obs']:.1f}% of H4 POIs)")
        log.info("  NOTE: expired_target = TP reached BEFORE fill (a miss, not decay)")

        log.info("--- FILTER SUMMARY ---")
        log.info(f"Trend-filtered: {total_counters['trend_filtered']} | "
                 f"Array-filtered: {total_counters['array_filtered']} | "
                 f"Target-rejected: {total_counters['target_rejected']}")
        log.info(f"RR out of band: {total_counters['rr_out_of_band']} | "
                 f"Reversal overrides: {total_counters['reversal_overrides']}")
        log.info(f"Inv before/at departure: {total_counters['inval_before_dep']} | "
                 f"Inv before CISD: {total_counters['inval_before_cisd']}")
        log.info(f"Missed (TP first): {total_counters['exp_tp']} | "
                 f"Expired (Invalidated): {total_counters['exp_inval']}")

        nsig = total_funnel["signals"]
        miss_rate = total_counters["exp_tp"] / nsig if nsig else 0.0
        death_rate = (total_counters["exp_inval"] / nsig if nsig else 0.0)
        log.info(f"Signal outcomes: {nsig} signals | miss-rate {miss_rate:.1%} | "
                 f"death-rate {death_rate:.1%}")

        # Defaults so the no-trades branch never hits UnboundLocalError.
        n = wc = lc = 0
        gp = gl = 0.0
        net_r = pf = expectancy = avg_win = best = avg_dur = 0.0
        sharpe_ann = sharpe_legacy = sortino_corr = sortino_legacy = 0.0
        ulcer = upi = recovery = calmar = time_dd = 0.0
        net_pct = 0.0
        tpy = 0.0
        skipped_cap = skipped_corr = 0
        by_model = by_regime = by_dir = by_symbol = []
        split = {"crypto": {"trades": 0, "wins": 0, "net_r": 0.0},
                 "ex_crypto": {"trades": 0, "wins": 0, "net_r": 0.0}}

        if not entered:
            log.info("")
            log.info("No entered trades - portfolio simulation skipped.")
            meta["status"] = "no_trades"
            metrics = {"trades": 0, "signals": nsig,
                       "miss_rate": miss_rate, "death_rate": death_rate}
        else:
            log.info("=" * 80)
            log.info(f"PORTFOLIO SIMULATION (${STARTING_BALANCE:,.0f} Start | "
                     f"{risk_label} | Max {max_conc} Trades | Correlation {'ON' if use_corr else 'OFF'})")
            log.info("=" * 80)

            balance = peak = trough = float(STARTING_BALANCE)
            max_dd = 0.0
            executed, active, equity = [], [], []
            skipped_cap = skipped_corr = 0

            for tr in entered:
                now, sym = tr["Entry_Time"], tr["Symbol"]
                base, quote = sym[:3], sym[3:6]
                active = [a for a in active if a["Exit_Time"] > now]
                active_ccy = {c for a in active
                              for c in (a["Symbol"][:3], a["Symbol"][3:6])}
                if use_corr and (base in active_ccy or quote in active_ccy):
                    tr["Skip_Reason"] = "correlation_filter"
                    skipped_corr += 1
                    continue
                if len(active) >= max_conc:
                    tr["Skip_Reason"] = "max_3_concurrent"
                    skipped_cap += 1
                    continue

                risk_amt = (float(FIXED_RISK_AMOUNT) if RISK_MODE.upper() == "FIXED"
                            else balance * float(RISK_PERCENT))
                balance += risk_amt * tr["R_Multiple"]
                peak = max(peak, balance)
                trough = min(trough, balance)
                dd = (peak - balance) / peak * 100 if peak > 0 else 0.0
                max_dd = max(max_dd, dd)

                tr["Took_Trade"] = True
                tr["Skip_Reason"] = ""
                tr["Balance_After"] = balance
                executed.append(tr)
                active.append(tr)
                equity.append(balance)

            log.info(f"Portfolio filter: took {len(executed)} | "
                     f"correlation-blocked {skipped_corr} | cap-blocked {skipped_cap}")

            df_exec = pd.DataFrame(executed)
            wins = df_exec[df_exec["Result"] == "WIN"]
            losses = df_exec[df_exec["Result"] == "LOSS"]
            n, wc, lc = int(len(df_exec)), int(len(wins)), int(len(losses))
            gp = float(wins["RR"].sum()) if not wins.empty else 0.0
            gl = float(lc)
            net_r = gp - gl
            pf = gp / gl if gl > 0 else float("inf")
            expectancy = net_r / n
            avg_win = float(wins["RR"].mean()) if not wins.empty else 0.0
            best = float(wins["RR"].max()) if not wins.empty else 0.0
            avg_dur = float(df_exec["Duration_H"].mean())

            ret = df_exec["R_Multiple"].astype(float)
            mean_r = float(ret.mean())
            std_r = float(ret.std()) if n > 1 else 0.0
            sharpe_legacy = (mean_r / std_r) * np.sqrt(252) if std_r > 0 else 0.0
            years = (span_days / 365.25) if span_days and span_days > 0 else (days / 365.25)
            tpy = n / years if years > 0 else 0.0
            sharpe_ann = (mean_r / std_r) * np.sqrt(tpy) if std_r > 0 and tpy > 0 else 0.0
            ddev = float(np.sqrt(np.mean(np.minimum(ret.to_numpy(), 0.0) ** 2)))
            sortino_corr = (mean_r / ddev) * np.sqrt(tpy) if ddev > 0 and tpy > 0 else 0.0
            neg = ret[ret < 0]
            sortino_legacy = ((mean_r / float(neg.std())) * np.sqrt(252)
                              if len(neg) > 1 and float(neg.std()) > 0 else 0.0)

            eq = pd.Series(equity)
            pk = eq.cummax()
            dds = (eq - pk) / pk * 100
            ulcer = float(np.sqrt((dds ** 2).mean()))
            net_pct = (balance / STARTING_BALANCE - 1) * 100
            upi = (balance - STARTING_BALANCE) / STARTING_BALANCE / ulcer if ulcer > 0 else 0.0
            recovery = ((balance - STARTING_BALANCE) / (max_dd / 100 * peak)
                        if max_dd > 0 and peak > 0 else 0.0)
            calmar = net_pct / max_dd if max_dd > 0 else 0.0
            time_dd = float((eq < pk).sum()) / len(eq) * 100

            log.info("=" * 80); log.info("GLOBAL PERFORMANCE"); log.info("=" * 80)
            log.info(f"Starting Balance: ${STARTING_BALANCE:,.2f}")
            log.info(f"Final Balance: ${balance:,.2f}")
            log.info(f"Net Profit: ${balance - STARTING_BALANCE:,.2f} ({net_pct:.1f}%)")
            log.info(f"High Watermark: ${peak:,.2f} | Low Watermark: ${trough:,.2f} "
                     f"| Max Drawdown: {max_dd:.2f}%")
            log.info(f"Recovery: {recovery:.2f} | Calmar: {calmar:.2f}")
            log.info(f"Sharpe (annualised @ {tpy:.1f} trades/yr): {sharpe_ann:.2f} "
                     f"| legacy sqrt252: {sharpe_legacy:.2f}")
            log.info(f"Sortino (downside dev vs 0): {sortino_corr:.2f} "
                     f"| legacy: {sortino_legacy:.2f}")
            log.info(f"Ulcer: {ulcer:.2f} | Ulcer Perf: {upi:.2f} | Time in DD: {time_dd:.1f}%")

            log.info("=" * 80); log.info("TRADE STATISTICS"); log.info("=" * 80)
            log.info(f"Total: {n} | Win Rate: {wc / n * 100:.1f}% ({wc}W / {lc}L) "
                     f"| PF: {pf:.2f}")
            log.info(f"Expectancy: {expectancy:.2f}R | Avg Win: {avg_win:.1f}R "
                     f"| Best: {best:.1f}R")
            log.info(f"Max Win Streak: {calculate_max_streak(df_exec['Result'], 'WIN')} | "
                     f"Max Loss Streak: {calculate_max_streak(df_exec['Result'], 'LOSS')} | "
                     f"Avg Duration: {avg_dur:.1f}h")

            by_model = _group_stats(df_exec, "Model")
            by_regime = _group_stats(df_exec, "H4_State")
            by_dir = _group_stats(df_exec, ["Dir", "H4_State"])
            by_symbol = sorted(_group_stats(df_exec, "Symbol"),
                               key=lambda r: r["net_r"], reverse=True)

            log.info("=" * 80); log.info("ENTRY MODEL BREAKDOWN"); log.info("=" * 80)
            log.info(f"{'Model':<18} {'Trades':<7} {'Wins':<6} {'Win %':<8} {'Net R':>8} {'PF':>8}")
            for r in by_model:
                pfs = "inf" if r["pf"] is None else f"{r['pf']:.2f}"
                log.info(f"{r['name']:<18} {r['trades']:<7} {r['wins']:<6} "
                         f"{r['win_pct']:>5.1f}% {r['net_r']:>7.1f}R {pfs:>8}")

            log.info("=" * 80); log.info("PERFORMANCE BY 4H REGIME"); log.info("=" * 80)
            for r in by_regime:
                pfs = "inf" if r["pf"] is None else f"{r['pf']:.2f}"
                log.info(f"{r['name']:<12} {r['trades']:<7} {r['wins']:<6} "
                         f"{r['win_pct']:>5.1f}% {r['net_r']:>7.1f}R {pfs:>8}")

            log.info("=" * 80); log.info("DIRECTION x 4H REGIME"); log.info("=" * 80)
            for r in by_dir:
                log.info(f"{r['name']:<30} {r['trades']:<7} {r['wins']:<6} "
                         f"{r['win_pct']:>5.1f}% {r['net_r']:>7.1f}R")

            log.info("=" * 80); log.info("PERFORMANCE BY SYMBOL"); log.info("=" * 80)
            for r in by_symbol:
                pfs = "inf" if r["pf"] is None else f"{r['pf']:.2f}"
                log.info(f"{r['name']:<9} {r['trades']:<7} {r['wins']:<6} "
                         f"{r['win_pct']:>5.1f}% {r['net_r']:>7.1f}R {pfs:>8}")

            cx = [r for r in by_symbol if r["name"][:3].upper() in CRYPTO_BASES]
            nx = [r for r in by_symbol if r["name"][:3].upper() not in CRYPTO_BASES]
            split = {
                "crypto": {"trades": sum(r["trades"] for r in cx),
                           "wins": sum(r["wins"] for r in cx),
                           "net_r": round(sum(r["net_r"] for r in cx), 3)},
                "ex_crypto": {"trades": sum(r["trades"] for r in nx),
                              "wins": sum(r["wins"] for r in nx),
                              "net_r": round(sum(r["net_r"] for r in nx), 3)},
            }
            log.info("")
            log.info(f"Sub-group sums (arithmetic only): crypto {split['crypto']['net_r']:+.1f}R "
                     f"| ex-crypto {split['ex_crypto']['net_r']:+.1f}R")

            metrics = {
                "signals": nsig, "trades": n, "wins": wc, "losses": lc,
                "win_pct": _jnum(wc / n * 100), "pf": _jnum(pf),
                "expectancy_r": _jnum(expectancy), "net_r": _jnum(net_r),
                "avg_win_r": _jnum(avg_win), "best_r": _jnum(best),
                "avg_duration_h": _jnum(avg_dur),
                "max_win_streak": calculate_max_streak(df_exec["Result"], "WIN"),
                "max_loss_streak": calculate_max_streak(df_exec["Result"], "LOSS"),
                "starting_balance": STARTING_BALANCE,
                "final_balance": _jnum(balance),
                "net_cash": _jnum(balance - STARTING_BALANCE),
                "net_pct": _jnum(net_pct),
                "hwm": _jnum(peak), "lwm": _jnum(trough),
                "max_dd_pct": _jnum(max_dd),
                "recovery": _jnum(recovery), "calmar": _jnum(calmar),
                "trades_per_year": _jnum(tpy),
                "sharpe_annualised": _jnum(sharpe_ann),
                "sharpe_legacy_sqrt252": _jnum(sharpe_legacy),
                "sortino_corrected": _jnum(sortino_corr),
                "sortino_legacy": _jnum(sortino_legacy),
                "ulcer": _jnum(ulcer), "upi": _jnum(upi),
                "time_in_dd_pct": _jnum(time_dd),
                "miss_rate": _jnum(miss_rate), "death_rate": _jnum(death_rate),
                "portfolio_skipped": {"correlation": skipped_corr, "cap": skipped_cap},
                "span_days": span_days,
                "by_model": by_model, "by_regime": by_regime,
                "by_direction_regime": by_dir, "by_symbol": by_symbol,
                "split": split,
            }

        meta["status"] = "complete"

        if not args.no_export:
            if not df_exec.empty:
                df_exec.to_csv(run_dir / "trades.csv", index=False)
            _write_signals(run_dir / "signals.csv", all_signals)
            _write_json(run_dir / "metrics.json", metrics)
            _append_index({
                "run_id": run_id,
                "logged_at": meta["started_at"],
                "engine": engine_name,
                "window_start": meta["window"][0],
                "window_end": meta["window"][1],
                "min_rr": args.min_rr, "max_rr": args.max_rr,
                "enabled_models": "|".join(enabled_models),
                "risk_mode": RISK_MODE, "risk_amount": FIXED_RISK_AMOUNT,
                "start_balance": STARTING_BALANCE,
                "assets": len(active_pairs),
                "pairs_ok": len(meta["pairs_backtested"]),
                "signals": nsig, "trades": n, "wins": wc, "losses": lc,
                "win_pct": _jnum(wc / n * 100), "pf": _jnum(pf),
                "expectancy_r": _jnum(expectancy), "net_r": _jnum(net_r),
                "net_pct": _jnum(net_pct), "max_dd_pct": _jnum(max_dd),
                "sharpe_ann": _jnum(sharpe_ann),
                "sortino_corr": _jnum(sortino_corr),
                "miss_rate": _jnum(miss_rate),
                "expired_invalid": total_counters["exp_inval"],
                "missed_target": total_counters["exp_tp"],
                "span_days": span_days,
                "status": meta["status"],
                "path": f"reports/backtests/{run_id}",
            })

    except KeyboardInterrupt:
        meta["status"] = "aborted"
        meta["warnings"].append("KeyboardInterrupt")
        log.warning("Run interrupted by user - partial artifacts retained.")
    except Exception as exc:
        meta["status"] = "aborted"
        meta["warnings"].append(f"{type(exc).__name__}: {exc}")
        log.error(f"RUN ERROR: {type(exc).__name__}: {exc}", exc_info=True)
    finally:
        if pool is not None:
            try:
                pool.close(); pool.join()
            except Exception:
                pool.terminate()
        try:
            shutdown_data()
        except Exception:
            pass

        if not args.no_export:
            try:
                meta["finished_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
                if meta["status"] == "running":
                    meta["status"] = "aborted"
                meta["funnel"] = total_funnel
                meta["counters"] = total_counters
                _write_signals(run_dir / "signals.csv", all_signals)
                if metrics:
                    _write_json(run_dir / "metrics.json", metrics)
                _write_json(run_dir / "meta.json", meta)
                (run_dir / "run.log").write_text("\n".join(cap.full), encoding="utf-8")
                (run_dir / "report.txt").write_text("\n".join(cap.raw), encoding="utf-8")
            except Exception as exc:
                print(f"Warning: Artifact write failed: {type(exc).__name__}: {exc}")
            finally:
                log.removeHandler(cap)

        if not args.no_export:
            log.info("")
            log.info(f"Artifacts: reports/backtests/{run_id}/")
            log.info("  meta.json, signals.csv, trades.csv, metrics.json, report.txt, run.log")
            log.info("Index: reports/backtest_index.csv")

        log.info(f"Report complete. OB engine: {engine_name}. Run ID: {run_id}")
        notify(meta.get("status", "aborted"),
               label=f"{engine_name} {run_id}",
               enabled=not getattr(args, "no_sound", False))


if __name__ == "__main__":
    main()
