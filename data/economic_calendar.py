"""Provider-agnostic economic-calendar ingestion and signal-risk context.

The configured endpoint must return either a JSON array or {"events": [...]}.
Each event should contain an ISO-8601 datetime plus currency, impact and title.
Naive timestamps are interpreted as UTC. Missing/unconfigured feeds are reported
as UNAVAILABLE, never as proof that no relevant news exists.
"""
from __future__ import annotations

import hashlib
import logging
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

import strategy.config as cfg

logger = logging.getLogger(__name__)


def _utc(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
    else:
        raw = str(value or "").strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds")


_COUNTRY_CURRENCIES = {
    "US": "USD", "UNITED STATES": "USD", "USA": "USD",
    "EU": "EUR", "EUROZONE": "EUR", "EURO AREA": "EUR",
    "GB": "GBP", "UK": "GBP", "UNITED KINGDOM": "GBP",
    "JP": "JPY", "JAPAN": "JPY", "CH": "CHF", "SWITZERLAND": "CHF",
    "CA": "CAD", "CANADA": "CAD", "AU": "AUD", "AUSTRALIA": "AUD",
    "NZ": "NZD", "NEW ZEALAND": "NZD", "CN": "CNY", "CHINA": "CNY",
}

def _currency_code(value: Any) -> str:
    code = str(value or "").strip().upper()
    return _COUNTRY_CURRENCIES.get(code, code)


def normalize_event(raw: dict, source: str = "configured_feed") -> dict | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or raw.get("event") or raw.get("name") or "").strip()
    currency = _currency_code(raw.get("currency") or raw.get("ccy") or raw.get("country_code") or raw.get("country"))
    when = raw.get("event_time") or raw.get("datetime") or raw.get("date") or raw.get("time")
    if not title or not currency or not when:
        return None
    impact_raw = str(raw.get("impact") or raw.get("importance") or "UNKNOWN").strip().upper()
    impact_map = {"3": "HIGH", "2": "MEDIUM", "1": "LOW",
                  "HIGH": "HIGH", "MEDIUM": "MEDIUM", "MODERATE": "MEDIUM",
                  "LOW": "LOW", "HOLIDAY": "LOW"}
    impact = impact_map.get(impact_raw, "UNKNOWN")
    if impact == "UNKNOWN":
        if "HIGH" in impact_raw:
            impact = "HIGH"
        elif "MEDIUM" in impact_raw or "MODERATE" in impact_raw:
            impact = "MEDIUM"
        elif "LOW" in impact_raw or "HOLIDAY" in impact_raw:
            impact = "LOW"
    try:
        event_time = _utc(when)
    except (TypeError, ValueError, OverflowError, OSError):
        # A malformed row must not discard otherwise valid events in the feed.
        return None
    stable = str(raw.get("id") or raw.get("event_id") or
                 hashlib.sha256(f"{event_time}|{currency}|{title}".encode()).hexdigest()[:24])
    return {
        "event_id": stable, "event_time": event_time, "currency": currency,
        "impact": impact, "title": title[:200],
        "actual": None if raw.get("actual") is None else str(raw.get("actual")),
        "forecast": None if raw.get("forecast") is None else str(raw.get("forecast")),
        "previous": None if raw.get("previous") is None else str(raw.get("previous")),
        "source": source,
        "status": str(raw.get("status") or "scheduled")[:32],
        "confidence": str(raw.get("confidence") or "")[:32],
    }


def _safe_source_label(url: str) -> str:
    parts = urlsplit(str(url))
    if not parts.scheme or not parts.hostname:
        return "configured_feed"
    host = parts.hostname
    if parts.port:
        host = f"{host}:{parts.port}"
    # Do not persist endpoint paths, query strings, fragments or credentials:
    # providers sometimes put access tokens in those URL components.
    return f"{parts.scheme}://{host}"


