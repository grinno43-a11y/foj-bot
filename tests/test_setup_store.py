from __future__ import annotations
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pandas as pd
from strategy.order_blocks import OBDirection, OrderBlock
from strategy.setup_identity import (
    SetupState, can_transition, halfway_price, halfway_reached, is_terminal,
    make_setup_id, select_active_setup_ids,
)
from data.setup_store import SetupStore, MAX_DELIVERY_ATTEMPTS

def _ob(direction, ob_time, conf_time, high, low, inval_time=None):
    return OrderBlock(
        direction=direction, index=0, time=pd.Timestamp(ob_time),
        high=high, low=low,
        confirmation_time=pd.Timestamp(conf_time),
        invalidation_time=pd.Timestamp(inval_time) if inval_time else None,
    )

class IdentityTests(unittest.TestCase):
    def test_setup_id_stable_across_window_shift(self):
        a = make_setup_id("EURUSD", OBDirection.BULLISH,
                          "2026-10-01 08:00", "2026-10-01 16:00")
        b = make_setup_id("EURUSD", OBDirection.BULLISH,
                          pd.Timestamp("2026-10-01 08:00"),
                          pd.Timestamp("2026-10-01 16:00"))
        self.assertEqual(a, b)          # indices never enter the identity
        self.assertEqual(len(a), 16)

    def test_setup_id_differs_by_direction(self):
        a = make_setup_id("EURUSD", OBDirection.BULLISH, "2026-10-01 08:00", "2026-10-01 16:00")
        b = make_setup_id("EURUSD", OBDirection.BEARISH, "2026-10-01 08:00", "2026-10-01 16:00")
        self.assertNotEqual(a, b)

    def test_setup_id_differs_by_confirmation(self):
        a = make_setup_id("EURUSD", OBDirection.BULLISH, "2026-10-01 08:00", "2026-10-01 16:00")
        b = make_setup_id("EURUSD", OBDirection.BULLISH, "2026-10-01 08:00", "2026-10-02 00:00")
        self.assertNotEqual(a, b)

    def test_state_machine_forward_only(self):
        self.assertTrue(can_transition(SetupState.NEW_OB, SetupState.OB_MITIGATED))
        self.assertTrue(can_transition(SetupState.ENTRY_READY, SetupState.ENTRY_TRIGGERED))
        self.assertFalse(can_transition(SetupState.H1_SWEEP, SetupState.OB_MITIGATED))
        self.assertFalse(can_transition(SetupState.M15_CISD, SetupState.M15_CISD))
        self.assertTrue(can_transition(SetupState.ENTRY_TRIGGERED, SetupState.STOP_LOSS_HIT))

    def test_terminal_state_is_final(self):
        for s in (SetupState.TARGET_HIT, SetupState.STOP_LOSS_HIT,
                  SetupState.INVALIDATED):
            self.assertTrue(is_terminal(s))
            self.assertFalse(can_transition(s, SetupState.ENTRY_READY))

    def test_top_two_selection_per_symbol(self):
        obs = [
            _ob(OBDirection.BULLISH, "2026-10-01 00:00", "2026-10-01 08:00", 1.10, 1.09),
            _ob(OBDirection.BULLISH, "2026-10-05 00:00", "2026-10-05 08:00", 1.11, 1.10),
            _ob(OBDirection.BULLISH, "2026-10-09 00:00", "2026-10-09 08:00", 1.12, 1.11),
            _ob(OBDirection.BEARISH, "2026-10-02 00:00", "2026-10-02 08:00", 1.13, 1.12),
            _ob(OBDirection.BEARISH, "2026-10-06 00:00", "2026-10-06 08:00", 1.14, 1.13),
        ]
        active = select_active_setup_ids("EURUSD", obs, limit=2)
        self.assertEqual(len(active), 2)
        expected = {
            make_setup_id("EURUSD", OBDirection.BULLISH,
                          "2026-10-09 00:00", "2026-10-09 08:00"),
            make_setup_id("EURUSD", OBDirection.BEARISH,
                          "2026-10-06 00:00", "2026-10-06 08:00"),
        }
        self.assertEqual(active, expected)  # newest two overall, regardless of direction

    def test_halfway_is_price_distance_not_r_multiple(self):
        # Entry 1.10000, SL 1.09800, TP 1.10400 -> halfway 1.10200 (2R, not 1R)
        self.assertAlmostEqual(halfway_price(OBDirection.BULLISH, 1.10000, 1.10400), 1.10200)
        self.assertAlmostEqual(halfway_price(OBDirection.BEARISH, 1.10000, 1.09600), 1.09800)

        self.assertTrue(halfway_reached(OBDirection.BULLISH, 1.10000, 1.10400, 1.10250, 1.09900))
        self.assertFalse(halfway_reached(OBDirection.BULLISH, 1.10000, 1.10400, 1.10100, 1.09900))
        self.assertTrue(halfway_reached(OBDirection.BEARISH, 1.10000, 1.09600, 1.10100, 1.09750))

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SetupStore(Path(self.tmp.name) / "test.sqlite3")
        self.sid = make_setup_id("EURUSD", OBDirection.BULLISH,
                                 "2026-10-01 08:00", "2026-10-01 16:00")
        self.store.upsert_setup(self.sid, symbol="EURUSD", direction="BULLISH",
                                poi_type="OB", ob_time="2026-10-01T08:00:00")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()


    def test_replay_events_are_ordered_by_event_time_without_mutation(self):
        self.store.advance(
            self.sid,
            SetupState.OB_MITIGATED,
            event_time="2026-10-02T14:00:00",
        )

        self.store.advance(
            self.sid,
            SetupState.H1_PULLBACK,
            event_time="2026-10-02T10:00:00",
        )

        before = self.store.analytics_summary()
        events = self.store.replay_events(self.sid)
        after = self.store.analytics_summary()

        self.assertEqual(
            [event["event_time"] for event in events],
            [
                "2026-10-02T10:00:00",
                "2026-10-02T14:00:00",
            ],
        )

        self.assertEqual(before, after)
    def test_event_idempotent(self):
        first = self.store.advance(self.sid, SetupState.OB_MITIGATED,
                                   event_time="2026-10-02T10:00:00")
        self.assertTrue(first)
        # Re-observing the same stage must not create a second event.
        again = self.store.advance(self.sid, SetupState.OB_MITIGATED,
                                   event_time="2026-10-02T10:00:00")
        self.assertFalse(again)
        self.assertEqual(len(self.store.events_for(self.sid)), 1)

    def test_outbox_idempotent(self):
        self.assertTrue(self.store.enqueue(self.sid, "OB_MITIGATED",
                                           "2026-10-02T10:00:00", 123, "hello"))
        self.assertFalse(self.store.enqueue(self.sid, "OB_MITIGATED",
                                            "2026-10-02T10:00:00", 123, "hello"))
        self.assertEqual(len(self.store.pending_notifications()), 1)

    def test_advance_enqueues_once(self):
        ok = self.store.advance(self.sid, SetupState.OB_MITIGATED,
                                event_time="2026-10-02T10:00:00",
                                chat_id=123, body="mitigated")
        self.assertTrue(ok)
        self.assertEqual(len(self.store.pending_notifications()), 1)

        self.store.advance(self.sid, SetupState.H1_PULLBACK,
                           event_time="2026-10-02T14:00:00", chat_id=123, body="pullback")
        self.assertEqual(len(self.store.pending_notifications()), 2)

    def test_outbox_retry_then_dead_letter(self):
        self.store.enqueue(self.sid, "OB_MITIGATED", "2026-10-02T10:00:00", 123, "x")
        row = self.store.pending_notifications()[0]
        for _ in range(MAX_DELIVERY_ATTEMPTS):
            self.store.mark_failed(row["id"], "network")
        self.assertEqual(self.store.pending_notifications(), [])
        self.assertEqual(self.store.outbox_counts().get("failed"), 1)

    def test_mark_sent_removes_from_pending(self):
        self.store.enqueue(self.sid, "OB_MITIGATED", "2026-10-02T10:00:00", 123, "x")
        row = self.store.pending_notifications()[0]
        self.store.mark_sent(row["id"])
        self.assertEqual(self.store.pending_notifications(), [])
        self.assertEqual(self.store.outbox_counts().get("sent"), 1)

    def test_seeded_setup_suppresses_notification(self):
        sid2 = make_setup_id("GBPUSD", OBDirection.BEARISH,
                             "2026-09-01 08:00", "2026-09-01 16:00")
        self.store.upsert_setup(sid2, symbol="GBPUSD", direction="BEARISH", seeded=1)
        ok = self.store.advance(sid2, SetupState.OB_MITIGATED,
                                event_time="2026-09-02 10:00", chat_id=123, body="old")
        self.assertTrue(ok)                                   # state recorded
        self.assertEqual(self.store.pending_notifications(), [])  # but silent

    def test_terminal_transition_clears_active_flag(self):
        self.assertTrue(self.store.get(self.sid)["is_active"])
        ok = self.store.advance(self.sid, SetupState.INVALIDATED,
                                event_time="2026-10-02T10:00:00")
        self.assertTrue(ok)
        row = self.store.get(self.sid)
        self.assertEqual(row["state"], "INVALIDATED")
        self.assertEqual(row["is_active"], 0)

    def test_recent_setups_uses_ob_chronology_not_refresh_time(self):
        newer_id = make_setup_id("EURUSD", OBDirection.BEARISH,
                                 "2026-10-03 08:00", "2026-10-03 16:00")
        self.store.upsert_setup(
            newer_id, symbol="EURUSD", direction="BEARISH",
            ob_time="2026-10-03T08:00:00",
            ob_confirmation_time="2026-10-03T16:00:00",
        )
        # Refresh the older setup after the newer one was inserted.
        self.store.upsert_setup(
            self.sid, notes="refreshed later",
            ob_time="2026-10-01T08:00:00",
            ob_confirmation_time="2026-10-01T16:00:00",
        )
        rows = self.store.recent_setups("EURUSD", limit=2)
        self.assertEqual([row["setup_id"] for row in rows],
                         [newer_id, self.sid])

    def test_persistence_across_reopen(self):
        self.store.advance(self.sid, SetupState.OB_MITIGATED,
                           event_time="2026-10-02T10:00:00", chat_id=123, body="x")
        path = self.store.path
        self.store.close()
        reopened = SetupStore(path)
        try:
            self.assertEqual(reopened.get(self.sid)["state"], "OB_MITIGATED")
            self.assertEqual(len(reopened.pending_notifications()), 1)
            self.assertFalse(reopened.advance(self.sid, SetupState.OB_MITIGATED,
                                              event_time="2026-10-02T10:00:00"))
        finally:
            reopened.close()
        self.store = SetupStore(path)   # for tearDown

if __name__ == "__main__":
    unittest.main()
