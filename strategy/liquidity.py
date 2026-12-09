from __future__ import annotations

import weakref
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np
import pandas as pd

from strategy.order_blocks import OBDirection, OrderBlock
from strategy.zigzag import ZigZagEngine
from strategy.config import (
    H1_PIVOT_LOOKBACK, H1_RANGE_QUALIFY_BARS,
    H1_MITIGATION_BAR_MINUTES, H1_SWEEP_BAR_MINUTES,
)


# ============================================================
# DATA MODEL
# ============================================================

@dataclass
class H1SweepOfPullback:
    # Original fields — names and positions preserved.
    sweep_index: int
    sweep_time: Any
    sweep_price: float
    sweep_high: float
    sweep_low: float
    h4_ob: OrderBlock

    liquidity_index: Optional[int] = None
    liquidity_time: Any = None
    liquidity_price: Optional[float] = None
    liquidity_confirmation_index: Optional[int] = None
    reaction_index: Optional[int] = None

    mitigation_index: Optional[int] = None
    mitigation_time: Any = None
    mitigation_high: Optional[float] = None
    mitigation_low: Optional[float] = None

    sweep_level: Optional[float] = None
    pullback_index: Optional[int] = None
    pullback_time: Any = None
    pullback_price: Optional[float] = None

    # Cascading-anchor / dual-gate state.
    anchor_index: Optional[int] = None
    anchor_time: Any = None
    anchor_high: Optional[float] = None
    anchor_low: Optional[float] = None
    cascade_count: int = 0
    qualification_method: Optional[str] = None
    qualification_index: Optional[int] = None
    qualification_time: Any = None
    cycle_number: int = 1

    # Sweep state.
    event_kind: Optional[str] = None
    ratchet_count: int = 0

    # New compatibility/diagnostic field.
    extension_count: int = 0


def sweep_breached(
    direction: Any,
    sweep_high: float,
    sweep_low: float,
    bar_high: float,
    bar_low: float,
) -> bool:
    """
    Post-CISD invalidation.

    Bullish: price trades strictly below the locked sweep low.
    Bearish: price trades strictly above the locked sweep high.

    Equality does not constitute a breach.
    """
    bullish = str(
        getattr(direction, "value", direction)
    ).upper() == "BULLISH"

    if bullish:
        return float(bar_low) < float(sweep_low)

    return float(bar_high) > float(sweep_high)


# ============================================================
# PREPARED FRAME
# ============================================================

@dataclass
class H1Prepared:
    times: pd.DatetimeIndex
    tlist: list
    highs: np.ndarray
    lows: np.ndarray
    n: int


def prepare_h1(h1_df: pd.DataFrame) -> H1Prepared:
    """
    Prepare H1 arrays once for repeated OB processing.
    """
    work = h1_df.reset_index(drop=True)

    times = pd.DatetimeIndex(
        pd.to_datetime(work["time"])
    )

    return H1Prepared(
        times=times,
        tlist=times.tolist(),
        highs=work["high"].astype(float).to_numpy(),
        lows=work["low"].astype(float).to_numpy(),
        n=len(work),
    )


class _PreparedCache:
    """
    Single-entry weak-reference cache.

    Cache identity is based on the actual DataFrame object,
    rather than id(), preventing object-ID reuse problems.

    Length and final timestamp are also checked.
    """

    __slots__ = ("_ref", "_len", "_last", "_prep")

    def __init__(self):
        self._ref = None
        self._len = -1
        self._last = None
        self._prep = None

    def get(self, df: pd.DataFrame) -> H1Prepared:
        current = self._ref() if self._ref is not None else None

        n = len(df)
        last = df["time"].iloc[-1] if n else None

        if (
            current is df
            and self._len == n
            and self._last == last
            and self._prep is not None
        ):
            return self._prep

        prepared = prepare_h1(df)

        try:
            self._ref = weakref.ref(df)
        except TypeError:
            self._ref = None

        self._len = n
        self._last = last
        self._prep = prepared

        return prepared


_CACHE = _PreparedCache()


# ============================================================
# EVENT ENGINE
# ============================================================

