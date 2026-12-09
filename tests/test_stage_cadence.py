from bot.services.cadence import (
    StageCadence, STAGE_H4, STAGE_H1, STAGE_M15,
    interval_seconds, symbol_scan_stage,
)


class FakeStore:
    def __init__(self, rows=None):
        self.rows = rows or []

    def active_setups(self, symbol, tracking_tier=None):
        return [r for r in self.rows if tracking_tier is None or r.get("tracking_tier") == tracking_tier]


def test_symbol_cadence_progresses_through_lifecycle():
    assert symbol_scan_stage(FakeStore(), "EURUSD") == STAGE_H4
    assert symbol_scan_stage(FakeStore([{
        "state": "NEW_OB", "tracking_tier": "HOT",
    }]), "EURUSD") == STAGE_H1
    assert symbol_scan_stage(FakeStore([{
        "state": "OB_MITIGATED", "tracking_tier": "HOT",
    }]), "EURUSD") == STAGE_H1
    assert symbol_scan_stage(FakeStore([{
        "state": "H1_SWEEP", "tracking_tier": "HOT",
    }]), "EURUSD") == STAGE_M15
    assert symbol_scan_stage(FakeStore([{
        "state": "ENTRY_READY", "tracking_tier": "HOT",
    }]), "EURUSD") == STAGE_M15


def test_cold_archive_does_not_accelerate_scheduler():
    store = FakeStore([{"state": "H1_SWEEP", "tracking_tier": "COLD"}])
    assert symbol_scan_stage(store, "EURUSD") == STAGE_H4


def test_stage_intervals_are_four_hours_one_hour_and_fifteen_minutes():
    assert interval_seconds(STAGE_H4) == 4 * 3600
    assert interval_seconds(STAGE_H1) == 3600
    assert interval_seconds(STAGE_M15) == 900


def test_stage_cadence_retries_failed_scans_quickly():
    cadence = StageCadence()
    cadence.mark_scanned("EURUSD", STAGE_H4, now=100.0)
    assert not cadence.is_due("EURUSD", now=1000.0)
    cadence.mark_retry("EURUSD", seconds=60, now=1000.0)
    assert not cadence.is_due("EURUSD", now=1059.0)
    assert cadence.is_due("EURUSD", now=1060.0)
