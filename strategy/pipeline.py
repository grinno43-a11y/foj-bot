from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np
import pandas as pd

from strategy.cisd import find_m15_cisd, M15CISD
from strategy.entries import find_m15_entry, Entry
from strategy.liquidity import find_h1_sweep_events, H1SweepOfPullback
from strategy.order_blocks import OBDirection, OBStatus, OrderBlock
from strategy.ob_factory import get_ob_scanner, resolve_engine_name
from strategy.signal import build_signal, SETUP_MODEL_OB_MITIGATION, Signal
from strategy.fractal_structure import FractalStructure, StructureState
from strategy.target import find_h4_range, find_target_liquidity
from strategy.reversal import detect_reversal_bias, ReversalContext
from strategy.config import (
    H4_SWING_LOOKBACK, REVERSAL_ALLOWED,
    EXTERNAL_SWING_LOOKBACK, DAILY_REVERSAL_EXPIRY_DAYS,
    MIN_TARGET_RR, MAX_TARGET_RR, MIN_OB_PIPS,
    FILTER_BAD_ARRAYS, REGIME_MODE, REGIME_AT, ALLOW_REVERSAL_OVERRIDE,
    LIVE_ONLY, MAX_SETUP_AGE_HOURS, MAX_ENTRY_DISTANCE_PIPS, HOT_OBS_PER_SYMBOL,
)
from strategy.setup_identity import select_active_setup_ids, setup_id_for_ob


@dataclass
class OBStageTrace:
    ob_index: int
    ob_time: Any
    direction: str
    ob_high: float
    ob_low: float
    poi_type: str
    mitigation_index: Optional[int]
    invalidation_index: Optional[int]
    status: str
    h4_regime: str = "UNKNOWN"
    h1_sweep: Optional[H1SweepOfPullback] = None
    m15_cisd: Optional[M15CISD] = None
    entry: Optional[Entry] = None
    target: Optional[Any] = None
    signal: Optional[Signal] = None
    exit_reason: Optional[str] = None
    departure_index: Optional[int] = None
    confirmation_time: Any = None
    departure_time: Any = None
    tracking_tier: str = "HOT"


@dataclass
class PipelineResult:
    signals: list[Signal] = field(default_factory=list)
    stage_counts: dict[str, int] = field(default_factory=dict)
    traces: list[OBStageTrace] = field(default_factory=list)
    data_summary: dict[str, Any] = field(default_factory=dict)
    h4_states: list[StructureState] = field(default_factory=list)
    h4_times: list[Any] = field(default_factory=list)


def _state_at(states, h4_df, when):
    """Return the latest H4 state whose candle was fully closed by ``when``.

    H4 timestamps are candle OPEN times. A state at index i is not knowable
    until time[i] + 4 hours; using searchsorted on the open alone leaks the
    currently-forming candle at exact boundaries.
    """
    if when is None or not states or h4_df is None or len(h4_df) == 0:
        return None
    opens = pd.to_datetime(h4_df["time"], utc=True)
    closes = opens + pd.Timedelta(hours=4)
    target = pd.to_datetime(when, utc=True)
    eligible = np.flatnonzero((closes <= target).to_numpy())
    if len(eligible) == 0:
        return None
    idx = int(eligible[-1])
    return states[idx] if idx < len(states) else None


def _h1_mitigation_confirmed_at(ob: OrderBlock, h1_df: pd.DataFrame):
    """Close time of the first H1 candle touching the OB after H4 departure."""
    departure = getattr(ob, "departure_time", None)
    if departure is None or h1_df is None or h1_df.empty:
        return None
    start = pd.to_datetime(departure, utc=True) + pd.Timedelta(hours=4)
    work = h1_df.copy()
    work["time"] = pd.to_datetime(work["time"], utc=True)
    work = work[work["time"] >= start]
    if work.empty:
        return None
    touched = work[(work["low"].astype(float) <= float(ob.high)) &
                   (work["high"].astype(float) >= float(ob.low))]
    if touched.empty:
        return None
    confirmed = pd.Timestamp(touched.iloc[0]["time"]) + pd.Timedelta(hours=1)
    # Preserve the caller's timestamp convention. MT5 frames are naive UTC;
    # timezone-aware inputs remain normalized to UTC-aware timestamps.
    first_input_time = pd.Timestamp(h1_df.iloc[0]["time"])
    if first_input_time.tzinfo is None:
        confirmed = confirmed.tz_localize(None)
    return confirmed


