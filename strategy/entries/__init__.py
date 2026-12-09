"""
M15 entry models.

Public surface is intentionally identical to the old flat module so every
existing `from strategy.entries import ...` keeps working:

    Entry, find_m15_entry, _find_ob_candidate

Layout:
    base.py         shared domain type + geometry guard + model names
    order_block.py  M15 OB candidate detection
    fvg.py          M15 FVG candidate detection + closest-FVG stop lookup
    inducement.py   INDUCEMENT model entry construction
    selector.py     find_m15_entry — orchestration only, no detection logic
"""

from strategy.entries.base import (
    Entry,
    valid_price_direction,
    MODEL_OB,
    MODEL_FVG,
    MODEL_INDUCEMENT,
    DEFAULT_ENTRY_PREFERENCE,
)
from strategy.entries.order_block import find_ob_candidate
from strategy.entries.fvg import find_fvg_candidate, find_closest_fvg_stop
from strategy.entries.inducement import build_inducement_entry
from strategy.entries.selector import find_m15_entry

# Backwards-compatible private aliases. tests/test_entries.py imports
# _find_ob_candidate; older callers may reference the other two.
_find_ob_candidate = find_ob_candidate
_find_fvg_candidate = find_fvg_candidate
_find_closest_fvg_stop = find_closest_fvg_stop
_valid_price_direction = valid_price_direction

__all__ = [
    "Entry",
    "find_m15_entry",
    "find_ob_candidate",
    "find_fvg_candidate",
    "find_closest_fvg_stop",
    "build_inducement_entry",
    "valid_price_direction",
    "MODEL_OB",
    "MODEL_FVG",
    "MODEL_INDUCEMENT",
    "DEFAULT_ENTRY_PREFERENCE",
    # legacy private names
    "_find_ob_candidate",
    "_find_fvg_candidate",
    "_find_closest_fvg_stop",
    "_valid_price_direction",
]