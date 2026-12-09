"""
strategy/ob_factory.py
Single resolution point for the H4 order-block engine.

BoS is RETIRED (ADR-025). One engine remains: "foj" — the FOJ fractal
swing-break spotter. The former name "fractal" is kept as an ALIAS so an
old config, an old --ob-engine flag, or a stale run script still resolves
instead of crashing.

Requesting a retired engine raises with an explicit message rather than
silently falling back — a silent fallback is how the two-repo drift went
unnoticed for a full cycle.

IMPORTANT (Windows / multiprocessing):
Spawned workers re-import strategy.config from disk. Mutating
cfg.H4_OB_ENGINE at runtime in a parent process does NOT reach them.
Always pass the resolved engine name through the worker payload.
"""
from __future__ import annotations

from typing import Optional

import strategy.config as cfg
from strategy.order_blocks import H4POIScanner

OB_ENGINES: tuple[str, ...] = ("foj",)

# Legacy spellings that still resolve to the one live engine.
_ALIASES = {
    "foj": "foj",
    "fractal": "foj",
    "a": "foj",
    "legacy": "foj",
    "original": "foj",
    "h4poiscanner": "foj",
}

# Removed engines. Named explicitly so the error is instructive.
_RETIRED = {
    "bos",
    "b",
    "pine",
    "tradingfinder",
    "bosorderblockscanner",
}


def resolve_engine_name(name: Optional[str] = None) -> str:
    """Normalise an engine name (or the config default) to a canonical key."""
    raw = name if name is not None else getattr(cfg, "H4_OB_ENGINE", "foj")
    key = str(raw or "foj").strip().lower()

    if key in _RETIRED:
        raise ValueError(
            f"H4 OB engine {raw!r} was retired (ADR-025). "
            f"The only engine is 'foj'. Valid: {list(OB_ENGINES)}"
        )

    key = _ALIASES.get(key, key)
    if key not in OB_ENGINES:
        raise ValueError(
            f"Unknown H4 OB engine {raw!r}. Valid: {list(OB_ENGINES)}"
        )
    return key


def get_ob_scanner(name: Optional[str] = None):
    """Instantiate the selected engine."""
    resolve_engine_name(name)
    return H4POIScanner()