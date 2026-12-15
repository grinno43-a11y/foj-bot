# strategy/config.py
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# --- Swing / Structure Lookbacks ---
# H4_SWING_LOOKBACK drives the fractal structure engine ONLY (regime, H4
# range, equilibrium, target bounds). OB spotting is decoupled (ADR-026).
H4_SWING_LOOKBACK = 8
H1_PIVOT_LOOKBACK = 2
ZIGZAG_LOOKBACK = 3
H4_OB_LOOKBACKS = (3, 4)
H1_RANGE_QUALIFY_BARS = 5
EXTERNAL_SWING_LOOKBACK = 6
DAILY_REVERSAL_EXPIRY_DAYS = 5
REVERSAL_ALLOWED = True

# --- Timeframe / lifecycle constants (minutes) ---
# Keep these aligned with the candle durations used by the strategy.
H4_BAR_MINUTES = 240
H1_BAR_MINUTES = 60
M15_BAR_MINUTES = 15
H1_MITIGATION_BAR_MINUTES = H4_BAR_MINUTES
H1_SWEEP_BAR_MINUTES = H1_BAR_MINUTES
M15_CISD_SWEEP_DELAY_MINUTES = H1_BAR_MINUTES

# --- Structural qualification rules ---
EXTERNAL_STRUCTURE_MIN_LOOKBACK = 3
REVERSAL_MIN_DAILY_BARS = 5
CISD_STANDARD_MAX_PIVOTS = 2

# Retained for the legacy FVG-stop helper; the active IDM stop no longer uses it.
LEGACY_FVG_STOP_LOOKBACK_BARS = 30

# --- Execution ---
SL_BUFFER_PIPS = 1.0
MIN_OB_PIPS = 0.0

# --- Enabled M15 entry models (live AND backtest) ---
ENABLED_ENTRY_MODELS = ("M15_OB",)

# --- Target Logic ---
MIN_TARGET_RR = 3.0
MAX_TARGET_RR = 0.0          # 0 = unbounded

# ============================================================
# STRATEGY SWITCHES
# ============================================================
FILTER_BAD_ARRAYS = False  # user decision: do not filter order blocks by premium/discount arrays
HOT_OBS_PER_SYMBOL = 2  # newest two non-invalidated H4 OBs; mitigated pending OBs are also HOT
REGIME_MODE = "direction_match"                 # none | no_ranging | direction_match
REGIME_AT = "mitigation"
ALLOW_REVERSAL_OVERRIDE = REVERSAL_ALLOWED
if REGIME_MODE not in {"none", "no_ranging", "direction_match"}:
    raise ValueError(f"Invalid REGIME_MODE: {REGIME_MODE!r}")
if REGIME_AT not in {"departure", "mitigation", "both"}:
    raise ValueError(f"Invalid REGIME_AT: {REGIME_AT!r}")

LIVE_ONLY = True
MAX_SETUP_AGE_HOURS = 48.0
MAX_ENTRY_DISTANCE_PIPS = 20.0

STARTING_BALANCE = 10000.0
RISK_MODE = "FIXED"
FIXED_RISK_AMOUNT = 250.0
RISK_PERCENT = 0.01

# --- Portfolio constraints (simulation ONLY; live bot never enforces) ---
# Max simultaneously open positions in the portfolio simulation.
MAX_CONCURRENT_TRADES = 3
# Shared-currency block: refuse a new trade whose base or quote is
# already exposed in an open position. OFF by user decision 2026-12-03.
CORRELATION_FILTER = False

# ============================================================
# H4 ORDER BLOCK ENGINE — one engine: "foj"
# ============================================================
H4_OB_ENGINE = "foj"

# ============================================================
# DATA PROVIDER — MT5 ONLY.
# ============================================================
DATA_PROVIDER = os.getenv("FOJ_DATA_PROVIDER", "mt5").strip().lower()
MT5_SUFFIX = os.getenv("FOJ_MT5_SUFFIX", "m").strip()

# ============================================================
# AI ASSISTANT
# ============================================================
AI_ENABLED = os.getenv("AI_ENABLED", "true").strip().lower() == "true"
AI_API_KEY = (
    os.getenv("AI_API_KEY", "").strip()
    or os.getenv("DASHSCOPE_API_KEY", "").strip()
)
AI_BASE_URL = (
    os.getenv("AI_BASE_URL", "").strip()
    or "https://generativelanguage.googleapis.com/v1beta/openai/"
)
AI_MODEL = os.getenv("AI_MODEL", "").strip() or "gemini-3.8-flash"
AI_FALLBACK_API_KEY = os.getenv("AI_FALLBACK_API_KEY", "").strip()
AI_FALLBACK_BASE_URL = (
    os.getenv("AI_FALLBACK_BASE_URL", "").strip()
    or "https://api.groq.com/openai/v1"
)
AI_FALLBACK_MODEL = (
    os.getenv("AI_FALLBACK_MODEL", "").strip()
    or "openai/gpt-oss-120b"
)
BOT_LABEL = os.getenv("FOJ_BOT_LABEL", "").strip() or "FOJBot"

