from __future__ import annotations

import inspect

import strategy.config as cfg
from strategy.cisd import find_m15_cisd
from strategy.external_structure import ExternalStructure
from strategy.liquidity import (
    find_h1_sweep_events,
    find_h1_sweep_after_mitigation,
)
from strategy.pipeline import run_pipeline_on_data, run_pipeline
from strategy.entries.selector import find_m15_entry
from strategy.zigzag import ZigZagEngine
from strategy.setup_identity import select_active_setup_ids


def test_timeframe_and_structural_defaults_are_centralized():
    assert cfg.H4_BAR_MINUTES == 240
    assert cfg.H1_BAR_MINUTES == 60
    assert cfg.M15_BAR_MINUTES == 15
    assert cfg.H1_MITIGATION_BAR_MINUTES == cfg.H4_BAR_MINUTES
    assert cfg.H1_SWEEP_BAR_MINUTES == cfg.H1_BAR_MINUTES
    assert cfg.M15_CISD_SWEEP_DELAY_MINUTES == cfg.H1_BAR_MINUTES
    assert cfg.EXTERNAL_STRUCTURE_MIN_LOOKBACK == 3
    assert cfg.REVERSAL_MIN_DAILY_BARS == 5
    assert cfg.CISD_STANDARD_MAX_PIVOTS == 2
    assert cfg.LEGACY_FVG_STOP_LOOKBACK_BARS == 30


def test_public_strategy_defaults_follow_config():
    assert inspect.signature(ExternalStructure).parameters["length"].default == cfg.EXTERNAL_SWING_LOOKBACK
    assert inspect.signature(ZigZagEngine).parameters["prd"].default == cfg.ZIGZAG_LOOKBACK
    assert inspect.signature(select_active_setup_ids).parameters["limit"].default == cfg.HOT_OBS_PER_SYMBOL

    for fn in (find_h1_sweep_events, find_h1_sweep_after_mitigation):
        params = inspect.signature(fn).parameters
        assert params["pivot_prd"].default == cfg.H1_PIVOT_LOOKBACK
        assert params["mitigation_bar_minutes"].default == cfg.H1_MITIGATION_BAR_MINUTES
        assert params["sweep_bar_minutes"].default == cfg.H1_SWEEP_BAR_MINUTES
        assert params["range_qualify_bars"].default == cfg.H1_RANGE_QUALIFY_BARS

    assert inspect.signature(find_m15_cisd).parameters["prd"].default == cfg.ZIGZAG_LOOKBACK
    assert inspect.signature(find_m15_cisd).parameters["sweep_bar_minutes"].default == cfg.M15_CISD_SWEEP_DELAY_MINUTES
    assert inspect.signature(find_m15_entry).parameters["min_ob_pips"].default == cfg.MIN_OB_PIPS
    assert inspect.signature(run_pipeline_on_data).parameters["min_ob_pips"].default == cfg.MIN_OB_PIPS
    assert inspect.signature(run_pipeline).parameters["min_ob_pips"].default == cfg.MIN_OB_PIPS
