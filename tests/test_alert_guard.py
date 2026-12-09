"""Stale-alert guard, protected order blocks, candle timestamps, fast monitor."""
from types import SimpleNamespace as NS

import pandas as pd
import pytest

import bot.fast_monitor as fm
import bot.lifecycle as lc
import strategy.config as cfg
from bot.notifier import render_notification
from data.setup_store import SetupStore
from strategy.setup_identity import SetupState, make_setup_id, select_protected_setup_ids

NOW = pd.Timestamp("2026-12-05T18:00:00")


@pytest.fixture
def store(tmp_path):
    s = SetupStore(str(tmp_path / "t.sqlite3"))
    yield s
    s.close()


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setattr(lc, "_utc_now", lambda: NOW)
    monkeypatch.setattr(fm, "_utc_now", lambda: NOW)
    monkeypatch.setattr(lc, "alert_chat_ids", lambda store: [111])
    monkeypatch.setattr(fm, "alert_chat_ids", lambda store: [111])
    monkeypatch.setattr(cfg, "ALERT_MAX_EVENT_AGE_MINUTES", 360)
    monkeypatch.setattr(cfg, "ALERT_PROTECTED_MAX_AGE_MINUTES", 0)
    monkeypatch.setattr(cfg, "ALERT_DISPLAY_TZ", "UTC")


