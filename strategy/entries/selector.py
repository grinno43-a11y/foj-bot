"""
strategy/entries/selector.py

Orchestration only. Detection lives in the model modules.

ENTRY MODEL ENABLEMENT
----------------------
The strategy default comes from config.ENABLED_ENTRY_MODELS and is resolved
at CALL time, so live, backtest and diagnostics all inherit the same switch
without each caller having to remember to pass it.

Option (b) fall-through:
    If a CISD classifies as INDUCEMENT but M15_INDUCEMENT is disabled, the
    setup is NOT rejected. The selector falls through to the normal OB/FVG
    candidate search on that same CISD, restricted to enabled models.

Explicit `enabled_models=` overrides config for unit tests and diagnostics.
"""
from __future__ import annotations

from typing import Optional, Sequence

import pandas as pd

import strategy.config as cfg
from strategy.config import MIN_OB_PIPS
from strategy.cisd import M15CISD
from strategy.entries.base import (
    Entry,
    MODEL_OB,
    MODEL_FVG,
    MODEL_INDUCEMENT,
    DEFAULT_ENTRY_PREFERENCE,
    valid_price_direction,
)
from strategy.entries.order_block import find_ob_candidate
from strategy.entries.fvg import find_fvg_candidate
from strategy.entries.inducement import build_inducement_entry

ALL_ENTRY_MODELS = (MODEL_OB, MODEL_FVG, MODEL_INDUCEMENT)


def _resolve_enabled(enabled_models: Optional[Sequence[str]]) -> tuple[str, ...]:
    raw = (
        enabled_models
        if enabled_models is not None
        else getattr(cfg, "ENABLED_ENTRY_MODELS", ALL_ENTRY_MODELS)
    )
    if isinstance(raw, str):
        raw = (raw,)
    out: list[str] = []
    for model in raw or ():
        key = str(model).strip().upper()
        if key in ALL_ENTRY_MODELS and key not in out:
            out.append(key)
    return tuple(out)


def find_m15_entry(
    m15_df: pd.DataFrame,
    cisd: M15CISD,
    *,
    sweep_high: float,
    sweep_low: float,
    sl_buffer: float = 0.0002,
    pip_size: float = 0.0001,
    min_ob_pips: float = MIN_OB_PIPS,
    entry_preference: tuple[str, ...] = DEFAULT_ENTRY_PREFERENCE,
    enabled_models: Optional[Sequence[str]] = None,
) -> Optional[Entry]:
    """
    Two paths, deliberately asymmetric:

    INDUCEMENT — chosen by cisd.model (pivot_count > 2), builds directly,
                 but ONLY if M15_INDUCEMENT is enabled.

    STANDARD / FALLBACK — OB and FVG candidates compete via entry_preference,
                 restricted to enabled models. This also handles an
                 INDUCEMENT-classified CISD when IDM is disabled.
    """
    required = {"open", "high", "low", "close", "time"}
    if cisd is None or not required.issubset(m15_df.columns):
        return None
    if cisd.cisd_bar_index >= len(m15_df):
        return None

    enabled = _resolve_enabled(enabled_models)
    if not enabled:
        return None

    df = m15_df.reset_index(drop=True)
    is_bull = cisd.is_bullish
    stop = float(sweep_low) - sl_buffer if is_bull else float(sweep_high) + sl_buffer
    min_size = min_ob_pips * pip_size
    sweep_idx = int(cisd.sweep_start_index or 0)

    # Direct INDUCEMENT path only when the model is enabled.
    if cisd.model == "INDUCEMENT" and MODEL_INDUCEMENT in enabled:
        return build_inducement_entry(
            df, cisd,
            sweep_high=sweep_high, sweep_low=sweep_low, sl_buffer=sl_buffer,
        )

    # Option (b): disabled IDM falls through to OB/FVG on the same CISD.
    preference = tuple(
        model for model in entry_preference
        if model in enabled and model != MODEL_INDUCEMENT
    )
    if not preference:
        return None

    candidates = {}

    if MODEL_OB in enabled:
        ob = find_ob_candidate(df, cisd, min_size=min_size, sweep_idx=sweep_idx)
        if ob is not None:
            idx, high, low = ob
            candidates[MODEL_OB] = (idx, high if is_bull else low, high, low)

    if MODEL_FVG in enabled:
        fvg = find_fvg_candidate(df, cisd, sweep_idx=sweep_idx)
        if fvg is not None:
            idx, lower, upper = fvg
            candidates[MODEL_FVG] = (idx, (lower + upper) / 2.0, upper, lower)

    for model in preference:
        if model not in candidates:
            continue
        idx, price, zone_high, zone_low = candidates[model]
        if not valid_price_direction(is_bull, price, stop):
            continue
        return Entry(
            direction=cisd.direction,
            model=model,
            entry_price=float(price),
            sl_price=stop,
            ob_candle_index=idx if model == MODEL_OB else None,
            ob_high=zone_high if model == MODEL_OB else None,
            ob_low=zone_low if model == MODEL_OB else None,
            reference_index=idx,
            zone_high=float(zone_high),
            zone_low=float(zone_low),
        )

    return None
