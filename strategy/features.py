"""strategy/features.py — Centralized feature flags with runtime toggle."""

from __future__ import annotations

import os
import logging
from typing import Any
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Feature:
    key: str
    default: bool
    description: str
    env_var: str | None = None  # if set, reads from env on first access


class FeatureFlags:
    """
    Runtime-togglable feature flags.
    - Defaults from code (overridable by env at startup)
    - Toggles via admin command (persisted in SQLite meta)
    - No restart required for admin toggles
    """

    _DEFINITIONS: dict[str, Feature] = {
        "ml_reranker": Feature(
            key="ml_reranker",
            default=False,
            description="ML-based signal reranking (requires model artifact)",
            env_var="FOJ_ML_RERANKER",
        ),
        "auto_execute": Feature(
            key="auto_execute",
            default=False,
            description="Fully automated order placement (DANGEROUS - use semi-auto first)",
            env_var="FOJ_AUTO_EXECUTE",
        ),
        "semi_auto_execute": Feature(
            key="semi_auto_execute",
            default=False,
            description="Semi-auto: /confirm <setup_id> places pre-calculated order",
            env_var="FOJ_SEMI_AUTO_EXECUTE",
        ),
        "multi_account": Feature(
            key="multi_account",
            default=False,
            description="Master/Sub account architecture for copy trading",
            env_var="FOJ_MULTI_ACCOUNT",
        ),
        "regime_adaptive_params": Feature(
            key="regime_adaptive_params",
            default=False,
            description="Auto-tune MIN_TARGET_RR, MAX_ENTRY_DISTANCE_PIPS per regime",
            env_var="FOJ_REGIME_ADAPTIVE",
        ),
        "volume_profile_filter": Feature(
            key="volume_profile_filter",
            default=False,
            description="Delta/footprint confirmation for entries (broker-dependent)",
            env_var="FOJ_VOLUME_PROFILE",
        ),
        "intermarket_filters": Feature(
            key="intermarket_filters",
            default=False,
            description="DXY/yields/correlation veto-boost signals",
            env_var="FOJ_INTERMARKET",
        ),
        "webhook_alerts": Feature(
            key="webhook_alerts",
            default=False,
            description="POST lifecycle events to configured webhook URLs",
            env_var="FOJ_WEBHOOK_ALERTS",
        ),
        "signal_threads": Feature(
            key="signal_threads",
            default=False,
            description="Telegram forum topics: one thread per setup",
            env_var="FOJ_SIGNAL_THREADS",
        ),
        "trailing_manager": Feature(
            key="trailing_manager",
            default=False,
            description="Auto trail SL: BE -> 1R -> 2R -> ATR",
            env_var="FOJ_TRAILING_MANAGER",
        ),
        "partial_tp_engine": Feature(
            key="partial_tp_engine",
            default=False,
            description="Configurable partial TP splits (e.g., 30/30/40)",
            env_var="FOJ_PARTIAL_TP",
        ),
        "drawdown_guard": Feature(
            key="drawdown_guard",
            default=False,
            description="Pause scans/alerts on account drawdown > threshold",
            env_var="FOJ_DRAWDOWN_GUARD",
        ),
    }

    def __init__(self, store=None):
        self._store = store
        self._cache: dict[str, bool] = {}
        self._initialized = False

    def _load_from_env(self, feat: Feature) -> bool:
        if feat.env_var:
            val = os.getenv(feat.env_var, "").strip().lower()
            if val in ("1", "true", "yes", "on"):
                return True
            if val in ("0", "false", "no", "off"):
                return False
        return feat.default

    def _load_from_store(self, key: str) -> bool | None:
        if self._store is None:
            return None
        try:
            raw = self._store.get_meta(f"features:{key}")
            if raw is not None:
                return raw.strip().lower() in ("1", "true", "yes", "on")
        except Exception:
            logger.exception("Failed to load feature %s from store", key)
        return None

    def _save_to_store(self, key: str, value: bool) -> None:
        if self._store is None:
            return
        try:
            self._store.set_meta(f"features:{key}", "1" if value else "0")
        except Exception:
            logger.exception("Failed to save feature %s", key)

    def init(self, store) -> None:
        """Call once at startup with SetupStore instance."""
        self._store = store
        self._initialized = True
        self._cache.clear()

    def is_enabled(self, key: str) -> bool:
        if key not in self._DEFINITIONS:
            logger.warning("Unknown feature flag: %s", key)
            return False

        if key in self._cache:
            return self._cache[key]

        # Priority: store (admin toggle) > env > default
        feat = self._DEFINITIONS[key]
        stored = self._load_from_store(key)
        if stored is not None:
            self._cache[key] = stored
            return stored

        env_val = self._load_from_env(feat)
        self._cache[key] = env_val
        return env_val

    def set_enabled(self, key: str, enabled: bool) -> bool:
        """Admin toggle — persists to store, updates cache immediately."""
        if key not in self._DEFINITIONS:
            raise ValueError(f"Unknown feature flag: {key}")
        self._cache[key] = enabled
        self._save_to_store(key, enabled)
        logger.info("Feature %s set to %s", key, enabled)
        return True

    def get_all(self) -> dict[str, bool]:
        return {k: self.is_enabled(k) for k in self._DEFINITIONS}

    def describe(self, key: str) -> str | None:
        feat = self._DEFINITIONS.get(key)
        return feat.description if feat else None

    def list_all(self) -> list[dict[str, Any]]:
        return [
            {
                "key": f.key,
                "enabled": self.is_enabled(f.key),
                "default": f.default,
                "description": f.description,
                "env_var": f.env_var,
            }
            for f in self._DEFINITIONS.values()
        ]


# Global instance — import and call .init(store) at startup
flags = FeatureFlags()


# Convenience
def enabled(key: str) -> bool:
    return flags.is_enabled(key)