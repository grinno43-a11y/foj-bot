"""tests/test_notify_render.py
Every state must render without crashing and without leaking 'None'.
A malformed alert is worse than no alert: it erodes trust in the channel.
"""
import pytest

from bot.notifier import render_notification, STATE_HEADERS
from strategy.setup_identity import SetupState

BASE = dict(setup_id="EURUSD-1-2", symbol="EURUSD", direction="BEARISH",
            poi_type="DEMAND", ob_time="2026-01-01T00:00:00", ob_high=1.10, ob_low=1.00)


@pytest.mark.parametrize("state", list(SetupState))
def test_every_state_renders(state):
    out = render_notification(dict(BASE), state.value, None)
    assert isinstance(out, str) and out.strip()
    assert "EURUSD" in out


def test_sparse_setup_no_none_leak():
    out = render_notification(dict(BASE), SetupState.NEW_OB.value, None)
    assert "None" not in out


def test_full_setup_shows_levels():
    s = dict(BASE, entry_price=1.05, sl_price=1.06, tp_price=1.00, rr=5.0)
    out = render_notification(s, SetupState.ENTRY_READY.value, None)
    assert "1.05" in out and "5.0" in out or "5" in out


def test_all_states_have_headers():
    for st in SetupState:
        assert st.value in STATE_HEADERS, f"missing header for {st.value}"



def test_notification_html_escapes_dynamic_values_and_has_stable_id():
    setup = dict(BASE, symbol="EURUSD<script>", notification_id="ABC123")
    out = render_notification(setup, SetupState.NEW_OB.value)
    assert "EURUSD&lt;script&gt;" in out
    assert "Notification ID: <code>ABC123</code>" in out


def test_invalidated_before_entry_is_not_reported_as_trade_loss():
    setup = dict(BASE, exit_reason="MISSED_TARGET")
    out = render_notification(setup, SetupState.INVALIDATED.value)
    assert "no position was opened" in out
    assert "STOP LOSS HIT" not in out