def _structural_direction_allows(structural_state, ob_direction, reversal_bias="NONE"):
    """Permit same-bias/ranging setups; opposite bias requires confirmed DRD."""
    if structural_state not in (StructureState.BULLISH, StructureState.BEARISH):
        return True
    if structural_state.value == ob_direction.value:
        return True
    return str(reversal_bias or "NONE").upper() == ob_direction.value


def _regime_allows(state, ob_direction, mode):
    if mode == "none":
        return True
    # Unknown/missing structure is not evidence that a directional regime
    # requirement has been satisfied.
    if state is None:
        return False
    if mode == "no_ranging":
        return state != StructureState.RANGING
    if mode == "direction_match":
        expected = (
            StructureState.BULLISH
            if ob_direction == OBDirection.BULLISH
            else StructureState.BEARISH
        )
        return state == expected
    return True


def _invalidation_confirmed_at(ob: OrderBlock) -> Optional[pd.Timestamp]:
    if ob.invalidation_time is None:
        return None
    return pd.to_datetime(ob.invalidation_time) + pd.Timedelta(hours=4)


def _departure_confirmed_at(ob: OrderBlock) -> Optional[pd.Timestamp]:
    """
    The H4 departure bar is only KNOWABLE at its close. Everything downstream
    (structure filtering, regime, H1 mitigation) must wait for that moment.
    """
    t = getattr(ob, "departure_time", None)
    if t is None:
        return None
    return pd.to_datetime(t) + pd.Timedelta(hours=4)


def _find_ultimate_sweep(ob, h1, m15):
    """
    Walk the sweep-event list ONCE instead of rebuilding the H1 state machine
    on every advance step.

    Old shape: O(events x bars) — each find_h1_sweep_after_mitigation call
    re-ran mitigation discovery, ZigZag and the full anchor loop, then kept
    one event, and was called up to twice per step.

    New shape: O(bars) for the event list + O(events) to walk it.

    Exactly equivalent to the advance-loop: find_h1_sweep_events already gates
    on departure and returns events chronologically, so index advancement is
    the same as advancing start_time. The saw_any_cisd / no_sweep / no_cisd
    attribution is preserved verbatim, INCLUDING the known ADR-021
    conflation — that is a separate fix.
    """
    invalidation_confirmed_at = _invalidation_confirmed_at(ob)
    events = find_h1_sweep_events(ob, h1)
    if not events:
        return None, None, "no_sweep"

    saw_any_cisd = False
    n_events = len(events)
    for i, candidate_sweep in enumerate(events):
        candidate_cisd = find_m15_cisd(
            m15, [], sweep_time=candidate_sweep.sweep_time,
            direction=ob.direction, end_time=invalidation_confirmed_at,
        )
        if candidate_cisd is None:
            continue
        saw_any_cisd = True
        if (
            invalidation_confirmed_at is not None
            and pd.to_datetime(candidate_cisd.cisd_bar_time) > invalidation_confirmed_at
        ):
            return None, None, "invalidated_before_cisd"
        next_sweep = events[i + 1] if i + 1 < n_events else None
        if next_sweep is not None and next_sweep.sweep_time < candidate_cisd.cisd_bar_time:
            continue
        return candidate_sweep, candidate_cisd, "OK"

    # A sweep is a valid lifecycle stage even before a CISD exists. Preserve
    # the latest event so the scheduler can switch from hourly H1 checks to
    # 15-minute M15 checks. The M15 pass will re-evaluate the full sweep list.
    return events[-1], None, "awaiting_cisd"


def _filter_live_signals(signals, m15_df, *, max_setup_age_hours,
                         max_entry_distance_pips, pip_size):
    if not signals or len(m15_df) == 0:
        return []
    last_time = pd.to_datetime(m15_df.iloc[-1]["time"])
    current_price = float(m15_df.iloc[-1]["close"])
    max_age = pd.Timedelta(hours=max_setup_age_hours)
    max_dist = max_entry_distance_pips * pip_size
    kept = []
    for sig in signals:
        if sig.cisd is None or sig.cisd.cisd_bar_time is None:
            continue
        cisd_time = pd.to_datetime(sig.cisd.cisd_bar_time)
        if (last_time - cisd_time) > max_age:
            continue
        window = m15_df[m15_df["time"] > sig.cisd.cisd_bar_time]
        if not window.empty:
            if sig.direction == OBDirection.BULLISH:
                if (window["low"] <= sig.entry_price).any():
                    continue
                if (window["high"] >= sig.tp_price).any():
                    continue
            else:
                if (window["high"] >= sig.entry_price).any():
                    continue
                if (window["low"] <= sig.tp_price).any():
                    continue
        if abs(current_price - sig.entry_price) > max_dist:
            continue
        kept.append(sig)
    return kept