def find_h1_sweep_events(
    ob: OrderBlock,
    h1_df: pd.DataFrame,
    *,
    pivot_prd: int = H1_PIVOT_LOOKBACK,
    mitigation_bar_minutes: int = H1_MITIGATION_BAR_MINUTES,
    sweep_bar_minutes: int = H1_SWEEP_BAR_MINUTES,
    range_qualify_bars: int = H1_RANGE_QUALIFY_BARS,
    prepared: Optional[H1Prepared] = None,
) -> list[H1SweepOfPullback]:
    """
    H1-native liquidity event engine.

    H4 establishes the departure gate.
    H1 establishes mitigation, the cascading anchor, qualification,
    sweep opening and subsequent sweep extensions.

    EVENT LIFECYCLE
    ---------------

    1. H4 DEPARTURE
       A recorded H4 departure is mandatory.

       H1 scanning starts after the H4 departure candle closes:
           departure_time + mitigation_bar_minutes

    2. H1 MITIGATION
       First H1 candle that touches the OB after the departure gate.

       This candle establishes the initial anchor.

    3. CASCADING ANCHOR
       Before qualification, a candle breaking the anchor replaces it.

       Bullish: a lower low.
       Bearish: a higher high.

       Pending qualification is reset.

    4. DUAL QUALIFICATION
       PIVOT:
           Confirmed ZigZag pivot beyond the anchor.

       RANGE:
           Consecutive candles fully contained in the reference candle.

       Whichever qualifies first freezes the anchor.

    5. SWEEP OPENING
       First candle strictly after qualification that crosses
       the frozen anchor.

       Event: SWEEP

    6. SWEEP EXTENSION
       Once opened, only a strictly deeper extreme updates the raid.

       Bullish: lower low.
       Bearish: higher high.

       Event: SWEEP_EXTENDED

       No new qualification or cycle is required.

       Shallower recrosses are ignored.

    7. H4 INVALIDATION
       Scanning terminates at the H4 invalidation confirmation time.

    All events are returned chronologically.
    """

    required = {"time", "high", "low"}

    if (
        not required.issubset(h1_df.columns)
        or h1_df.empty
        or pivot_prd < 2
        or mitigation_bar_minutes < 1
        or sweep_bar_minutes < 1
        or range_qualify_bars < 1
    ):
        return []

    prep = prepared if prepared is not None else _CACHE.get(h1_df)

    if prep.n != len(h1_df):
        raise ValueError(
            "Prepared H1 data length does not match h1_df."
        )

    times = prep.times
    tlist = prep.tlist
    highs = prep.highs
    lows = prep.lows
    n = prep.n

    bullish = ob.direction == OBDirection.BULLISH

    # ========================================================
    # 1. H4 DEPARTURE GATE + H1 MITIGATION
    # ========================================================

    mitigation_idx: Optional[int] = None

    departure_time = getattr(ob, "departure_time", None)

    if departure_time is not None:

        # H4 departure candle must have closed before H1 scanning.
        scan_from = (
            pd.to_datetime(departure_time)
            + pd.Timedelta(minutes=mitigation_bar_minutes)
        )

        start = int(
            times.searchsorted(scan_from, side="left")
        )

        for i in range(start, n):

            if (
                lows[i] <= ob.high
                and highs[i] >= ob.low
            ):
                mitigation_idx = i
                break

    elif getattr(ob, "mitigation_time", None) is not None:

        # Legacy pathway:
        # H4 has already recorded mitigation.
        #
        # Preserve the original time-window behaviour.

        start_ts = pd.to_datetime(ob.mitigation_time)

        end_ts = (
            start_ts
            + pd.Timedelta(minutes=mitigation_bar_minutes)
        )

        lo_idx = int(
            times.searchsorted(start_ts, side="left")
        )

        hi_idx = int(
            times.searchsorted(end_ts, side="left")
        )

        for i in range(lo_idx, hi_idx):

            if (
                lows[i] <= ob.high
                and highs[i] >= ob.low
            ):
                mitigation_idx = i
                break

    # No H4 departure or legacy mitigation:
    # no valid H1 setup.

    if mitigation_idx is None:
        return []

    # ========================================================
    # 2. H4 INVALIDATION CUTOFF
    # ========================================================

    cutoff = n

    invalidation_time = getattr(
        ob, "invalidation_time", None
    )

    if invalidation_time is not None:

        confirmed_at = (
            pd.to_datetime(invalidation_time)
            + pd.Timedelta(minutes=mitigation_bar_minutes)
        )

        cutoff = int(
            times.searchsorted(confirmed_at, side="left")
        )

    if mitigation_idx >= cutoff:
        return []

    # ========================================================
    # 3. CAUSAL ZIGZAG PIVOT CONFIRMATIONS
    # ========================================================

    zz_slice = pd.DataFrame({
        "high": highs[mitigation_idx:cutoff],
        "low": lows[mitigation_idx:cutoff],
    })

    # confirmation bar -> (pivot index, price, is_high)
    events_by_bar: dict[int, tuple[int, float, bool]] = {}

    previous_state = []

    engine = ZigZagEngine(prd=pivot_prd)

    for local_idx, state in engine.process_states(zz_slice):

        if (
            previous_state
            and len(state) > len(previous_state)
        ):
            pivot = previous_state[-1]

            confirmation_idx = mitigation_idx + local_idx
            pivot_idx = mitigation_idx + int(pivot.index)

            events_by_bar[confirmation_idx] = (
                pivot_idx,
                float(pivot.price),
                bool(pivot.is_high),
            )

        previous_state = state

    # ========================================================
    # 4. INITIAL ANCHOR
    # ========================================================

    anchor_idx = mitigation_idx

    anchor_low = float(lows[mitigation_idx])
    anchor_high = float(highs[mitigation_idx])

    ref_low = anchor_low
    ref_high = anchor_high

    last_reset_idx = mitigation_idx

    # Qualification state.
    ever_qualified = False
    qualified = False

    q_idx: Optional[int] = None
    q_method: Optional[str] = None
    q_pivot: Optional[tuple[int, float]] = None

    # Sweep state.
    sweep_opened = False
    sweep_extreme: Optional[float] = None

    contain = 0
    cascades = 0
    extensions = 0

    sweeps: list[dict] = []

    # ========================================================
    # EVENT RECORDER
    # ========================================================

    def record_event(
        i: int,
        lo: float,
        hi: float,
        kind: str,
    ) -> None:

        sweeps.append({
            "sweep_index": i,
            "sweep_time": tlist[i],

            "sweep_high": hi,
            "sweep_low": lo,

            "kind": kind,

            "extensions": extensions,

            "q_idx": q_idx,
            "q_method": q_method,
            "q_pivot": q_pivot,
        })

    # ========================================================
    # 5. MAIN STATE MACHINE
    # ========================================================

    for i in range(mitigation_idx + 1, cutoff):

        lo = float(lows[i])
        hi = float(highs[i])

        extreme = lo if bullish else hi

        crossed_anchor = (
            lo < anchor_low
            if bullish
            else hi > anchor_high
        )

        # ----------------------------------------------------
        # POST-OPENING STATE
        # ----------------------------------------------------
        #
        # Once a sweep opens, qualification and cycle logic
        # are permanently disabled for this raid.
        #
        # Only genuinely deeper extremes extend the sweep.
        #
        # This prevents shallower recrosses from generating
        # duplicate events or resetting the locked extreme.
        # ----------------------------------------------------

        if sweep_opened:

            deeper = (
                extreme < sweep_extreme
                if bullish
                else extreme > sweep_extreme
            )

            if deeper:

                extensions += 1
                sweep_extreme = extreme

                record_event(
                    i,
                    lo,
                    hi,
                    "SWEEP_EXTENDED",
                )

            continue

        # ----------------------------------------------------
        # PRE-QUALIFICATION CASCADING ANCHOR
        # ----------------------------------------------------

        if not qualified:

            if not ever_qualified and crossed_anchor:

                anchor_idx = i

                anchor_low = lo
                anchor_high = hi

                ref_low = lo
                ref_high = hi

                last_reset_idx = i

                contain = 0
                cascades += 1

                continue

            # ------------------------------------------------
            # RANGE QUALIFICATION
            # ------------------------------------------------

            if hi <= ref_high and lo >= ref_low:
                contain += 1
            else:
                contain = 0

            range_ok = contain >= range_qualify_bars

            # ------------------------------------------------
            # PIVOT QUALIFICATION
            # ------------------------------------------------

            ev = events_by_bar.get(i)

            pivot_ok = (
                ev is not None
                and ev[2] == bullish
                and ev[0] > last_reset_idx
                and (
                    ev[1] > anchor_low
                    if bullish
                    else ev[1] < anchor_high
                )
            )

            if pivot_ok:

                qualified = True
                ever_qualified = True

                q_idx = i
                q_method = "PIVOT"
                q_pivot = (ev[0], ev[1])

            elif range_ok:

                qualified = True
                ever_qualified = True

                q_idx = i
                q_method = "RANGE"
                q_pivot = None

            continue

        # ----------------------------------------------------
        # QUALIFIED: WAIT FOR STRICTLY LATER ANCHOR CROSS
        # ----------------------------------------------------

        if crossed_anchor and q_idx is not None and i > q_idx:

            sweep_opened = True
            sweep_extreme = extreme

            extensions = 0

            record_event(
                i,
                lo,
                hi,
                "SWEEP",
            )

    # ========================================================
    # 6. BUILD PUBLIC EVENTS
    # ========================================================

    if not sweeps:
        return []

    output: list[H1SweepOfPullback] = []

    for event in sweeps:

        pivot = event["q_pivot"]

        pivot_idx = pivot[0] if pivot is not None else None
        pivot_price = pivot[1] if pivot is not None else None

        qualification_idx = event["q_idx"]

        output.append(
            H1SweepOfPullback(

                sweep_index=event["sweep_index"],
                sweep_time=event["sweep_time"],

                sweep_price=(
                    event["sweep_low"]
                    if bullish
                    else event["sweep_high"]
                ),

                sweep_high=event["sweep_high"],
                sweep_low=event["sweep_low"],

                h4_ob=ob,

                liquidity_index=pivot_idx,

                liquidity_time=(
                    tlist[pivot_idx]
                    if pivot_idx is not None
                    else None
                ),

                liquidity_price=pivot_price,

                liquidity_confirmation_index=qualification_idx,

                reaction_index=pivot_idx,

                mitigation_index=mitigation_idx,
                mitigation_time=tlist[mitigation_idx],

                mitigation_high=float(highs[mitigation_idx]),
                mitigation_low=float(lows[mitigation_idx]),

                sweep_level=(
                    anchor_low
                    if bullish
                    else anchor_high
                ),

                pullback_index=pivot_idx,

                pullback_time=(
                    tlist[pivot_idx]
                    if pivot_idx is not None
                    else None
                ),

                pullback_price=pivot_price,

                anchor_index=anchor_idx,
                anchor_time=tlist[anchor_idx],

                anchor_high=anchor_high,
                anchor_low=anchor_low,

                cascade_count=cascades,

                qualification_method=event["q_method"],

                qualification_index=qualification_idx,

                qualification_time=(
                    tlist[qualification_idx]
                    if qualification_idx is not None
                    else None
                ),

                cycle_number=1,

                event_kind=event["kind"],

                ratchet_count=event["extensions"],
                extension_count=event["extensions"],
            )
        )

    return output