def _outbox(store, sid=None):
    rows = store._conn.execute(
        "SELECT setup_id, event_type, event_time, body, status FROM outbox ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows if sid is None or r["setup_id"] == sid]


def _setup(store, sid="s1", **kw):
    base = dict(symbol="EURUSD", direction="BEARISH", ob_high=1.1050, ob_low=1.0990,
                ob_time="2026-12-01T00:00:00")
    base.update(kw)
    store.upsert_setup(sid, **base)
    return sid


# ---------------------------------------------------------------- gate ----
def test_stale_event_is_recorded_but_not_alerted(store):
    sid = _setup(store)
    sent, dropped = lc._emit(store, sid, SetupState.OB_MITIGATED, pd.Timestamp("2026-11-05T04:00:00"),
                             {}, None, [111], protected=False)
    assert (sent, dropped) == (0, True)
    assert store.get(sid)["state"] == "OB_MITIGATED"       # state still advanced
    assert _outbox(store) == []


def test_fresh_event_is_alerted_with_candle_timestamp(store):
    sid = _setup(store)
    sent, dropped = lc._emit(store, sid, SetupState.H1_SWEEP, pd.Timestamp("2026-12-05T16:00:00"),
                             {"sweep_level": 1.1}, None, [111])
    assert (sent, dropped) == (1, False)
    body = _outbox(store)[0]["body"]
    assert "Sweep candle: <code>2026-12-05 16:00 UTC</code> (H1)" in body
    assert "Catch-up" not in body


def test_protected_stale_event_still_alerts_and_is_marked_catch_up(store):
    sid = _setup(store)
    sent, _ = lc._emit(store, sid, SetupState.OB_MITIGATED, pd.Timestamp("2026-12-03T08:00:00"),
                       {}, None, [111], protected=True)
    assert sent == 1
    body = _outbox(store)[0]["body"]
    assert "Mitigation candle: <code>2026-12-03 08:00 UTC</code>" in body
    assert "Catch-up alert" in body and "2d" in body


def test_protected_cap_can_be_enabled(store, monkeypatch):
    monkeypatch.setattr(cfg, "ALERT_PROTECTED_MAX_AGE_MINUTES", 60)
    sid = _setup(store)
    sent, dropped = lc._emit(store, sid, SetupState.OB_MITIGATED, pd.Timestamp("2026-12-03T08:00:00"),
                             {}, None, [111], protected=True)
    assert (sent, dropped) == (0, True)


@pytest.mark.parametrize("state,t,label,tf", [
    (SetupState.M15_CISD, "2026-12-05T17:15:00", "CISD candle: <code>2026-12-05 17:00 UTC</code>", "M15"),
    (SetupState.ENTRY_READY, "2026-12-05T17:15:00", "Entry candle: <code>2026-12-05 17:00 UTC</code>", "M15"),
    (SetupState.ENTRY_TRIGGERED, "2026-12-05T17:30:00", "Trigger candle: <code>2026-12-05 17:30 UTC</code>", "M15"),
])
def test_every_stage_carries_its_own_candle_time(store, state, t, label, tf):
    sid = _setup(store)
    lc._emit(store, sid, state, pd.Timestamp(t), {}, None, [111])
    body = _outbox(store)[0]["body"]
    assert label in body and f"({tf})" in body


def test_timestamp_uses_configured_time_zone(store, monkeypatch):
    monkeypatch.setattr(cfg, "ALERT_DISPLAY_TZ", "Africa/Lagos")
    sid = _setup(store)
    lc._emit(store, sid, SetupState.H1_SWEEP, pd.Timestamp("2026-12-05T16:00:00"), {}, None, [111])
    assert "2026-12-05 17:00 WAT" in _outbox(store)[0]["body"]


def test_alerted_entry_makes_followups_exempt_but_cancelled_does_not(store):
    sid = _setup(store)
    assert store.has_alert(sid, "ENTRY_READY") is False
    store.enqueue(sid, "ENTRY_READY", "2026-12-01T10:15:00", 111, "x")
    assert store.has_alert(sid, "ENTRY_READY") is True
    store._conn.execute("UPDATE outbox SET status='cancelled'")
    store._conn.commit()
    assert store.has_alert(sid, "ENTRY_READY") is False


# ------------------------------------------------------ protected set ----
def _tr(d, t, status="ACTIVE"):
    return NS(direction=d, ob_time=t, confirmation_time=t, status=status)


def test_protected_normal_is_newest_two_non_invalidated():
    obs = [_tr("BEARISH", "2026-11-01T00:00:00"), _tr("BULLISH", "2026-11-05T00:00:00"),
           _tr("BEARISH", "2026-11-10T00:00:00"), _tr("BEARISH", "2026-11-20T00:00:00", "INVALIDATED")]
    got = select_protected_setup_ids("EURUSD", obs)
    assert got == {make_setup_id("EURUSD", "BEARISH", "2026-11-10T00:00:00", "2026-11-10T00:00:00"),
                   make_setup_id("EURUSD", "BULLISH", "2026-11-05T00:00:00", "2026-11-05T00:00:00")}


def test_protected_at_reversal_is_last_bullish_and_last_bearish():
    obs = [_tr("BEARISH", "2026-11-01T00:00:00"), _tr("BULLISH", "2026-11-05T00:00:00"),
           _tr("BEARISH", "2026-11-10T00:00:00"), _tr("BEARISH", "2026-11-12T00:00:00")]
    got = select_protected_setup_ids("EURUSD", obs, reversal_bias="BULLISH")
    assert got == {make_setup_id("EURUSD", "BEARISH", "2026-11-12T00:00:00", "2026-11-12T00:00:00"),
                   make_setup_id("EURUSD", "BULLISH", "2026-11-05T00:00:00", "2026-11-05T00:00:00")}


# ------------------------------------------- replay of today's incident ----
def _record_fixture(monkeypatch, *, bias="NONE"):
    times = pd.date_range("2026-09-01", periods=600, freq="4h")
    h4 = pd.DataFrame({"time": times, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0})
    monkeypatch.setattr(lc, "get_candles", lambda *a, **k: pd.DataFrame(
        {"time": pd.date_range("2026-08-01", periods=10, freq="D"),
         "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0}))
    monkeypatch.setattr(lc, "detect_reversal_bias", lambda *a, **k: NS(bias=bias))

    def trace(d, conf, mit):
        return NS(direction=d, ob_time=conf, confirmation_time=pd.Timestamp(conf),
                  ob_high=1.1, ob_low=1.0, poi_type="OB", tracking_tier="HOT",
                  mitigation_index=mit, invalidation_index=None, h1_sweep=None,
                  m15_cisd=None, signal=None, status="MITIGATED")
    traces = [
        trace("BEARISH", "2026-09-11T16:00:00", 30),   # old
        trace("BEARISH", "2026-10-22T00:00:00", 200),  # old
        trace("BULLISH", "2026-11-20T08:00:00", 420),  # one of newest two
        trace("BEARISH", "2026-12-01T12:00:00", 440),  # one of newest two
    ]
    return h4, NS(traces=traces)


def test_replayed_history_is_silent_except_for_the_last_two_obs(store, monkeypatch):
    h4, result = _record_fixture(monkeypatch)
    n = lc._record("EURUSD", result, h4, pd.DataFrame(), store)
    sent = _outbox(store)
    sids = {r["setup_id"] for r in sent}
    newest_two = {make_setup_id("EURUSD", t.direction, t.ob_time, t.confirmation_time)
                  for t in result.traces[2:]}
    assert sids == newest_two and n == len(sent) > 0
    # the two old OBs were still recorded, so they will never replay later
    for t in result.traces[:2]:
        sid = make_setup_id("EURUSD", t.direction, t.ob_time, t.confirmation_time)
        assert store.get(sid)["state"] == "OB_MITIGATED"
    before = len(sent)
    assert lc._record("EURUSD", result, h4, pd.DataFrame(), store) == 0
    assert len(_outbox(store)) == before


def test_reversal_protects_last_bullish_and_last_bearish(store, monkeypatch):
    h4, result = _record_fixture(monkeypatch, bias="BULLISH")
    # make the newest two OBs both bearish; the older bullish must then be protected too
    result.traces[2].direction = "BEARISH"
    result.traces[0].direction = "BULLISH"           # oldest becomes the last bullish
    lc._record("EURUSD", result, h4, pd.DataFrame(), store)
    sids = {r["setup_id"] for r in _outbox(store)}
    expect = {make_setup_id("EURUSD", t.direction, t.ob_time, t.confirmation_time)
              for t in (result.traces[0], result.traces[3])}
    assert sids == expect


def test_bootstrap_stays_silent(store, monkeypatch):
    h4, result = _record_fixture(monkeypatch)
    assert lc._record("EURUSD", result, h4, pd.DataFrame(), store, notify=False) == 0
    assert _outbox(store) == []


# --------------------------------------------------------- fast monitor ----
def _bars(rows):
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close"]).assign(
        time=lambda d: pd.to_datetime(d["time"]))


def _arm(store, sid="s1", alerted=True, state="ENTRY_READY", **kw):
    _setup(store, sid, **kw)
    store.upsert_setup(sid, cisd_time="2026-12-05T17:00:00", entry_price=1.1000,
                       sl_price=1.1010, tp_price=1.0900, rr=10.0)
    store.advance(sid, SetupState.ENTRY_READY, event_time="2026-12-05T17:15:00")
    if alerted:
        store.enqueue(sid, "ENTRY_READY", "2026-12-05T17:15:00", 111, "entry")
        store._conn.execute("UPDATE outbox SET status='sent'")
        store._conn.commit()
    return sid


def _feed(monkeypatch, m1_rows, h4_rows=None):
    def fake(sym, tf, n):
        if tf == "M1":
            return _bars(m1_rows)
        return _bars(h4_rows or [("2026-12-05T08:00:00", 1.1, 1.1, 1.1, 1.1),
                                 ("2026-12-05T12:00:00", 1.1, 1.1, 1.1, 1.1),
                                 ("2026-12-05T16:00:00", 1.1, 1.1, 1.1, 1.1)])
    monkeypatch.setattr(fm, "get_candles", fake)


M1_FULL = [  # 17:15 quiet | 17:16 fills | 17:17 halfway | 17:18 TP | 17:19 forming (dropped)
    ("2026-12-05T17:15:00", 1.0990, 1.0995, 1.0988, 1.0992),
    ("2026-12-05T17:16:00", 1.0992, 1.1001, 1.0990, 1.0998),
    ("2026-12-05T17:17:00", 1.0998, 1.0999, 1.0949, 1.0955),
    ("2026-12-05T17:18:00", 1.0955, 1.0956, 1.0899, 1.0905),
    ("2026-12-05T17:19:00", 1.0905, 1.0906, 1.0904, 1.0905),
]
NOW_FAST = pd.Timestamp("2026-12-05T17:19:30")


def test_fast_monitor_reports_each_stage_with_its_m1_candle(store, monkeypatch):
    sid = _arm(store)
    _feed(monkeypatch, M1_FULL)
    assert fm.check_symbol("EURUSD", store, now=NOW_FAST) == 3
    got = [(r["event_type"], r["event_time"]) for r in _outbox(store, sid)[1:]]
    assert got == [("ENTRY_TRIGGERED", "2026-12-05T17:16:00"),
                   ("TARGET_50_PERCENT", "2026-12-05T17:17:00"),
                   ("TARGET_HIT", "2026-12-05T17:18:00")]
    bodies = [r["body"] for r in _outbox(store, sid)[1:]]
    assert "Trigger candle: <code>2026-12-05 17:16 UTC</code> (M1)" in bodies[0]
    assert "TP candle: <code>2026-12-05 17:18 UTC</code> (M1)" in bodies[2]
    assert store.get(sid)["state"] == "TARGET_HIT"
    assert fm.check_symbol("EURUSD", store, now=NOW_FAST) == 0        # nothing left, no duplicates


def test_fast_monitor_resumes_incrementally_from_its_cursor(store, monkeypatch):
    sid = _arm(store)
    _feed(monkeypatch, M1_FULL[:3] + [("2026-12-05T17:17:30", 1, 1, 1, 1)][:0])  # up to 17:17 forming
    assert fm.check_symbol("EURUSD", store, now=pd.Timestamp("2026-12-05T17:17:30")) == 1
    assert store.get(sid)["state"] == "ENTRY_TRIGGERED"
    assert store.get_meta("fast:cursor:s1") == "2026-12-05T17:16:00"
    _feed(monkeypatch, M1_FULL)
    assert fm.check_symbol("EURUSD", store, now=NOW_FAST) == 2
    assert store.get(sid)["state"] == "TARGET_HIT"


def test_regular_scan_cannot_duplicate_what_fast_monitor_reported(store, monkeypatch):
    sid = _arm(store)
    _feed(monkeypatch, M1_FULL)
    fm.check_symbol("EURUSD", store, now=NOW_FAST)
    n = len(_outbox(store))
    for state, t, f in [(SetupState.ENTRY_TRIGGERED, "2026-12-05T17:15:00", {}),
                        (SetupState.TARGET_HIT, "2026-12-05T17:15:00", {})]:
        assert lc._emit(store, sid, state, pd.Timestamp(t), f, None, [111], protected=True)[0] == 0
    assert len(_outbox(store)) == n


def test_fast_monitor_after_m15_scan_already_filled(store, monkeypatch):
    sid = _arm(store)
    store.advance(sid, SetupState.ENTRY_TRIGGERED, event_time="2026-12-05T17:15:00",
                  entry_time="2026-12-05T17:15:00")
    _feed(monkeypatch, M1_FULL)
    assert fm.check_symbol("EURUSD", store, now=NOW_FAST) == 2       # 50% and TP only
    assert store.get(sid)["state"] == "TARGET_HIT"


def test_target_before_fill_is_a_missed_trade(store, monkeypatch):
    sid = _arm(store)
    _feed(monkeypatch, [("2026-12-05T17:15:00", 1.0990, 1.0992, 1.0899, 1.0905),
                        ("2026-12-05T17:16:00", 1.0905, 1.0906, 1.0904, 1.0905)])
    fm.check_symbol("EURUSD", store, now=pd.Timestamp("2026-12-05T17:16:30"))
    s = store.get(sid)
    assert s["state"] == "INVALIDATED" and s["exit_reason"] == "MISSED_TARGET"


def test_h4_close_beyond_zone_before_fill_blocks_the_trigger(store, monkeypatch):
    sid = _arm(store)
    store.upsert_setup(sid, cisd_time="2026-12-05T19:00:00")          # eligible from 19:15
    quiet = [(t.isoformat(), 1.0990, 1.0995, 1.0988, 1.0992)
             for t in pd.date_range("2026-12-05T19:15:00", "2026-12-05T20:04:00", freq="min")]
    touch = [("2026-12-05T20:05:00", 1.0992, 1.1001, 1.0990, 1.0998),
             ("2026-12-05T20:06:00", 1.0998, 1.0999, 1.0997, 1.0998)]   # last row = forming
    _feed(monkeypatch, quiet + touch,
          h4_rows=[("2026-12-05T16:00:00", 1.1, 1.1, 1.1, 1.1060),      # closes 20:00 above OB high 1.1050
                   ("2026-12-05T20:00:00", 1.1, 1.1, 1.1, 1.1)])        # forming, dropped
    fm.check_symbol("EURUSD", store, now=pd.Timestamp("2026-12-05T20:06:30"))
    s = store.get(sid)
    assert s["state"] == "INVALIDATED" and s["exit_reason"] == "INVALIDATED_BEFORE_FILL"


def test_h4_close_beyond_zone_after_fill_does_not_cancel_a_live_trade(store, monkeypatch):
    sid = _arm(store)
    _feed(monkeypatch, M1_FULL[:3],
          h4_rows=[("2026-12-05T12:00:00", 1.1, 1.1, 1.1, 1.1060),      # closes 16:00, before the CISD
                   ("2026-12-05T16:00:00", 1.1, 1.1, 1.1, 1.1)])
    fm.check_symbol("EURUSD", store, now=pd.Timestamp("2026-12-05T17:17:30"))
    assert store.get(sid)["state"] == "ENTRY_TRIGGERED"


def test_unalerted_stale_setup_does_not_flood(store, monkeypatch):
    sid = _arm(store, alerted=False)
    store.upsert_setup(sid, cisd_time="2026-12-02T17:00:00")
    _feed(monkeypatch, [("2026-12-02T17:15:00", 1.0990, 1.0995, 1.0988, 1.0992),
                        ("2026-12-02T17:16:00", 1.0992, 1.1001, 1.0990, 1.0998),
                        ("2026-12-02T17:17:00", 1.0998, 1.0999, 1.0899, 1.0900),
                        ("2026-12-02T17:18:00", 1, 1, 1, 1)])
    before = len(_outbox(store))
    assert fm.check_symbol("EURUSD", store, now=pd.Timestamp("2026-12-05T17:19:30")) == 0
    assert len(_outbox(store)) == before
    assert store.get(sid)["state"] == "TARGET_HIT"


def test_huge_gap_is_left_to_the_m15_scan(store, monkeypatch):
    _arm(store)
    called = []
    monkeypatch.setattr(fm, "get_candles", lambda *a, **k: called.append(a) or _bars([]))
    assert fm.check_symbol("EURUSD", store, now=pd.Timestamp("2027-01-30T00:00:00")) == 0
    assert called == []


def test_fast_symbols_lists_only_entry_stage_setups(store):
    _arm(store, "a")
    _setup(store, "b", symbol="GBPUSD")
    assert fm.fast_symbols(store) == ["EURUSD"]
