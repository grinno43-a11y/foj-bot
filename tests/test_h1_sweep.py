from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import unittest
from types import SimpleNamespace

import pandas as pd

from strategy.order_blocks import OBDirection, OrderBlock
from strategy.cisd import find_m15_cisd
from strategy.entries import find_m15_entry
from strategy.liquidity import find_h1_sweep_after_mitigation, sweep_breached

ALL_MODELS = ("M15_OB", "M15_FVG", "M15_INDUCEMENT")


class LiquidityCISDUpgradeTests(unittest.TestCase):
    """H1 stage: H4 departure gate, cascading anchor, dual qualification,
    one sweep that extends only on a deeper extreme."""

    def _h1_data(self, highs, lows):
        times = pd.date_range("2026-01-01 00:00", periods=len(highs), freq="h")
        return pd.DataFrame({"time": times, "high": highs, "low": lows})

    def _ob(self, df, direction, high, low, **kw):
        """
        Default fixture models an OB whose H4 departure bar CLOSED exactly at
        the start of the H1 window, so H1 mitigation may begin at bar 0.
        """
        t0 = df.iloc[0].time
        kw.setdefault("confirmation_time", t0 - pd.Timedelta(hours=4))
        kw.setdefault("departure_time", t0 - pd.Timedelta(hours=4))
        return OrderBlock(
            direction=direction, index=0, time=t0, high=high, low=low, **kw
        )

    def _walk(self, ob, df, **kw):
        out, start = [], None
        while True:
            r = find_h1_sweep_after_mitigation(ob, df, start_time=start, **kw)
            if r is None:
                return out
            out.append(r)
            start = r.sweep_time

    # OB zone [9.0, 10.0].
    # bar1 mitigation (anchor 9.5) -> bar2 cascade (9.2) -> bar5 qualified
    # (pivot 11.5 @ bar4) -> bar7 SWEEP (9.0) -> bar8 SWEEP_EXTENDED (8.8).
    # bar10 re-qualifies and bar11 re-crosses at 8.9 — SHALLOWER, so nothing.
    BULL_H = [11.0, 10.8, 10.2, 10.6, 11.5, 11.0, 10.4, 9.9, 10.0, 10.8, 10.3, 9.7]
    BULL_L = [10.5,  9.5,  9.2,  9.6, 10.4, 10.2,  9.8, 9.0,  8.8,  9.6,  9.1, 8.9]

    def test_bullish_h1_mitigation_cascade_pivot_then_sweep(self):
        df = self._h1_data(self.BULL_H, self.BULL_L)
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0)
        r = find_h1_sweep_after_mitigation(ob, df, pivot_prd=2)
        self.assertIsNotNone(r)
        self.assertEqual(r.mitigation_index, 1)
        self.assertEqual(r.mitigation_low, 9.5)
        self.assertEqual(r.cascade_count, 1)
        self.assertEqual(r.anchor_low, 9.2)
        self.assertEqual(r.qualification_method, "PIVOT")
        self.assertEqual(r.pullback_index, 4)
        self.assertEqual(r.pullback_price, 11.5)
        self.assertEqual(r.qualification_index, 5)
        self.assertEqual(r.sweep_index, 7)
        self.assertEqual(r.sweep_level, 9.2)
        self.assertEqual(r.sweep_low, 9.0)
        self.assertEqual(r.cycle_number, 1)
        self.assertEqual(r.event_kind, "SWEEP")
        self.assertEqual(r.extension_count, 0)

    def test_bearish_mirror_cascade_pivot_then_sweep(self):
        df = self._h1_data(
            highs=[9.5, 10.5, 10.8, 10.4, 9.6, 10.0, 10.6, 11.0],
            lows= [9.0,  9.2,  9.8,  9.4, 8.5,  9.0,  9.6, 10.1],
        )
        ob = self._ob(df, OBDirection.BEARISH, high=11.0, low=10.0)
        r = find_h1_sweep_after_mitigation(ob, df, pivot_prd=2)
        self.assertIsNotNone(r)
        self.assertEqual(r.mitigation_index, 1)
        self.assertEqual(r.mitigation_high, 10.5)
        self.assertEqual(r.anchor_high, 10.8)
        self.assertEqual(r.pullback_index, 4)
        self.assertEqual(r.pullback_price, 8.5)
        self.assertEqual(r.sweep_index, 7)
        self.assertEqual(r.sweep_level, 10.8)
        self.assertEqual(r.sweep_price, 11.0)
        self.assertEqual(r.event_kind, "SWEEP")

    def test_one_sweep_extends_then_ignores_shallower_recross(self):
        """
        REGRESSION GUARD. The deleted CYCLE branch emitted a third event at
        bar11 (8.9) and RESET the running extreme to it, placing the stop
        above the 8.8 the raid had already reached. Only deeper extremes count.
        """
        df = self._h1_data(self.BULL_H, self.BULL_L)
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0)
        events = self._walk(ob, df, pivot_prd=2)
        self.assertEqual([e.sweep_index for e in events], [7, 8])
        opened, extended = events
        self.assertEqual(opened.event_kind, "SWEEP")
        self.assertEqual(opened.sweep_low, 9.0)
        self.assertEqual(extended.event_kind, "SWEEP_EXTENDED")
        self.assertEqual(extended.sweep_low, 8.8)
        self.assertEqual(extended.extension_count, 1)
        self.assertTrue(all(e.cycle_number == 1 for e in events))
        self.assertEqual(len({e.sweep_level for e in events}), 1)
        self.assertEqual(len({e.mitigation_index for e in events}), 1)
        self.assertLess(float(df.iloc[11]["low"]), opened.sweep_level)
        self.assertGreater(float(df.iloc[11]["low"]), 8.8)

    def test_continuous_extremes_are_one_extending_sweep(self):
        df = self._h1_data(
            highs=[11.0, 10.8, 10.2, 10.6, 11.5, 11.0, 10.4, 9.9, 9.8, 9.6, 9.4, 9.2, 9.0],
            lows= [10.5,  9.5,  9.2,  9.6, 10.4, 10.2,  9.8, 9.0, 8.9, 8.7, 8.5, 8.3, 8.1],
        )
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0)
        events = self._walk(ob, df, pivot_prd=2)
        self.assertEqual([e.sweep_index for e in events], [7, 8, 9, 10, 11, 12])
        self.assertEqual(events[0].event_kind, "SWEEP")
        self.assertTrue(all(e.event_kind == "SWEEP_EXTENDED" for e in events[1:]))
        self.assertTrue(all(e.cycle_number == 1 for e in events))
        self.assertEqual(events[-1].sweep_low, 8.1)
        self.assertEqual(events[-1].extension_count, 5)
        self.assertEqual(len({e.sweep_level for e in events}), 1)

    def test_anchor_recross_without_new_extreme_is_not_a_sweep(self):
        df = self._h1_data(
            highs=[11.0, 10.8, 10.2, 10.6, 11.5, 11.0, 10.4, 9.9, 9.8, 9.7, 9.6, 9.5],
            lows= [10.5,  9.5,  9.2,  9.6, 10.4, 10.2,  9.8, 9.0, 8.5, 8.8, 8.9, 9.0],
        )
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0)
        events = self._walk(ob, df, pivot_prd=2)
        self.assertEqual([e.sweep_index for e in events], [7, 8])
        self.assertEqual(events[-1].sweep_low, 8.5)
        for i in (9, 10, 11):
            self.assertLess(float(df.iloc[i]["low"]), events[0].sweep_level)
            self.assertGreater(float(df.iloc[i]["low"]), 8.5)

    def test_extension_bounded_by_invalidation_cutoff(self):
        df = self._h1_data(
            highs=[11.0, 10.8, 10.2, 10.6, 11.5, 11.0, 10.4, 9.9, 9.8, 9.6, 9.4, 9.2, 9.0],
            lows= [10.5,  9.5,  9.2,  9.6, 10.4, 10.2,  9.8, 9.0, 8.9, 8.7, 8.5, 8.3, 8.1],
        )
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0,
                      invalidation_time=df.iloc[6].time)
        events = self._walk(ob, df, pivot_prd=2)
        self.assertEqual([e.sweep_index for e in events], [7, 8, 9])

    def test_post_cisd_breach_of_locked_extreme_invalidates(self):
        self.assertTrue(sweep_breached(OBDirection.BULLISH, 9.9, 9.0, 9.5, 8.9))
        self.assertFalse(sweep_breached(OBDirection.BULLISH, 9.9, 9.0, 9.5, 9.0))
        self.assertTrue(sweep_breached(OBDirection.BEARISH, 10.9, 10.2, 11.0, 10.5))
        self.assertFalse(sweep_breached(OBDirection.BEARISH, 10.9, 10.2, 10.9, 10.5))

    def test_range_gate_qualifies_without_any_pivot(self):
        df = self._h1_data(
            highs=[11.0, 10.8, 10.7, 10.6, 10.5, 10.4, 10.3, 10.1],
            lows= [10.5,  9.5,  9.6,  9.7,  9.8,  9.9, 10.0,  9.3],
        )
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0)
        r = find_h1_sweep_after_mitigation(ob, df, pivot_prd=2)
        self.assertIsNotNone(r)
        self.assertEqual(r.qualification_method, "RANGE")
        self.assertEqual(r.qualification_index, 6)
        self.assertIsNone(r.pullback_index)
        self.assertEqual(r.sweep_index, 7)
        self.assertEqual(r.sweep_level, 9.5)

    def test_range_break_cascades_then_qualifies_on_new_anchor(self):
        df = self._h1_data(
            highs=[11.0, 10.8, 10.7, 10.6, 10.5, 10.4, 10.2, 10.0, 9.9, 9.8, 9.7, 9.6, 9.5],
            lows= [10.5,  9.5,  9.6,  9.7,  9.8,  9.9,  9.3,  9.4, 9.45, 9.5, 9.55, 9.6, 9.1],
        )
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0)
        r = find_h1_sweep_after_mitigation(ob, df, pivot_prd=2)
        self.assertIsNotNone(r)
        self.assertEqual(r.cascade_count, 1)
        self.assertEqual(r.mitigation_low, 9.5)
        self.assertEqual(r.anchor_low, 9.3)
        self.assertEqual(r.qualification_method, "RANGE")
        self.assertEqual(r.qualification_index, 11)
        self.assertEqual(r.sweep_index, 12)
        self.assertEqual(r.sweep_level, 9.3)

    def test_invalidation_cutoff_blocks_sweep(self):
        df = self._h1_data(self.BULL_H, self.BULL_L)
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0,
                      invalidation_time=df.iloc[2].time)
        r = find_h1_sweep_after_mitigation(ob, df, pivot_prd=2)
        self.assertIsNone(r)

    def test_no_h4_departure_means_no_sweep(self):
        """
        The H4 gate. H1 leaves and returns on its own, but without a recorded
        H4 departure there is no setup.
        """
        df = self._h1_data(self.BULL_H, self.BULL_L)
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0,
                      departure_time=None)
        self.assertIsNone(find_h1_sweep_after_mitigation(ob, df, pivot_prd=2))

    def test_h4_departure_gates_the_h1_mitigation_bar(self):
        """
        Departure closes at bar3 -> H1 mitigation cannot occur before bar3.
        Bars 1 and 2 touch the zone but are ignored.
        """
        df = self._h1_data(self.BULL_H, self.BULL_L)
        ob = self._ob(df, OBDirection.BULLISH, high=10.0, low=9.0,
                      departure_time=df.iloc[3].time - pd.Timedelta(hours=4))
        r = find_h1_sweep_after_mitigation(ob, df, pivot_prd=2)
        self.assertIsNotNone(r)
        self.assertEqual(r.mitigation_index, 3)
        self.assertEqual(r.mitigation_low, 9.6)

    def test_legacy_h4_mitigation_time_path(self):
        df = self._h1_data(
            highs=[11.0, 10.8, 10.7, 10.6, 10.5, 10.4, 10.3, 10.1],
            lows= [10.5,  9.5,  9.6,  9.7,  9.8,  9.9, 10.0,  9.3],
        )
        ob = OrderBlock(direction=OBDirection.BULLISH, index=0, time=df.iloc[0].time,
                        high=10.0, low=9.0, mitigation_time=df.iloc[1].time)
        r = find_h1_sweep_after_mitigation(ob, df, pivot_prd=2)
        self.assertIsNotNone(r)
        self.assertEqual(r.mitigation_index, 1)
        self.assertEqual(r.sweep_index, 7)

    # ============================================================
    # M15 CISD / entry tests
    # ============================================================
    def test_cisd_starts_after_h1_sweep_bar_and_uses_inducement_entry(self):
        base = pd.Timestamp("2026-01-01")
        sequence = [
            (10, 8, 9), (12, 9, 11), (11, 7, 8), (10, 8, 9),
            (10, 8.5, 9), (11, 8.2, 10), (10.5, 7.5, 8),
            (10, 8, 9), (10.2, 8.1, 9.5), (9.8, 8.3, 9.2),
            (13, 8.4, 12.5),
        ]
        rows = [(9, 8, 8.5)] * 4 + sequence
        df = pd.DataFrame({
            "time": [base + pd.Timedelta(minutes=15 * i) for i in range(len(rows))],
            "high": [x[0] for x in rows],
            "low": [x[1] for x in rows],
            "open": [x[2] for x in rows],
            "close": [x[2] for x in rows],
        })

        cisd = find_m15_cisd(df, [], sweep_time=base, direction=OBDirection.BULLISH, prd=2)
        self.assertIsNotNone(cisd)
        self.assertEqual(cisd.model, "INDUCEMENT")
        self.assertEqual(cisd.range_high, 12.0)
        self.assertEqual(cisd.range_low, 7.0)
        self.assertEqual(cisd.cisd_level, 12.0)
        self.assertEqual(cisd.inducement_point.price, 7.0)
        self.assertEqual(cisd.sweep_start_index, 4)

        entry = find_m15_entry(
            df, cisd,
            sweep_high=12.0, sweep_low=6.5,
            sl_buffer=0.0002, pip_size=0.0001,
            enabled_models=ALL_MODELS,
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry.model, "M15_INDUCEMENT")
        self.assertEqual(entry.entry_price, 7.0)
        self.assertLess(entry.sl_price, entry.entry_price)
        self.assertAlmostEqual(entry.sl_price, 6.5 - 0.0002)

        rejected = find_m15_entry(
            df, cisd,
            sweep_high=12.0, sweep_low=7.5,
            sl_buffer=0.0002, pip_size=0.0001,
            enabled_models=ALL_MODELS,
        )
        self.assertIsNone(rejected)

    def test_fvg_entry_uses_midpoint_of_unfilled_post_sweep_gap(self):
        base = pd.Timestamp("2026-01-01")
        df = pd.DataFrame({
            "time": [base + pd.Timedelta(minutes=15 * i) for i in range(6)],
            "open":  [9.0, 10.0, 11.0, 12.0, 12.2, 12.3],
            "high":  [10.0, 11.0, 12.0, 13.0, 13.2, 13.4],
            "low":   [8.0, 9.0, 11.0, 12.5, 12.7, 12.8],
            "close": [9.5, 10.5, 11.8, 12.8, 13.0, 13.1],
        })
        cisd = SimpleNamespace(
            is_bullish=True,
            direction=OBDirection.BULLISH,
            model="STANDARD",
            cisd_bar_index=5,
            sweep_start_index=0,
            swing_point=SimpleNamespace(pivot_index=0),
        )
        entry = find_m15_entry(
            df, cisd,
            sweep_high=13.5, sweep_low=7.0,
            sl_buffer=0.0002, pip_size=0.0001,
            entry_preference=("M15_FVG", "M15_OB"),
            enabled_models=("M15_FVG", "M15_OB"),
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry.model, "M15_FVG")
        self.assertAlmostEqual(entry.entry_price, 12.35)


if __name__ == "__main__":
    unittest.main()