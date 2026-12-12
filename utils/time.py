"""Timezone helpers for FOJ presentation; stored timestamps remain UTC."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def format_display_time(value, zone: str = "Africa/Lagos") -> str:
    """Format a stored/MT5 timestamp for people; naive values are UTC."""
    if value in (None, ""):
        return "—"
    try:
        if isinstance(value, datetime):
            stamp = value
        else:
            raw = str(value).strip().replace("Z", "+00:00")
            if raw.endswith(" UTC"):
                raw = raw[:-4] + "+00:00"
            elif raw.endswith(" WAT"):
                raw = raw[:-4] + "+01:00"
            stamp = datetime.fromisoformat(raw)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        local = stamp.astimezone(ZoneInfo(zone))
        label = "WAT" if zone == "Africa/Lagos" else (local.tzname() or zone)
        return local.strftime("%d %b %Y, %H:%M") + f" {label}"
    except (TypeError, ValueError, OverflowError, KeyError):
        return str(value)