# ============================================================
# TICK SIZE — single source of truth for live, backtest and diagnostics
# ============================================================
_PIP_OVERRIDES: dict[str, float] = {
    "XAUUSD": 0.1, "XAGUSD": 0.1, "XPTUSD": 0.1, "XPDUSD": 0.1,
    "XAUEUR": 0.1, "XAUGBP": 0.1, "XAUCHF": 0.1, "XAUJPY": 1.0,
    "XAGEUR": 0.01, "XAGGBP": 0.01, "XAGJPY": 1.0,
    "USOIL": 0.1, "UKOIL": 0.1, "NATGAS": 0.01, "COPPER": 0.001,
    "DIESEL": 0.1, "COCOA": 1.0, "COFFEE": 0.1, "COTTON": 0.01,
    "SOYBEAN": 0.1, "SUGAR": 0.01, "OJUICE": 0.1,
    "SP500": 0.1, "GER30": 0.1, "GER40": 0.1, "EU50": 0.1,
    "NAS100": 1.0, "US30": 1.0, "UK100": 1.0, "JP225": 1.0,
    "US2000": 0.1, "FRA40": 0.1, "ESP35": 0.1, "ITA40": 0.1,
    "NED25": 0.01, "SUI20": 0.1, "AUS200": 0.1, "HK50": 0.1,
    "SGDIDX": 0.01, "SA40": 0.1, "CHINA50": 0.1, "PLNIDX": 0.1,
    "DXY": 0.01, "VIX": 0.01,
    "BTCUSD": 1.0, "BTCEUR": 1.0, "BTCGBP": 1.0, "BTCCHF": 1.0,
    "ETHUSD": 0.1, "ETHEUR": 0.1, "ETHGBP": 0.1, "ETHCHF": 0.1,
    "LTCUSD": 0.01, "LTCEUR": 0.01, "BCHUSD": 0.1, "BCHEUR": 0.1,
    "XLMUSD": 0.0001, "XLMEUR": 0.0001, "ADAUSD": 0.0001,
    "UNIUSD": 0.001, "TRXUSD": 0.0001, "BATUSD": 0.0001,
    "YFIUSD": 1.0, "DSHUSD": 0.01, "LNKUSD": 0.001, "AVEUSD": 0.001,
}


def _effective_pip_size(symbol: str, price: Optional[float] = None) -> float:
    """
    Explicit override -> FX quote rule -> price-magnitude estimate.
    The quote is the LAST three chars of a 6-letter pair, never a substring
    search, so an index ticker containing 'JPY' cannot be mis-sized.
    """
    s = str(symbol or "").upper().strip()
    if s in _PIP_OVERRIDES:
        return _PIP_OVERRIDES[s]
    if len(s) == 6 and s.isalpha():
        return 0.01 if s[3:] == "JPY" else 0.0001
    if price is not None and price > 0:
        p = float(price)
        if p >= 1000:
            return 1.0
        if p >= 100:
            return 0.1
        if p >= 10:
            return 0.01
        if p >= 1:
            return 0.001
        return 0.0001
    return 0.0001


