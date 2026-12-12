from datetime import datetime, timezone

from utils.time import format_display_time


def test_utc_timestamp_displays_in_lagos_time():
    assert format_display_time("2026-12-09T17:00:00+00:00") == "09 Dec 2026, 18:00 WAT"


def test_naive_timestamp_is_treated_as_utc_not_local_time():
    assert format_display_time(datetime(2026, 12, 9, 17, 0)) == "09 Dec 2026, 18:00 WAT"


def test_aware_non_utc_timestamp_is_converted_once():
    value = datetime.fromisoformat("2026-12-09T12:00:00-05:00")
    assert format_display_time(value) == "09 Dec 2026, 18:00 WAT"


def test_missing_timestamp_is_clear():
    assert format_display_time(None) == "—"


def test_legacy_utc_label_is_parsed_and_converted():
    assert format_display_time("2026-12-09 17:00 UTC") == "09 Dec 2026, 18:00 WAT"
