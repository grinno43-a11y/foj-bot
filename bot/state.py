import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# ============================================================
# GLOBAL STATE
# ============================================================
BOT_START_TIME = datetime.now(timezone.utc)
LAST_SCAN_TIME = "Never"
LAST_SCAN_SUMMARY = "No scans run yet."
ACTIVE_SIGNALS = []
ACTIVE_SIGNAL_KEYS = set()
SCAN_LOCK = asyncio.Lock()
ACTIVE_SCAN = None
WATCHLIST_FILE = Path("data/watchlist.txt")

@dataclass
class ScanState:
    scan_id: str
    scan_type: str
    symbol: str = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

@dataclass
class SelectionState:
    selection_id: str
    chat_id: int
    user_id: int
    available_pairs: tuple
    selected_pairs: set = field(default_factory=set)

PAIR_SELECTIONS = {}

# AI Short-term memory (rolling transcript per chat ID)
AI_CHAT_HISTORY: dict[int, list] = {}