def run_pipeline_on_data(
    symbol, h4, h1, m15, d1=None, *,
    sl_buffer=0.0001, pip_size=0.0001,
    max_entry_distance_pips=MAX_ENTRY_DISTANCE_PIPS,
    max_setup_age_hours=MAX_SETUP_AGE_HOURS, verbose=False,
    regime_mode=REGIME_MODE, regime_at=REGIME_AT,
    filter_bad_arrays=FILTER_BAD_ARRAYS,
    allow_reversal_override=ALLOW_REVERSAL_OVERRIDE,
    min_target_rr=MIN_TARGET_RR, max_target_rr=MAX_TARGET_RR,
    min_ob_pips=MIN_OB_PIPS,
    ob_engine=None,
) -> PipelineResult:
    """
    NO MINIMUM STOP SIZE. Any geometrically valid entry is tradeable; the
    only cushion is sl_buffer beyond the locked sweep extreme.
    """
    counts = {
        "h4_obs": 0, "h4_departures": 0,
        "skipped_invalidated_before_departure": 0,
        "trend_filtered_out": 0, "reversal_overrides": 0, "bad_array_filtered": 0,
        "invalidated_before_cisd": 0, "h1_sweeps": 0, "m15_cisds": 0,
        "entries": 0, "targets": 0, "rr_out_of_band": 0, "signals": 0,
    }

    h4 = h4.reset_index(drop=True)
    h1 = h1.reset_index(drop=True)
    m15 = m15.reset_index(drop=True)

    engine_name = resolve_engine_name(ob_engine)
    lux_h4 = FractalStructure(length=H4_SWING_LOOKBACK)
    h4_states, h4_swings = lux_h4.process(h4)

    obs = get_ob_scanner(engine_name).scan(h4)
    counts["h4_obs"] = len(obs)

    # Hot memory: newest two non-invalidated OBs per symbol. Older
    # unmitigated zones remain in SQLite as COLD; they are still included in
    # H4 lifecycle checks but skip repeated H1/M15 state-machine work.
    hot_ids = select_active_setup_ids(
        symbol, obs, limit=HOT_OBS_PER_SYMBOL
    )

    signals, traces = [], []
    for ob in obs:
        departure_eval_time = _departure_confirmed_at(ob)
        mitigation_eval_time = _h1_mitigation_confirmed_at(ob, h1)
        if regime_at == "mitigation":
            eval_time = mitigation_eval_time
        elif regime_at == "both":
            eval_time = mitigation_eval_time
        else:  # departure (and legacy/unknown values)
            eval_time = departure_eval_time

        regime_state = _state_at(h4_states, h4, eval_time)
        departure_state = _state_at(h4_states, h4, departure_eval_time)
        regime_str = regime_state.value if regime_state else "UNKNOWN"

        trace = OBStageTrace(
            ob_index=ob.index, ob_time=ob.time, direction=ob.direction.value,
            ob_high=ob.high, ob_low=ob.low, poi_type=ob.poi_type,
            mitigation_index=ob.mitigation_index,
            invalidation_index=ob.invalidation_index,
            status=ob.status.value, h4_regime=regime_str,
            departure_index=ob.departure_index,
            confirmation_time=ob.confirmation_time,
            departure_time=ob.departure_time,
            tracking_tier=(
                "HOT" if setup_id_for_ob(symbol, ob) in hot_ids
                or ob.status == OBStatus.MITIGATED else "COLD"
            ),
        )
        traces.append(trace)

        # Cold archive entries are older, still-unmitigated H4 zones. Keep
        # their OB identity and H4 invalidation/mitigation information, but
        # do not run the expensive H1/M15 sequence until they are promoted.
        if trace.tracking_tier == "COLD" and ob.status == OBStatus.ACTIVE:
            trace.exit_reason = "cold archive: older unmitigated H4 OB"
            continue

        if ob.status == OBStatus.INVALIDATED:
            trace.exit_reason = "H4 OB already invalidated"
            continue
        if ob.departure_index is None:
            trace.exit_reason = "no H4 departure"
            continue
        counts["h4_departures"] += 1
        if (
            ob.invalidation_index is not None
            and ob.invalidation_index <= ob.departure_index
        ):
            counts["skipped_invalidated_before_departure"] += 1
            trace.exit_reason = "invalidated before/at departure"
            continue

        # REGIME_AT=mitigation is specifically the first H1 touch after the
        # H4 departure bar has closed. Do not advance the setup until that H1
        # candle itself has closed and its regime can be evaluated.
        needs_mitigation = regime_at in ("mitigation", "both")
        if needs_mitigation and mitigation_eval_time is None:
            trace.exit_reason = "awaiting H1 mitigation candle close"
            continue
        if eval_time is None:
            trace.exit_reason = "awaiting confirmed regime decision time"
            continue

        reversal_ctx = ReversalContext(bias="NONE")
        if allow_reversal_override and REVERSAL_ALLOWED and d1 is not None:
            reversal_ctx = detect_reversal_bias(
                d1, h4, as_of_time=eval_time,
                expiry_days=DAILY_REVERSAL_EXPIRY_DAYS,
                ext_lookback=EXTERNAL_SWING_LOOKBACK,
            )

        # Directional permission is independent of the optional regime filter:
        # an opposite-bias OB cannot proceed until the existing DRD detector
        # confirms that opposite direction. The H4 fractal algorithm itself
        # remains unchanged; only its already-computed state is consumed here.
        if not _structural_direction_allows(
            departure_state, ob.direction, reversal_ctx.bias
        ):
            counts["trend_filtered_out"] += 1
            trace.exit_reason = (
                f"opposite H4 structural bias ({departure_state.value}); "
                "awaiting DRD confirmation"
            )
            continue
        if (departure_state in (StructureState.BULLISH, StructureState.BEARISH)
                and departure_state.value != ob.direction.value):
            counts["reversal_overrides"] += 1

        if regime_mode != "none" and regime_at in ("departure", "mitigation", "both"):
            states_to_check = []
            if regime_at in ("departure", "both"):
                states_to_check.append((departure_state, "departure"))
            if regime_at in ("mitigation", "both"):
                states_to_check.append((regime_state, "H1 mitigation"))
            rejected = [(state, label) for state, label in states_to_check
                        if not _regime_allows(state, ob.direction, regime_mode)]
            if rejected:
                if reversal_ctx.bias != ob.direction.value:
                    counts["trend_filtered_out"] += 1
                    failed_state, failed_at = rejected[-1]
                    failed_label = failed_state.value if failed_state else "UNKNOWN"
                    trace.exit_reason = f"H4 regime at {failed_at}: {failed_label}"
                    continue
                counts["reversal_overrides"] += 1

        # Structure must be KNOWABLE at eval_time: prefer confirmed_time.
        # Preserve the original H4 range snapshot at the OB departure close;
        # later H4 swings formed while waiting for H1 mitigation must not
        # retroactively change this setup's array/range context.
        structure_as_of_time = departure_eval_time
        pts_before = [
            p for p in h4_swings
            if getattr(p, "confirmed_time", None) is not None
            and pd.to_datetime(p.confirmed_time, utc=True)
            <= pd.to_datetime(structure_as_of_time, utc=True)
        ]
        if not pts_before:
            pts_before = [
                p for p in h4_swings
                if pd.to_datetime(p.pivot_time, utc=True)
                <= pd.to_datetime(structure_as_of_time, utc=True)
            ]

        range_high, range_low = find_h4_range(pts_before)
        if range_high is None or range_low is None:
            trace.exit_reason = "no H4 range"
            continue
        eq = (range_high + range_low) / 2.0
        ob_mid = (ob.high + ob.low) / 2.0
        is_discount = ob_mid < eq
        if filter_bad_arrays:
            if ob.direction == OBDirection.BULLISH and not is_discount:
                counts["bad_array_filtered"] += 1
                trace.exit_reason = "Bad Array (Bullish Premium)"
                continue
            if ob.direction == OBDirection.BEARISH and is_discount:
                counts["bad_array_filtered"] += 1
                trace.exit_reason = "Bad Array (Bearish Discount)"
                continue

        sweep, cisd, reason = _find_ultimate_sweep(ob, h1, m15)
        if reason == "invalidated_before_cisd":
            counts["invalidated_before_cisd"] += 1
            trace.exit_reason = "invalidated before CISD"
            continue
        if sweep is not None:
            trace.h1_sweep = sweep
            counts["h1_sweeps"] += 1
        if cisd is None:
            trace.exit_reason = reason
            continue
        trace.m15_cisd = cisd
        counts["m15_cisds"] += 1

        entry = find_m15_entry(
            m15, cisd,
            sweep_high=sweep.sweep_high, sweep_low=sweep.sweep_low,
            sl_buffer=sl_buffer, pip_size=pip_size, min_ob_pips=min_ob_pips,
        )
        if entry is None:
            trace.exit_reason = "no valid M15 entry"
            continue
        trace.entry = entry
        counts["entries"] += 1

        risk = abs(entry.entry_price - entry.sl_price)
        target = find_target_liquidity(
            h4_swings, direction=ob.direction,
            entry_price=entry.entry_price, sl_price=entry.sl_price,
            range_high=None, range_low=None,
            before_time=cisd.cisd_bar_time,
            min_rr=min_target_rr,
        )
        if target is None:
            trace.exit_reason = "no valid H4 swing target"
            continue
        if risk > 0 and max_target_rr > 0:
            if abs(target.price - entry.entry_price) / risk > max_target_rr:
                counts["rr_out_of_band"] += 1
                trace.exit_reason = "target RR above cap"
                continue
        trace.target = target
        counts["targets"] += 1

        try:
            sig = build_signal(
                instrument=symbol, setup_model=SETUP_MODEL_OB_MITIGATION,
                entry=entry, target=target, cisd=cisd, ob=ob, h1_sweep=sweep,
            )
        except ValueError as exc:
            trace.exit_reason = f"build_signal rejected: {exc}"
            continue
        trace.signal = sig
        signals.append(sig)
        counts["signals"] += 1

    # Uniqueness: direction + CISD candle. A buy and a sell confirming on the
    # same candle are both valid and both kept.
    seen = set()
    unique = []
    for sig in signals:
        key = (sig.direction, sig.cisd.cisd_bar_index if sig.cisd else None)
        if key in seen:
            continue
        seen.add(key)
        unique.append(sig)
    unique.sort(key=lambda s: (
        s.cisd.cisd_bar_time
        if s.cisd and s.cisd.cisd_bar_time is not None
        else pd.Timestamp("1900-01-01")
    ))
    counts["signals"] = len(unique)

    return PipelineResult(
        signals=unique, stage_counts=counts, traces=traces,
        data_summary={"ob_engine": engine_name, "pip_size": pip_size},
        h4_states=h4_states,
        h4_times=list(h4["time"].values) if len(h4) else [],
    )


