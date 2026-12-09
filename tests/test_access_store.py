from datetime import datetime, timedelta, timezone

import data.access_store as access


def _fresh_store(monkeypatch, tmp_path):
    access.close_access_store()
    monkeypatch.setattr(access, "DB_PATH", tmp_path / "access.sqlite3")


def test_grant_and_expiry_role_resolution(monkeypatch, tmp_path):
    _fresh_store(monkeypatch, tmp_path)
    access.grant_subscription(12345, days=30)
    assert access.role_for_user(12345) == "subscriber"
    assert access.role_for_user(99999) == "none"
    assert access.role_for_user(55555, {55555}) == "admin"
    access.revoke_subscription(12345)
    assert access.role_for_user(12345) == "none"
    access.close_access_store()


def test_admin_audit_recording(monkeypatch, tmp_path):
    _fresh_store(monkeypatch, tmp_path)
    access.record_admin_action(
        111, "GRANT_SUBSCRIPTION", target_user_id=222,
        details="days=30", success=True,
    )
    rows = access.recent_admin_actions(10)
    assert len(rows) == 1
    assert rows[0]["actor_user_id"] == 111
    assert rows[0]["target_user_id"] == 222
    assert rows[0]["action"] == "GRANT_SUBSCRIPTION"
    assert rows[0]["success"] == 1
    access.close_access_store()
