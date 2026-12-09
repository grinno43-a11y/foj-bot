from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

import pandas as pd

from strategy.config import HOT_OBS_PER_SYMBOL


def norm_time(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        ts = pd.to_datetime(value)
    except Exception:
        return None
    if pd.isna(ts):
        return None
    if getattr(ts, "tzinfo", None) is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts.strftime("%Y-%m-%dT%H:%M:%S")


def now_iso() -> str:
    return (datetime.now(timezone.utc)
            .replace(tzinfo=None, microsecond=0)
            .strftime("%Y-%m-%dT%H:%M:%S"))


def _dir_value(direction: Any) -> str:
    return str(getattr(direction, "value", direction)).upper()


def make_setup_id(symbol: str, direction: Any, ob_time: Any,
                  confirmation_time: Any = None) -> str:
    parts = [str(symbol).upper(), _dir_value(direction),
             norm_time(ob_time) or "", norm_time(confirmation_time) or ""]
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def setup_id_for_ob(symbol: str, ob: Any) -> str:
    return make_setup_id(symbol, ob.direction, ob.time,
                         getattr(ob, "confirmation_time", None))


class SetupState(str, Enum):
    NEW_OB = "NEW_OB"
    OB_MITIGATED = "OB_MITIGATED"
    H1_PULLBACK = "H1_PULLBACK"
    H1_SWEEP = "H1_SWEEP"
    M15_CISD = "M15_CISD"
    ENTRY_READY = "ENTRY_READY"
    ENTRY_TRIGGERED = "ENTRY_TRIGGERED"
    TARGET_50_PERCENT = "TARGET_50_PERCENT"
    TARGET_HIT = "TARGET_HIT"
    STOP_LOSS_HIT = "STOP_LOSS_HIT"
    INVALIDATED = "INVALIDATED"
    # EXPIRED (time) and SUPERSEDED are retired. Only H4 invalidation and
    # TP-before-fill (a miss) end a pending setup.


_STATE_RANK = {
    SetupState.NEW_OB.value: 0,
    SetupState.OB_MITIGATED.value: 1,
    SetupState.H1_PULLBACK.value: 2,
    SetupState.H1_SWEEP.value: 3,
    SetupState.M15_CISD.value: 4,
    SetupState.ENTRY_READY.value: 5,
    SetupState.ENTRY_TRIGGERED.value: 6,
    SetupState.TARGET_50_PERCENT.value: 7,
    SetupState.TARGET_HIT.value: 8,
    SetupState.STOP_LOSS_HIT.value: 8,
    SetupState.INVALIDATED.value: 8,
}

TERMINAL_STATES = frozenset({
    SetupState.TARGET_HIT.value,
    SetupState.STOP_LOSS_HIT.value,
    SetupState.INVALIDATED.value,
})


def _sv(state: Any) -> str:
    return str(getattr(state, "value", state)).upper()


def state_rank(state: Any) -> int:
    return _STATE_RANK.get(_sv(state), -1)


def is_terminal(state: Any) -> bool:
    return _sv(state) in TERMINAL_STATES


def can_transition(current: Any, new: Any) -> bool:
    if current is None:
        return True
    cur, nxt = _sv(current), _sv(new)
    if nxt not in _STATE_RANK:
        return False
    if is_terminal(cur):
        return False
    if is_terminal(nxt):
        return True
    return state_rank(nxt) > state_rank(cur)


def select_active_setup_ids(symbol: str, obs: list, *, limit: int = HOT_OBS_PER_SYMBOL) -> set[str]:
    """Select the two newest non-invalidated H4 OBs for this symbol.

    Older unmitigated zones stay persisted as COLD records and are checked
    only on the H4 discovery cadence. Any older zone that has already been
    mitigated is promoted to HOT by the pipeline so its H1/M15 lifecycle is
    completed rather than silently abandoned.
    """
    eligible = []
    for ob in obs:
        status = str(getattr(getattr(ob, "status", None), "value", getattr(ob, "status", ""))).upper()
        if status == "INVALIDATED":
            continue
        eligible.append(ob)
    eligible.sort(
        key=lambda o: pd.to_datetime(
            getattr(o, "confirmation_time", None) or o.time
        ),
        reverse=True,
    )
    return {
        setup_id_for_ob(symbol, ob)
        for ob in eligible[:max(0, int(limit))]
    }


def _item_attr(item: Any, *names: str) -> Any:
    for name in names:
        value = getattr(item, name, None)
        if value is not None:
            return value
    return None


def select_protected_setup_ids(symbol: str, items: list, *, reversal_bias: Any = "NONE",
                               limit: int = HOT_OBS_PER_SYMBOL) -> set[str]:
    """Order blocks whose alerts are never suppressed as stale.

    Normal market: the newest ``limit`` (two) non-invalidated OBs.
    Reversal (daily rejection + H4 break): the newest non-invalidated BULLISH
    OB and the newest non-invalidated BEARISH OB, one of each.

    ``items`` may be OrderBlock objects or pipeline OBStageTrace objects.
    """
    eligible = []
    for it in items:
        status = _sv(_item_attr(it, "status") or "")
        if status == "INVALIDATED":
            continue
        ob_time = _item_attr(it, "ob_time", "time")
        conf = _item_attr(it, "confirmation_time")
        if conf is None and ob_time is None:
            continue
        eligible.append((pd.to_datetime(conf if conf is not None else ob_time), it, ob_time, conf))
    eligible.sort(key=lambda e: e[0], reverse=True)

    bias = _sv(reversal_bias or "NONE")
    if bias in ("BULLISH", "BEARISH"):
        chosen, seen = [], set()
        for _, it, ob_time, conf in eligible:
            d = _dir_value(_item_attr(it, "direction"))
            if d in ("BULLISH", "BEARISH") and d not in seen:
                seen.add(d)
                chosen.append((it, ob_time, conf))
            if len(seen) == 2:
                break
    else:
        chosen = [(it, ob_time, conf) for _, it, ob_time, conf in eligible[:max(0, int(limit))]]

    return {
        make_setup_id(symbol, _item_attr(it, "direction"), ob_time, conf)
        for it, ob_time, conf in chosen
    }


def halfway_price(direction: Any, entry: float, tp: float) -> float:
    return float(entry) + 0.5 * (float(tp) - float(entry))


def halfway_reached(direction: Any, entry: float, tp: float,
                    bar_high: float, bar_low: float) -> bool:
    level = halfway_price(direction, entry, tp)
    if _dir_value(direction) == "BULLISH":
        return float(bar_high) >= level
    return float(bar_low) <= level