def run_pipeline(
    symbol="EURUSD", regime_mode=REGIME_MODE, regime_at=REGIME_AT,
    filter_bad_arrays=FILTER_BAD_ARRAYS,
    allow_reversal_override=ALLOW_REVERSAL_OVERRIDE,
    min_target_rr=MIN_TARGET_RR, max_target_rr=MAX_TARGET_RR,
    min_ob_pips=MIN_OB_PIPS,
    live_only=LIVE_ONLY,
    max_setup_age_hours=MAX_SETUP_AGE_HOURS,
    max_entry_distance_pips=MAX_ENTRY_DISTANCE_PIPS,
    ob_engine=None, **kwargs,
):
    from data.market_data import get_candles, _closed_candles
    # Closed-bar enforcement: this direct-fetch path must never evaluate the
    # forming candle. The live alert paths (lifecycle/fast_monitor) enforce
    # the same rule at their own fetch boundary.
    h4 = _closed_candles(get_candles(symbol, "H4", 500), "H4").reset_index(drop=True)
    h1 = _closed_candles(get_candles(symbol, "H1", 8000), "H1").reset_index(drop=True)
    m15 = _closed_candles(get_candles(symbol, "M15", 20000), "M15").reset_index(drop=True)
    d1 = _closed_candles(get_candles(symbol, "D1", 100), "D1").reset_index(drop=True)

    # Size AFTER the fetch so an unlisted instrument uses its real price.
    ref_price = None
    if not m15.empty:
        ref_price = float(m15.iloc[-1]["close"])
    elif not h4.empty:
        ref_price = float(h4.iloc[-1]["close"])
    pip = _effective_pip_size(symbol, ref_price)
    sl_buf = kwargs.pop("sl_buffer", pip)

    result = run_pipeline_on_data(
        symbol, h4, h1, m15, d1,
        regime_mode=regime_mode, regime_at=regime_at,
        filter_bad_arrays=filter_bad_arrays,
        allow_reversal_override=allow_reversal_override,
        min_target_rr=min_target_rr, max_target_rr=max_target_rr,
        min_ob_pips=min_ob_pips,
        pip_size=pip, sl_buffer=sl_buf,
        max_setup_age_hours=max_setup_age_hours,
        max_entry_distance_pips=max_entry_distance_pips,
        ob_engine=ob_engine, **kwargs,
    )
    if live_only:
        result.signals = _filter_live_signals(
            result.signals, m15,
            max_setup_age_hours=max_setup_age_hours,
            max_entry_distance_pips=max_entry_distance_pips,
            pip_size=pip,
        )
    result.stage_counts["live_signals"] = len(result.signals)
    return result