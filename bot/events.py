"""bot/events.py — Lightweight event bus for lifecycle → handlers decoupling."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable
import asyncio
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Event:
    name: str
    payload: dict[str, Any]
    timestamp: str  # ISO8601 UTC


Handler = Callable[[Event], Any]


class EventBus:
    """In-process pub/sub. Sync handlers run inline; async handlers are scheduled."""

    def __init__(self):
        self._handlers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, event_name: str, handler: Handler) -> None:
        self._handlers[event_name].append(handler)

    def emit(self, event_name: str, payload: dict[str, Any]) -> None:
        from strategy.setup_identity import now_iso
        event = Event(name=event_name, payload=payload, timestamp=now_iso())
        for handler in self._handlers.get(event_name, []):
            try:
                result = handler(event)
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)
            except Exception:
                logger.exception("Event handler failed for %s", event_name)

    def emit_async(self, event_name: str, payload: dict[str, Any]) -> None:
        """Fire-and-forget: all handlers scheduled as tasks."""
        from strategy.setup_identity import now_iso
        event = Event(name=event_name, payload=payload, timestamp=now_iso())
        for handler in self._handlers.get(event_name, []):
            try:
                result = handler(event)
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)
                else:
                    asyncio.create_task(asyncio.sleep(0, result))
            except Exception:
                logger.exception("Async event handler failed for %s", event_name)


# Global instance — imported by lifecycle, handlers, future webhooks, etc.
bus = EventBus()


# Canonical event names (extend as needed)
class Events:
    LIFECYCLE = "lifecycle"           # setup state transition
    SIGNAL_GENERATED = "signal"       # new signal passed filters
    SCAN_COMPLETE = "scan_complete"   # autoscan/manual scan finished
    HEALTH_ALERT = "health_alert"     # watchdog/admin alerts
    ECONOMIC_EVENT = "economic_event" # high-impact calendar event