# ============================================================
# FOJ'S FORGE — WEB DASHBOARD
# ============================================================
# Public base URL of the website, shown in the /login instructions so users
# know where to paste their one-time code. Empty means the bot says "the
# FOJ's Forge website" instead of a concrete host.
WEB_PUBLIC_URL = os.getenv("FOJ_WEB_PUBLIC_URL", "").strip()
# The web server binds on these, embedded in the bot process.
WEB_HOST = os.getenv("FOJ_WEB_HOST", "127.0.0.1").strip()
WEB_PORT = int(os.getenv("FOJ_WEB_PORT", "30821").strip() or "30821")
# Secret for signing web session cookies. Generated per-boot if unset, but a
# stable value is strongly recommended so restarts do not sign everyone out.
WEB_SESSION_SECRET = os.getenv("FOJ_WEB_SESSION_SECRET", "").strip()

# ============================================================
# AUTONOMY
# ============================================================
AUTO_SCAN_ENABLED = os.getenv("FOJ_AUTO_SCAN", "false").strip().lower() == "true"
# Stage-based scanner cadence. These are strategy lifecycle intervals, not a
# generic global scan interval that admins should tune independently.
SCAN_H4_INTERVAL_SECONDS = 4 * 60 * 60
SCAN_H1_INTERVAL_SECONDS = 60 * 60
SCAN_M15_INTERVAL_SECONDS = 15 * 60
SCHEDULER_POLL_SECONDS = 15
ALERT_CHAT_ID = os.getenv("FOJ_ALERT_CHAT_ID", "").strip()

# ============================================================
# ALERT FRESHNESS, TIMESTAMPS AND FAST ENTRY MONITORING
# ============================================================
def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        return int(default)

# An event older than this (measured from the moment its candle CLOSED) is
# recorded silently instead of alerted, unless its order block is protected
# (the newest two OBs, or the newest bullish + bearish OB at a reversal).
# Must stay above the slowest discovery cadence (H4 = 240 min) plus slack.
ALERT_MAX_EVENT_AGE_MINUTES = _env_int("FOJ_ALERT_MAX_AGE_MIN", 360)
# Protected OBs are never stale (0). Set a number of minutes to cap catch-up.
ALERT_PROTECTED_MAX_AGE_MINUTES = _env_int("FOJ_ALERT_PROTECTED_MAX_AGE_MIN", 0)
# SERVER DEFAULT display zone (VPS behaviour preserved). A per-chat /timezone
# preference (ADR-046) overrides this at render time; storage stays UTC.
ALERT_DISPLAY_TZ = os.getenv("FOJ_ALERT_TZ", "Africa/Lagos").strip() or "Africa/Lagos"

# After ENTRY_READY the bot watches closed M1 candles until the trade ends.
FAST_MONITOR_ENABLED = os.getenv("FOJ_FAST_MONITOR", "true").strip().lower() == "true"
FAST_MONITOR_POLL_SECONDS = max(5, _env_int("FOJ_FAST_POLL_SECONDS", 20))
FAST_MONITOR_MAX_M1_BARS = 7200   # ~5 days; older gaps are left to the M15 scan

# Fundamentals / economic calendar. A missing provider URL means the calendar
# is unavailable; it must never be interpreted as "no upcoming news".
ECONOMIC_CALENDAR_ENABLED = os.getenv("FOJ_ECONOMIC_CALENDAR_ENABLED", "false").strip().lower() == "true"
ECONOMIC_CALENDAR_PROVIDER = os.getenv("FOJ_ECONOMIC_CALENDAR_PROVIDER", "showmytrades").strip().lower()
ECONOMIC_CALENDAR_URL = (
    os.getenv("FOJ_ECONOMIC_CALENDAR_URL", "").strip()
    or ("https://showmytrades.com/api/public/calendar/v1?impact=all&days=7"
        if ECONOMIC_CALENDAR_PROVIDER == "showmytrades" else "")
)
ECONOMIC_CALENDAR_API_KEY = os.getenv("FOJ_ECONOMIC_CALENDAR_API_KEY", "").strip()
ECONOMIC_CALENDAR_POLL_SECONDS = max(60, _env_int("FOJ_ECONOMIC_CALENDAR_POLL_SECONDS", 900))
ECONOMIC_CALENDAR_STALE_HOURS = max(1, _env_int("FOJ_ECONOMIC_CALENDAR_STALE_HOURS", 24))