# ============================================================
# BACKWARDS-COMPATIBLE SINGLE-EVENT INTERFACE
# ============================================================

def find_h1_sweep_after_mitigation(
    ob: OrderBlock,
    h1_df: pd.DataFrame,
    *,
    start_time: Any = None,
    pivot_prd: int = H1_PIVOT_LOOKBACK,
    mitigation_bar_minutes: int = H1_MITIGATION_BAR_MINUTES,
    sweep_bar_minutes: int = H1_SWEEP_BAR_MINUTES,
    range_qualify_bars: int = H1_RANGE_QUALIFY_BARS,
    prepared: Optional[H1Prepared] = None,
) -> Optional[H1SweepOfPullback]:
    """
    Backwards-compatible single-event interface.

    start_time=None:
        Returns the initial SWEEP.

    start_time=<previous event time>:
        Returns the next SWEEP or SWEEP_EXTENDED event.

    For performance-sensitive callers, use find_h1_sweep_events()
    once and iterate over the resulting list.
    """

    events = find_h1_sweep_events(
        ob,
        h1_df,
        pivot_prd=pivot_prd,
        mitigation_bar_minutes=mitigation_bar_minutes,
        sweep_bar_minutes=sweep_bar_minutes,
        range_qualify_bars=range_qualify_bars,
        prepared=prepared,
    )

    if not events:
        return None

    if start_time is None:
        return events[0]

    reference_time = pd.to_datetime(start_time)

    for event in events:

        if event.sweep_time > reference_time:
            return event

    return None
