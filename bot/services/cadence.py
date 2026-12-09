"""Per-symbol adaptive scan cadence.

Discovery (no hot OB): every 4h.
Active OB awaiting mitigation/sweep: every 1h.
Sweep confirmed, awaiting/monitoring CISD and entry lifecycle: every 15m.

The scheduler is deliberately independent of Telegram handlers and market
logic. It asks the persistent setup repository for the current lifecycle tier.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

import strategy.config as cfg
from strategy.setup_identity import SetupState, state_rank


STAGE_H4 = "H4"
STAGE_H1 = "H1"
STAGE_M15 = "M15"


def symbol_scan_stage(store, symbol: str) -> str:
    """Derive the next scan stage from non-terminal HOT setups."""
    hot = store.active_setups(symbol, tracking_tier="HOT")
    if not hot:
        return STAGE_H4

    sweep_rank = state_rank(SetupState.H1_SWEEP)
    if any(state_rank(row.get("state")) >= sweep_rank for row in hot):
        return STAGE_M15
    return STAGE_H1


def interval_seconds(stage: str) -> int:
    stage = str(stage).upper()
    if stage == STAGE_M15:
        return int(cfg.SCAN_M15_INTERVAL_SECONDS)
    if stage == STAGE_H1:
        return int(cfg.SCAN_H1_INTERVAL_SECONDS)
    return int(cfg.SCAN_H4_INTERVAL_SECONDS)


@dataclass
class StageCadence:
    """In-memory due-time index; persistent lifecycle remains in SQLite.

    An unseen symbol is due immediately. On restart, all watchlist symbols
    therefore receive a fresh stage-appropriate scan without losing setup
    state. A removed symbol is dropped from the due-time map.
    """
    due_at: dict[str, float] = field(default_factory=dict)

    def reconcile(self, symbols) -> None:
        wanted = {str(s).upper() for s in symbols}
        for key in list(self.due_at):
            if key not in wanted:
                self.due_at.pop(key, None)

    def is_due(self, symbol: str, now: Optional[float] = None) -> bool:
        key = str(symbol).upper()
        current = time.monotonic() if now is None else float(now)
        return current >= self.due_at.get(key, 0.0)

    def mark_scanned(self, symbol: str, next_stage: str,
                     now: Optional[float] = None) -> None:
        current = time.monotonic() if now is None else float(now)
        key = str(symbol).upper()
        self.due_at[key] = current + interval_seconds(next_stage)

    def mark_retry(self, symbol: str, *, seconds: int = 60, now: Optional[float] = None) -> None:
        """Retry a failed data scan without waiting for the normal stage interval."""
        current = time.monotonic() if now is None else float(now)
        self.due_at[str(symbol).upper()] = current + max(15, int(seconds))
