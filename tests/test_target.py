from types import SimpleNamespace

import pytest

from strategy.order_blocks import OBDirection
from strategy.target import find_target_liquidity


def swing(i, price, point_type, pivot_time, confirmed_time=None):
    return SimpleNamespace(
        pivot_index=i, price=price, point_type=point_type,
        pivot_time=pivot_time, confirmed_time=confirmed_time or pivot_time,
    )


def test_bullish_target_uses_highest_confirmed_h4_swing_high_above_entry():
    swings = [
        swing(1, 1.0980, "LH", "2026-01-01", "2026-01-01 04:00"),
        swing(2, 1.1000, "HH", "2026-01-02", "2026-01-02 04:00"),
        swing(3, 1.0960, "LH", "2026-01-03", "2026-01-03 04:00"),
    ]
    target = find_target_liquidity(
        swings, direction=OBDirection.BULLISH, entry_price=1.0900,
        sl_price=1.0850, before_time="2026-01-04", min_rr=0.0,
    )
    assert target is not None
    assert target.price == pytest.approx(1.1000)
    assert target.source_point_type == "HH"


def test_bearish_target_uses_lowest_confirmed_h4_swing_low_below_entry():
    swings = [
        swing(1, 1.0950, "LL", "2026-01-01", "2026-01-01 04:00"),
        swing(2, 1.0980, "HL", "2026-01-02", "2026-01-02 04:00"),
        swing(3, 1.0930, "LL", "2026-01-03", "2026-01-03 04:00"),
    ]
    target = find_target_liquidity(
        swings, direction=OBDirection.BEARISH, entry_price=1.1080,
        sl_price=1.1130, before_time="2026-01-04", min_rr=0.0,
    )
    assert target is not None
    assert target.price == pytest.approx(1.0930)
    assert target.source_point_type == "LL"


def test_unconfirmed_future_swing_is_not_eligible():
    swings = [
        swing(1, 1.0950, "LL", "2026-01-01", "2026-01-01 04:00"),
        swing(2, 1.0800, "LL", "2026-01-02", "2026-01-05 04:00"),
    ]
    target = find_target_liquidity(
        swings, direction=OBDirection.BEARISH, entry_price=1.1000,
        sl_price=1.1050, before_time="2026-01-04", min_rr=0.0,
    )
    assert target is not None
    assert target.price == pytest.approx(1.0950)


def test_bearish_target_above_entry_is_rejected():
    swings = [swing(1, 1.1020, "HL", "2026-01-01")]
    target = find_target_liquidity(
        swings, direction=OBDirection.BEARISH, entry_price=1.1000,
        sl_price=1.1050, min_rr=0.0,
    )
    assert target is None


def test_bullish_target_below_entry_is_rejected():
    swings = [swing(1, 1.0900, "LH", "2026-01-01")]
    target = find_target_liquidity(
        swings, direction=OBDirection.BULLISH, entry_price=1.0950,
        sl_price=1.0900, min_rr=0.0,
    )
    assert target is None


def test_target_must_meet_minimum_rr():
    swings = [swing(1, 1.1020, "HH", "2026-01-01")]
    target = find_target_liquidity(
        swings, direction=OBDirection.BULLISH, entry_price=1.1000,
        sl_price=1.0990, min_rr=3.0,
    )
    assert target is None