def fetch_calendar_events() -> list[dict]:
    url = str(getattr(cfg, "ECONOMIC_CALENDAR_URL", "") or "").strip()
    if not getattr(cfg, "ECONOMIC_CALENDAR_ENABLED", False) or not url:
        raise RuntimeError("Economic calendar provider is not configured.")
    parts = urlsplit(url)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ValueError("Calendar URL must be an http(s) endpoint without embedded credentials.")
    headers = {"Accept": "application/json"}
    key = str(getattr(cfg, "ECONOMIC_CALENDAR_API_KEY", "") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        # Exception text can contain the full URL, including query-string tokens.
        raise RuntimeError(f"Calendar provider request failed ({type(exc).__name__}).") from None
    if isinstance(payload, dict):
        payload = payload.get("events", payload.get("data", []))
    if not isinstance(payload, list):
        raise ValueError("Calendar API must return an array or an events/data array.")
    source = _safe_source_label(url)
    return [event for row in payload if (event := normalize_event(row, source=source))]


def refresh_calendar(store) -> int:
    events = fetch_calendar_events()
    source = events[0]["source"] if events else _safe_source_label(cfg.ECONOMIC_CALENDAR_URL)
    replace = getattr(store, "replace_economic_events_for_source", None)
    count = replace(events, source) if callable(replace) else store.upsert_economic_events(events)
    store.set_meta("health:calendar_last_sync", datetime.now(timezone.utc).isoformat())
    store.set_meta("health:calendar_last_count", str(len(events)))
    return count


def currencies_for_symbol(symbol: str) -> list[str]:
    value = str(symbol or "").upper().replace("/", "").replace("-", "")
    if len(value) == 6 and value.isalpha():
        return [value[:3], value[3:]]
    instrument_currency = {
        "NAS100": "USD", "USTEC": "USD", "US100": "USD",
        "SP500": "USD", "US500": "USD", "US30": "USD",
        "GER40": "EUR", "GER30": "EUR", "DE40": "EUR",
        "EU50": "EUR", "FRA40": "EUR",
        "UK100": "GBP", "JP225": "JPY", "JPN225": "JPY",
        "AUS200": "AUD", "USOIL": "USD", "UKOIL": "USD",
        "NATGAS": "USD",
    }
    if value in instrument_currency:
        return [instrument_currency[value]]
    if value.endswith("USD"):
        return ["USD"]
    return []


def calendar_sync_status(store, now: datetime | None = None) -> dict:
    """Return whether stored calendar data is fresh enough to support claims."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    last_sync = store.get_meta("health:calendar_last_sync")
    if not last_sync:
        return {"available": False, "reason": "calendar_not_synced", "last_sync": None}
    try:
        synced_at = datetime.fromisoformat(str(last_sync))
        if synced_at.tzinfo is None:
            synced_at = synced_at.replace(tzinfo=timezone.utc)
        age_seconds = (now.astimezone(timezone.utc) - synced_at.astimezone(timezone.utc)).total_seconds()
        stale_hours = int(getattr(cfg, "ECONOMIC_CALENDAR_STALE_HOURS", 24))
        if age_seconds < -300:
            return {"available": False, "reason": "sync_timestamp_in_future", "last_sync": last_sync}
        if age_seconds > stale_hours * 3600:
            return {"available": False, "reason": "calendar_stale", "last_sync": last_sync}
    except (TypeError, ValueError, OverflowError):
        return {"available": False, "reason": "invalid_sync_timestamp", "last_sync": last_sync}
    return {"available": True, "reason": "synced", "last_sync": last_sync}


def signal_news_context(store, symbol: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    sync = calendar_sync_status(store, now=now)
    if not sync["available"]:
        return {"risk": "UNAVAILABLE", "events": [], "reason": sync["reason"]}
    currencies = currencies_for_symbol(symbol)
    if not currencies:
        return {"risk": "UNAVAILABLE", "events": [], "reason": "currency_mapping_unavailable"}
    before = int(getattr(cfg, "NEWS_BLOCK_BEFORE_MINUTES", 30))
    after = int(getattr(cfg, "NEWS_BLOCK_AFTER_MINUTES", 15))
    start = (now - timedelta(minutes=before)).isoformat(timespec="seconds")
    end = (now + timedelta(minutes=after)).isoformat(timespec="seconds")
    events = store.economic_events(start=start, end=end, currencies=currencies, limit=100)
    blocking_impacts = set(getattr(cfg, "NEWS_BLOCK_IMPACTS", ("HIGH",)))
    relevant = [e for e in events if str(e.get("impact", "")).upper() in blocking_impacts]
    if relevant and getattr(cfg, "NEWS_BLOCK_ENABLED", False):
        risk = "BLOCKED"
    elif relevant:
        risk = "ELEVATED"
    else:
        risk = "CLEAR"
    return {"risk": risk, "events": relevant,
            "reason": "relevant_event_window" if relevant else "no_relevant_events"}


def upcoming_high_impact(store, minutes: int | None = None) -> list[dict]:
    now = datetime.now(timezone.utc)
    horizon = max(1, int(minutes or getattr(cfg, "NEWS_ALERT_MINUTES", 60)))
    rows = store.economic_events(
        start=now.isoformat(timespec="seconds"),
        end=(now + timedelta(minutes=horizon)).isoformat(timespec="seconds"),
        limit=200,
    )
    impacts = set(getattr(cfg, "NEWS_ALERT_IMPACTS", ("HIGH",)))
    return [r for r in rows if str(r.get("impact", "")).upper() in impacts]