NEWS_POLICY = os.getenv("FOJ_NEWS_POLICY", "alert_only").strip().lower()
if NEWS_POLICY not in {"alert_only", "hold"}:
    raise ValueError("FOJ_NEWS_POLICY must be alert_only or hold")
NEWS_BLOCK_ENABLED = NEWS_POLICY == "hold" and os.getenv("FOJ_NEWS_BLOCK_ENABLED", "true").strip().lower() == "true"
NEWS_WARN_EXISTING = os.getenv("FOJ_NEWS_WARN_EXISTING", "true").strip().lower() == "true"
NEWS_ALERT_MINUTES = max(1, _env_int("FOJ_NEWS_ALERT_MINUTES", 60))
NEWS_ALERT_IMPACTS = tuple(
    x.strip().upper() for x in os.getenv("FOJ_NEWS_ALERT_IMPACTS", "HIGH").split(",") if x.strip()
)
NEWS_SCORE_ENABLED = os.getenv("FOJ_NEWS_SCORE_ENABLED", "false").strip().lower() == "true"
NEWS_BLOCK_BEFORE_MINUTES = max(0, _env_int("FOJ_NEWS_BLOCK_BEFORE_MIN", 30))
NEWS_BLOCK_AFTER_MINUTES = max(0, _env_int("FOJ_NEWS_BLOCK_AFTER_MIN", 15))
NEWS_BLOCK_IMPACTS = tuple(
    x.strip().upper() for x in os.getenv("FOJ_NEWS_BLOCK_IMPACTS", "HIGH").split(",") if x.strip()
)

# The technical score max is 80; opt-in legacy news scoring raises it to 85.
SIGNAL_SCORE_MAX = 85 if NEWS_SCORE_ENABLED else 80
SIGNAL_MIN_SCORE = max(0, min(SIGNAL_SCORE_MAX, _env_int("FOJ_SIGNAL_MIN_SCORE", 0)))
REGIME_LOOKBACK = max(20, _env_int("FOJ_REGIME_LOOKBACK", 50))

def _env_id_set(name: str) -> frozenset[int]:
    values = set()
    for token in os.getenv(name, "").replace(";", ",").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            values.add(int(token))
        except ValueError:
            raise ValueError(f"{name} contains a non-integer Telegram user ID: {token!r}")
    return frozenset(values)

TELEGRAM_ADMIN_IDS = _env_id_set("TELEGRAM_ADMIN_IDS")

# ============================================================
# WATCHLIST — EMPTY BY DEFAULT. No seeded fallback.
#
# data/watchlist.txt is the single source of truth and survives restarts.
# It is written by data/watchlist_manager.py on every add/remove.
#
# There is deliberately NO default symbol list. The previous
# `return symbols or list(_DEFAULT_SYMBOLS)` meant an empty file silently
# became 32 instruments — so "empty" was unreachable and a cleared
# watchlist resurrected itself on the next start.
#
# Empty means empty. Add instruments with /addpair or the AI; anything
# MT5 lists is reachable (414 tradeable on this terminal).
# ============================================================
_WATCHLIST_FILE = Path("data/watchlist.txt")
_WATCHLIST_HEADER = (
    "# FOJ Watchlist — EMPTY BY DEFAULT.\n"
    "# Managed by /addpair, /removepair and the AI instrument tools.\n"
    "# One symbol per line. '#' lines are ignored. Survives restarts.\n"
    "# Anything your MT5 terminal lists can be added, e.g.:\n"
    "#   /addpair EURUSD   /addpair gold   /addpair ustec\n"
)

def _load_watchlist() -> list[str]:
    """Read the watchlist. Missing file -> create empty. Empty -> []."""
    if not _WATCHLIST_FILE.exists():
        _WATCHLIST_FILE.parent.mkdir(parents=True, exist_ok=True)
        _WATCHLIST_FILE.write_text(_WATCHLIST_HEADER, encoding="utf-8")
        return []
    symbols: list[str] = []
    seen: set[str] = set()
    with open(_WATCHLIST_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip().upper()
            if not line or line.startswith("#"):
                continue
            if line not in seen:
                seen.add(line)
                symbols.append(line)
    return symbols          # NO fallback. Empty is a valid state.

ALL_PAIRS = _load_watchlist()