from types import SimpleNamespace

import pandas as pd
import pytest

import bot.lifecycle as lifecycle


def _frame():
    return pd.DataFrame([
        {"time": pd.Timestamp("2026-12-04 08:00:00"),
         "open": 1.0, "high": 1.1, "low": .9, "close": 1.0},
        {"time": pd.Timestamp("2026-12-04 12:00:00"),
         "open": 1.0, "high": 1.1, "low": .9, "close": 1.0},
    ])


def test_lifecycle_persistence_failure_fails_scan(monkeypatch):
    frame = _frame()
    empty = pd.DataFrame(columns=["time", "open", "high", "low", "close"])
    monkeypatch.setattr(lifecycle, "_fetch", lambda symbol, stage: (frame, empty, empty, empty))
    monkeypatch.setattr(lifecycle, "_effective_pip_size", lambda symbol, ref: .0001)
    monkeypatch.setattr(lifecycle, "run_pipeline_on_data",
                        lambda *a, **k: SimpleNamespace(signals=[], traces=[], stage_counts={}))
    monkeypatch.setattr(lifecycle, "_filter_live_signals", lambda signals, *a, **k: signals)
    monkeypatch.setattr(lifecycle, "get_store", lambda: FakeStore(marker="1"))
    monkeypatch.setattr(lifecycle, "_record",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(RuntimeError, match="persistence/enqueue failed"):
        lifecycle.process_symbol("EURUSD", scan_stage="H4")


class FakeStore:
    def __init__(self, marker=None):
        self.marker = marker
        self.meta = {}
        self.calls = []

    def get_meta(self, key):
        self.calls.append(("get_meta", key))
        if key.startswith("alerts:bootstrap:"):
            return self.marker
        return self.meta.get(key)

    def set_meta(self, key, value):
        self.calls.append(("set_meta", key, value))
        if key.startswith("alerts:bootstrap:"):
            self.marker = value
        else:
            self.meta[key] = value

    def active_setups(self, symbol):
        self.calls.append(("active_setups", symbol))
        return []


def _pipeline_result():
    return SimpleNamespace(signals=[], traces=[], stage_counts={})


def test_first_symbol_scan_uses_full_history_and_suppresses_notifications(monkeypatch):
    frame = _frame()
    store = FakeStore()
    fetch_calls = []
    record_calls = []

    monkeypatch.setattr(lifecycle, "get_store", lambda: store)
    monkeypatch.setattr(lifecycle, "_fetch",
                        lambda symbol, stage: (fetch_calls.append((symbol, stage))
                                               or (frame, frame, frame, frame.iloc[0:0])))
    monkeypatch.setattr(lifecycle, "_effective_pip_size", lambda symbol, ref: .0001)
    monkeypatch.setattr(lifecycle, "run_pipeline_on_data", lambda *a, **k: _pipeline_result())
    monkeypatch.setattr(lifecycle, "_record",
                        lambda *a, **k: record_calls.append(k.get("notify")))
    monkeypatch.setattr(lifecycle, "_filter_live_signals", lambda signals, *a, **k: signals)

    lifecycle.process_symbol("EURUSD", scan_stage="H4")

    assert fetch_calls == [("EURUSD", "M15")]
    assert record_calls == [False]
    assert store.marker == "1"
    assert ("active_setups", "EURUSD") in store.calls


def test_bootstrapped_symbol_keeps_requested_adaptive_stage(monkeypatch):
    frame = _frame()
    store = FakeStore(marker="1")
    fetch_calls = []
    record_calls = []

    monkeypatch.setattr(lifecycle, "get_store", lambda: store)
    monkeypatch.setattr(lifecycle, "_fetch",
                        lambda symbol, stage: (fetch_calls.append((symbol, stage))
                                               or (frame, frame, frame, frame.iloc[0:0])))
    monkeypatch.setattr(lifecycle, "_effective_pip_size", lambda symbol, ref: .0001)
    monkeypatch.setattr(lifecycle, "run_pipeline_on_data", lambda *a, **k: _pipeline_result())
    monkeypatch.setattr(lifecycle, "_record",
                        lambda *a, **k: record_calls.append(k.get("notify")))
    monkeypatch.setattr(lifecycle, "_filter_live_signals", lambda signals, *a, **k: signals)

    lifecycle.process_symbol("EURUSD", scan_stage="H1")

    assert fetch_calls == [("EURUSD", "H1")]
    assert record_calls == [True]
    assert store.marker == "1"


def test_failed_bootstrap_does_not_write_version_marker(monkeypatch):
    frame = _frame()
    store = FakeStore()
    monkeypatch.setattr(lifecycle, "get_store", lambda: store)
    monkeypatch.setattr(lifecycle, "_fetch",
                        lambda symbol, stage: (frame, frame, frame, frame.iloc[0:0]))
    monkeypatch.setattr(lifecycle, "_effective_pip_size", lambda symbol, ref: .0001)
    monkeypatch.setattr(lifecycle, "run_pipeline_on_data", lambda *a, **k: _pipeline_result())
    monkeypatch.setattr(lifecycle, "_record",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("write failed")))
    with pytest.raises(RuntimeError, match="persistence/enqueue failed"):
        lifecycle.process_symbol("EURUSD", scan_stage="H4")
    assert store.marker is None
