"""strategy/registry.py — Plugin registry for strategy extensions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
import logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FilterSpec:
    name: str
    fn: Callable[[Any, Any], bool]  # (signal, context) -> keep?
    description: str = ""


@dataclass(frozen=True)
class ScorerSpec:
    name: str
    fn: Callable[[Any, Any], dict[str, float]]  # (signal, context) -> {component: score}
    weight: float = 1.0
    description: str = ""


@dataclass(frozen=True)
class EntryModelSpec:
    name: str
    fn: Callable[[Any, Any], Any | None]  # (trace, context) -> signal or None
    description: str = ""


class Registry:
    """Strategy extension points. Registered at import time or via admin command."""

    def __init__(self):
        self.filters: list[FilterSpec] = []
        self.scorers: list[ScorerSpec] = []
        self.entry_models: dict[str, EntryModelSpec] = {}

    # --- Filters (post-pipeline, pre-persist) ---
    def register_filter(self, name: str, fn: Callable, description: str = "") -> None:
        if any(f.name == name for f in self.filters):
            logger.warning("Filter %r already registered, replacing", name)
            self.filters = [f for f in self.filters if f.name != name]
        self.filters.append(FilterSpec(name, fn, description))
        logger.info("Registered filter: %s", name)

    def apply_filters(self, signal: Any, context: Any) -> bool:
        """Return True if signal passes ALL filters."""
        for spec in self.filters:
            try:
                if not spec.fn(signal, context):
                    logger.debug("Signal filtered by %s", spec.name)
                    return False
            except Exception:
                logger.exception("Filter %s raised; treating as pass", spec.name)
        return True

    # --- Scorers (additive components merged into quality score) ---
    def register_scorer(self, name: str, fn: Callable, weight: float = 1.0, description: str = "") -> None:
        if any(s.name == name for s in self.scorers):
            logger.warning("Scorer %r already registered, replacing", name)
            self.scorers = [s for s in self.scorers if s.name != name]
        self.scorers.append(ScorerSpec(name, fn, weight, description))
        logger.info("Registered scorer: %s (weight=%.2f)", name, weight)

    def score_signal(self, signal: Any, context: Any) -> dict[str, float]:
        """Run all scorers, return {component: weighted_score}."""
        out = {}
        for spec in self.scorers:
            try:
                component_scores = spec.fn(signal, context)
                for k, v in component_scores.items():
                    out[k] = out.get(k, 0.0) + v * spec.weight
            except Exception:
                logger.exception("Scorer %s raised", spec.name)
        return out

    # --- Entry models (alternative entry logic) ---
    def register_entry_model(self, name: str, fn: Callable, description: str = "") -> None:
        if name in self.entry_models:
            logger.warning("Entry model %r already registered, replacing", name)
        self.entry_models[name] = EntryModelSpec(name, fn, description)
        logger.info("Registered entry model: %s", name)

    def get_entry_model(self, name: str) -> EntryModelSpec | None:
        return self.entry_models.get(name)

    def list_entry_models(self) -> list[str]:
        return list(self.entry_models.keys())


# Global instance
registry = Registry()


# --- Built-in no-op defaults (overridable) ---
def _noop_filter(signal, context):
    return True


def _noop_scorer(signal, context):
    return {}


registry.register_filter("passthrough", _noop_filter, "Default pass-through")
registry.register_scorer("base", _noop_scorer, weight=0.0, description="Placeholder")