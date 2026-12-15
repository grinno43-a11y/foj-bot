from __future__ import annotations

import json
import os
import sqlite3
import threading
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from strategy.setup_identity import (
    SetupState, TERMINAL_STATES, can_transition, is_terminal, norm_time, now_iso, state_rank,
)

DB_PATH = Path(os.getenv("FOJ_DB_PATH", "data/foj_state.sqlite3"))
MAX_DELIVERY_ATTEMPTS = 10
RETRY_DELAYS_SECONDS = (30, 60, 120, 300, 900, 1800, 3600)


def _finite_float(value: Any, default: float = 0.0) -> float:
    """Convert persisted numeric values safely; reject NaN and infinity."""
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _analytics_timestamp(value: Any) -> datetime:
    """Parse event timestamps for chronological lifecycle analytics (UTC)."""
    try:
        raw = str(value or "").strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        # Invalid legacy timestamps sort first deterministically, rather than
        # crashing a read-only analytics command.
        return datetime.min.replace(tzinfo=timezone.utc)


# Whitelist: column names are never taken from caller input unchecked.
_SETUP_COLUMNS = frozenset({
    "symbol", "direction", "poi_type", "tracking_tier",
    "ob_time", "ob_confirmation_time", "ob_high", "ob_low",
    "state", "state_rank", "first_seen", "updated_at",
    "is_active", "seeded",
    "cascade_count", "anchor_time", "anchor_high", "anchor_low",
    "qualification_method", "qualification_time",
    "sweep_time", "sweep_high", "sweep_low", "sweep_level", "cycle_number",
    "cisd_time", "cisd_level", "cisd_model",
    "entry_model", "entry_price", "sl_price", "tp_price", "rr",
    "entry_time", "halfway_price", "halfway_hit",
    "exit_time", "exit_reason", "notes", "market_regime",
    "signal_score", "news_risk", "news_context",
})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS setups (
    setup_id             TEXT PRIMARY KEY,
    symbol               TEXT NOT NULL,
    direction            TEXT NOT NULL,
    poi_type             TEXT,
    ob_time              TEXT,
    ob_confirmation_time TEXT,
    ob_high              REAL,
    ob_low               REAL,
    state                TEXT NOT NULL,
    state_rank           INTEGER NOT NULL DEFAULT 0,
    first_seen           TEXT,
    updated_at           TEXT,
    is_active            INTEGER NOT NULL DEFAULT 1,
    tracking_tier        TEXT NOT NULL DEFAULT 'HOT',
    seeded               INTEGER NOT NULL DEFAULT 0,
    cascade_count        INTEGER DEFAULT 0,
    anchor_time          TEXT,
    anchor_high          REAL,
    anchor_low           REAL,
    qualification_method TEXT,
    qualification_time   TEXT,
    sweep_time           TEXT,
    sweep_high           REAL,
    sweep_low            REAL,
    sweep_level          REAL,
    cycle_number         INTEGER,
    cisd_time            TEXT,
    cisd_level           REAL,
    cisd_model           TEXT,
    entry_model          TEXT,
    entry_price          REAL,
    sl_price             REAL,
    tp_price             REAL,
    rr                   REAL,
    entry_time           TEXT,
    halfway_price        REAL,
    halfway_hit          INTEGER DEFAULT 0,
    exit_time            TEXT,
    exit_reason          TEXT,
    notes                TEXT,
    market_regime        TEXT,
    signal_score         REAL,
    news_risk            TEXT,
    news_context         TEXT
);
CREATE INDEX IF NOT EXISTS idx_setups_symbol ON setups(symbol);
CREATE INDEX IF NOT EXISTS idx_setups_state  ON setups(state);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    setup_id   TEXT NOT NULL,
    event_type TEXT NOT NULL,
    event_time TEXT NOT NULL,
    payload    TEXT,
    created_at TEXT,
    UNIQUE(setup_id, event_type, event_time)
);
CREATE INDEX IF NOT EXISTS idx_events_setup ON events(setup_id);

CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    setup_id   TEXT NOT NULL,
    event_type TEXT NOT NULL,
    event_time TEXT NOT NULL,
    chat_id    INTEGER NOT NULL,
    body       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    attempts   INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT,
    sent_at    TEXT,
    next_attempt_at TEXT,
    last_attempt_at TEXT,
    claim_owner TEXT,
    claim_until TEXT,
    UNIQUE(setup_id, event_type, event_time, chat_id)
);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, id);

CREATE TABLE IF NOT EXISTS alert_subscribers (
    user_id INTEGER NOT NULL,
    chat_id INTEGER PRIMARY KEY,
    alerts_enabled INTEGER NOT NULL DEFAULT 1,
    joined_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_subscribers_enabled ON alert_subscribers(alerts_enabled);

CREATE TABLE IF NOT EXISTS notification_preferences (
    user_id INTEGER PRIMARY KEY,
    order_block INTEGER NOT NULL DEFAULT 1,
    mitigation INTEGER NOT NULL DEFAULT 1,
    liquidity INTEGER NOT NULL DEFAULT 1,
    confirmation INTEGER NOT NULL DEFAULT 1,
    entry INTEGER NOT NULL DEFAULT 1,
    trade_progress INTEGER NOT NULL DEFAULT 1,
    trade_outcome INTEGER NOT NULL DEFAULT 1,
    invalidation INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS economic_events (
    event_id TEXT PRIMARY KEY,
    event_time TEXT NOT NULL,
    currency TEXT NOT NULL,
    impact TEXT NOT NULL,
    title TEXT NOT NULL,
    actual TEXT,
    forecast TEXT,
    previous TEXT,
    source TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_economic_events_time ON economic_events(event_time);
CREATE INDEX IF NOT EXISTS idx_economic_events_currency ON economic_events(currency, event_time);
"""


class SetupStore:
    """
    Persistent setup state + durable, retryable notification outbox.

    Duplicate prevention is enforced by UNIQUE constraints, not by application
    bookkeeping: re-observing the same stage of the same setup is a no-op even
    across restarts, concurrent scans, or overlapping windows.
    """

    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(_SCHEMA)
            # In-place migration for databases created before hot/cold OB tiers.
            columns = {r[1] for r in self._conn.execute("PRAGMA table_info(setups)")}
            if "tracking_tier" not in columns:
                self._conn.execute(
                    "ALTER TABLE setups ADD COLUMN tracking_tier TEXT NOT NULL DEFAULT 'HOT'"
                )
            for column, declaration in (
                ("market_regime", "TEXT"),
                ("signal_score", "REAL"),
                ("news_risk", "TEXT"),
                ("news_context", "TEXT"),
            ):
                if column not in columns:
                    self._conn.execute(f"ALTER TABLE setups ADD COLUMN {column} {declaration}")
            outbox_columns = {r[1] for r in self._conn.execute("PRAGMA table_info(outbox)")}
            if "next_attempt_at" not in outbox_columns:
                self._conn.execute("ALTER TABLE outbox ADD COLUMN next_attempt_at TEXT")
            if "last_attempt_at" not in outbox_columns:
                self._conn.execute("ALTER TABLE outbox ADD COLUMN last_attempt_at TEXT")
            if "claim_owner" not in outbox_columns:
                self._conn.execute("ALTER TABLE outbox ADD COLUMN claim_owner TEXT")
            if "claim_until" not in outbox_columns:
                self._conn.execute("ALTER TABLE outbox ADD COLUMN claim_until TEXT")

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    # ---------------- meta ----------------
    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def get_meta(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    # ---------------- per-chat display timezone ----------------
    def set_display_timezone(self, chat_id: int, zone: str) -> None:
        """Store a validated IANA zone; empty string reverts to the server default."""
        self.set_meta(f"prefs:display_tz:{int(chat_id)}", str(zone or "").strip())

    def display_timezone(self, chat_id: int) -> Optional[str]:
        value = (self.get_meta(f"prefs:display_tz:{int(chat_id)}") or "").strip()
        return value or None

    # ---------------- alert subscribers ----------------
    def set_subscriber(self, user_id: int, chat_id: int, enabled: bool = True) -> None:
        ts = now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO alert_subscribers(user_id, chat_id, alerts_enabled, joined_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?) ON CONFLICT(chat_id) DO UPDATE SET "
                "user_id=excluded.user_id, alerts_enabled=excluded.alerts_enabled, updated_at=excluded.updated_at",
                (int(user_id), int(chat_id), 1 if enabled else 0, ts, ts),
            )

    def alert_subscribers(self, *, enabled_only: bool = True) -> list[dict]:
        sql = "SELECT * FROM alert_subscribers"
        if enabled_only: sql += " WHERE alerts_enabled=1"
        sql += " ORDER BY joined_at"
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql).fetchall()]

    def disable_subscriber(self, chat_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE alert_subscribers SET alerts_enabled=0, updated_at=? WHERE chat_id=?",
                (now_iso(), int(chat_id)),
            )
            self._conn.execute(
                "UPDATE outbox SET status='cancelled', last_error='subscriber disabled', next_attempt_at=NULL "
                "WHERE chat_id=? AND status='pending'", (int(chat_id),),
            )

    # ---------------- notification preferences ----------------
    PREFERENCE_CATEGORIES = {
        "order_block": "Order block",
        "mitigation": "Mitigation",
        "liquidity": "Liquidity",
        "confirmation": "Confirmation",
        "entry": "Entry",
        "trade_progress": "Trade progress",
        "trade_outcome": "Trade outcome",
        "invalidation": "Invalidation",
    }

    def notification_preferences(self, user_id: int) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM notification_preferences WHERE user_id=?",
                (int(user_id),),
            ).fetchone()
            if row is None:
                return {key: True for key in self.PREFERENCE_CATEGORIES}
            return {
                key: bool(row[key])
                for key in self.PREFERENCE_CATEGORIES
            }

    def set_notification_preference(
        self, user_id: int, category: str, enabled: bool
    ) -> None:
        category = str(category).strip().lower()
        if category not in self.PREFERENCE_CATEGORIES:
            raise ValueError(f"Unknown notification category: {category}")
        ts = now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO notification_preferences "
                f"(user_id, {category}, updated_at) VALUES (?, ?, ?) "
                f"ON CONFLICT(user_id) DO UPDATE SET "
                f"{category}=excluded.{category}, updated_at=excluded.updated_at",
                (int(user_id), 1 if enabled else 0, ts),
            )

    def notification_category_enabled(
        self, user_id: int, category: str
    ) -> bool:
        category = str(category).strip().lower()
        if category not in self.PREFERENCE_CATEGORIES:
            raise ValueError(f"Unknown notification category: {category}")
        return self.notification_preferences(user_id)[category]

    # ---------------- setups ----------------
    def get(self, setup_id: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM setups WHERE setup_id=?", (setup_id,)
            ).fetchone()
            return dict(row) if row else None

    def upsert_setup(self, setup_id: str, **fields: Any) -> dict:
        """
        Create the setup if unseen, otherwise refresh descriptive fields.
        State is NEVER changed here — use advance() for transitions.
        """
        clean = {k: v for k, v in fields.items() if k in _SETUP_COLUMNS}
        clean.pop("state", None)
        clean.pop("state_rank", None)
        ts = now_iso()
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT setup_id FROM setups WHERE setup_id=?", (setup_id,)
            ).fetchone()
            if existing is None:
                state = SetupState.NEW_OB.value
                row = {
                    "symbol": clean.get("symbol", ""),
                    "direction": clean.get("direction", ""),
                    **clean,
                    "state": state,
                    "state_rank": state_rank(state),
                    "first_seen": ts,
                    "updated_at": ts,
                }
                cols = [c for c in row if c in _SETUP_COLUMNS]
                sql = (
                    f"INSERT INTO setups(setup_id, {', '.join(cols)}) "
                    f"VALUES(?, {', '.join('?' for _ in cols)})"
                )
                self._conn.execute(sql, [setup_id] + [row[c] for c in cols])
            elif clean:
                clean["updated_at"] = ts
                cols = list(clean)
                sql = f"UPDATE setups SET {', '.join(c + '=?' for c in cols)} WHERE setup_id=?"
                self._conn.execute(sql, [clean[c] for c in cols] + [setup_id])
        return self.get(setup_id)

    def advance(self, setup_id: str, new_state: Any, *,
                event_time: Any = None, payload: Optional[dict] = None,
                chat_id: Optional[int] = None, body: Optional[str] = None,
                **fields: Any) -> bool:
        """
        Attempt a lifecycle transition.

        Returns True only when the transition was accepted AND the stage event
        was newly recorded. A notification is enqueued only in that case, and
        never for cold-start seeded setups. This is the single choke point for
        duplicate alerts.
        """
        nxt = str(getattr(new_state, "value", new_state)).upper()
        clean = {k: v for k, v in fields.items() if k in _SETUP_COLUMNS}
        clean.pop("state", None)
        clean.pop("state_rank", None)
        with self._lock, self._conn:
            raw = self._conn.execute(
                "SELECT * FROM setups WHERE setup_id=?", (setup_id,)
            ).fetchone()
            if raw is None:
                return False
            row = dict(raw)
            if not can_transition(row["state"], nxt):
                return False
            clean["state"] = nxt
            clean["state_rank"] = state_rank(nxt)
            clean["updated_at"] = now_iso()
            if is_terminal(nxt):
                clean.setdefault("exit_reason", nxt)
                # Terminal lifecycle states are no longer active setups.
                # Force this even if a caller supplied stale is_active=True.
                clean["is_active"] = 0
            cols = list(clean)
            self._conn.execute(
                f"UPDATE setups SET {', '.join(c + '=?' for c in cols)} WHERE setup_id=?",
                [clean[c] for c in cols] + [setup_id],
            )
            et = norm_time(event_time) or now_iso()
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO events(setup_id, event_type, event_time, payload, created_at) "
                "VALUES(?, ?, ?, ?, ?)",
                (setup_id, nxt, et,
                 json.dumps(payload) if payload else None, now_iso()),
            )
            if cur.rowcount == 0:
                return False
            if chat_id is not None and body and not row["seeded"]:
                self._conn.execute(
                    "INSERT OR IGNORE INTO outbox"
                    "(setup_id, event_type, event_time, chat_id, body, created_at) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (setup_id, nxt, et, int(chat_id), body, now_iso()),
                )
            return True

    def set_active(self, setup_id: str, active: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE setups SET is_active=?, updated_at=? WHERE setup_id=?",
                (1 if active else 0, now_iso(), setup_id),
            )

    def active_setups(self, symbol: Optional[str] = None, *, tracking_tier: Optional[str] = None) -> list[dict]:
        placeholders = ", ".join("?" for _ in TERMINAL_STATES)
        sql = f"SELECT * FROM setups WHERE state NOT IN ({placeholders})"
        params: list[Any] = list(TERMINAL_STATES)
        if symbol:
            sql += " AND symbol=?"
            params.append(symbol.upper())
        if tracking_tier:
            sql += " AND tracking_tier=?"
            params.append(str(tracking_tier).upper())
        sql += " ORDER BY symbol, ob_time"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def counts_by_state(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT state, COUNT(*) AS n FROM setups GROUP BY state"
            ).fetchall()
            return {r["state"]: r["n"] for r in rows}

    def events_for(self, setup_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE setup_id=? ORDER BY id", (setup_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def replay_events(self, setup_id: str) -> list[dict]:
        """Return recorded lifecycle events in chronological order without writes."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE setup_id=? "
                "ORDER BY event_time ASC, id ASC",
                (setup_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    # ---------------- read-only history and analytics ----------------
    def recent_setups(self, symbol: Optional[str] = None, limit: int = 20) -> list[dict]:
        """Return persisted setups, newest first. This is recorded state, not a replay."""
        limit = max(1, min(int(limit), 100))
        sql = "SELECT * FROM setups"
        params: list[Any] = []
        if symbol:
            sql += " WHERE symbol=?"
            params.append(str(symbol).strip().upper())
        # Use market/setup chronology rather than updated_at: a rescan can
        # refresh many old records together and make them look newly created.
        sql += (
            " ORDER BY COALESCE(ob_confirmation_time, ob_time, first_seen, updated_at) DESC, "
            "setup_id DESC LIMIT ?"
        )
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def notification_history(self, chat_id: int, limit: int = 20) -> list[dict]:
        """Return actual outbox delivery records for one chat; never implies replay."""
        limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, setup_id, event_type, event_time, status, attempts, "
                "last_error, created_at, sent_at "
                "FROM outbox WHERE chat_id=? ORDER BY id DESC LIMIT ?",
                (int(chat_id), limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def _resolved_outcome_analytics(self, symbol: Optional[str] = None) -> dict[str, Any]:
        """Compute R-based sequence metrics from first persisted terminal outcomes."""
        where = ""
        params: list[Any] = []
        if symbol:
            where = " AND s.symbol=?"
            params.append(str(symbol).strip().upper())
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.setup_id, s.rr, e.event_type, e.event_time "
                "FROM setups s JOIN events e ON e.setup_id=s.setup_id "
                "WHERE e.event_type IN ('TARGET_HIT','STOP_LOSS_HIT')" + where,
                params,
            ).fetchall()
        # One terminal outcome per setup. If a damaged/legacy database contains
        # both outcome types, the earliest persisted terminal event wins.
        rows = sorted(rows, key=lambda row: (
            _analytics_timestamp(row['event_time']), str(row['setup_id']),
            str(row['event_type']),
        ))
        sequence: list[tuple[datetime, str, float]] = []
        seen: set[str] = set()
        for row in rows:
            setup_id = str(row['setup_id'])
            if setup_id in seen:
                continue
            seen.add(setup_id)
            outcome = str(row['event_type'])
            realized_r = max(0.0, _finite_float(row['rr'])) if outcome == 'TARGET_HIT' else -1.0
            sequence.append((_analytics_timestamp(row['event_time']), setup_id, realized_r))
        wins = [r for _, _, r in sequence if r > 0]
        losses = [-r for _, _, r in sequence if r < 0]
        net_r = sum(r for _, _, r in sequence)
        gross_profit_r = sum(wins)
        gross_loss_r = sum(losses)
        resolved = len(sequence)
        equity = peak = max_drawdown = 0.0
        current_win = current_loss = max_win_streak = max_loss_streak = 0
        for _, _, realized_r in sequence:
            equity += realized_r
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, peak - equity)
            if realized_r > 0:
                current_win += 1
                current_loss = 0
            else:
                current_loss += 1
                current_win = 0
            max_win_streak = max(max_win_streak, current_win)
            max_loss_streak = max(max_loss_streak, current_loss)
        profit_factor = (gross_profit_r / gross_loss_r) if gross_loss_r else (None if gross_profit_r else 0.0)
        return {
            'resolved_setups': resolved,
            'gross_profit_r': gross_profit_r,
            'gross_loss_r': gross_loss_r,
            'expectancy_r': (net_r / resolved) if resolved else 0.0,
            'profit_factor': profit_factor,
            'average_win_r': (gross_profit_r / len(wins)) if wins else 0.0,
            'average_loss_r': (gross_loss_r / len(losses)) if losses else 0.0,
            'max_drawdown_r': max_drawdown,
            'max_win_streak': max_win_streak,
            'max_loss_streak': max_loss_streak,
            'recovery_factor': (net_r / max_drawdown) if max_drawdown else None,
        }

    def analytics_by_score(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        """Read-only outcome comparison by persisted deterministic score band."""
        where = "WHERE s.symbol=?" if symbol else ""
        params = [str(symbol).strip().upper()] if symbol else []
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.setup_id, s.signal_score, s.rr, "
                "MAX(CASE WHEN e.event_type='ENTRY_TRIGGERED' THEN 1 ELSE 0 END) AS triggered, "
                "MAX(CASE WHEN e.event_type='TARGET_HIT' THEN 1 ELSE 0 END) AS won, "
                "MAX(CASE WHEN e.event_type='STOP_LOSS_HIT' THEN 1 ELSE 0 END) AS lost "
                "FROM setups s LEFT JOIN events e ON e.setup_id=s.setup_id "
                + where + " GROUP BY s.setup_id", params,
            ).fetchall()
        bands = {key: [] for key in ('D (<50)', 'C (50-64)', 'B (65-79)', 'A (80+)', 'UNSCORED')}
        for row in rows:
            score = row['signal_score']
            if score is None:
                band = 'UNSCORED'
            else:
                value = _finite_float(score, float('nan'))
                if not math.isfinite(value):
                    band = 'UNSCORED'
                elif value < 50:
                    band = 'D (<50)'
                elif value < 65:
                    band = 'C (50-64)'
                elif value < 80:
                    band = 'B (65-79)'
                else:
                    band = 'A (80+)'
            bands[band].append(row)
        output = []
        for band, members in bands.items():
            if not members:
                continue
            wins = sum(int(row['won'] or 0) for row in members)
            losses = sum(int(row['lost'] or 0) for row in members)
            triggered = sum(int(row['triggered'] or 0) for row in members)
            net_r = sum(
                max(0.0, _finite_float(row['rr'])) if row['won']
                else -1.0 if row['lost'] else 0.0
                for row in members
            )
            resolved = wins + losses
            output.append({
                'score_band': band, 'setups': len(members), 'triggered': triggered,
                'wins': wins, 'losses': losses,
                'win_rate': wins / resolved * 100.0 if resolved else 0.0,
                'net_r': net_r, 'expectancy_r': net_r / resolved if resolved else 0.0,
            })
        return output

    def _performance_query(self, symbol: Optional[str] = None) -> dict[str, Any]:
        where = ""
        params: list[Any] = []
        if symbol:
            where = "WHERE s.symbol=?"
            params.append(str(symbol).strip().upper())
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT s.setup_id, s.symbol, s.state, s.exit_reason, s.rr,
                       s.is_active, s.first_seen, s.entry_time,
                       s.market_regime, s.news_risk,
                       MAX(CASE WHEN e.event_type='ENTRY_TRIGGERED' THEN 1 ELSE 0 END) AS triggered,
                       MAX(CASE WHEN e.event_type='TARGET_HIT' THEN 1 ELSE 0 END) AS won,
                       MAX(CASE WHEN e.event_type='STOP_LOSS_HIT' THEN 1 ELSE 0 END) AS lost,
                       MAX(CASE WHEN e.event_type='M15_CISD' THEN 1 ELSE 0 END) AS cisd
                FROM setups s
                LEFT JOIN events e ON e.setup_id=s.setup_id
                {where}
                GROUP BY s.setup_id
                """, params
            ).fetchall()
        total = len(rows)
        wins = sum(int(r["won"] or 0) for r in rows)
        losses = sum(int(r["lost"] or 0) for r in rows)
        triggered = sum(int(r["triggered"] or 0) for r in rows)
        cisd = sum(int(r["cisd"] or 0) for r in rows)
        invalidated = [r for r in rows if r["state"] == "INVALIDATED" or r["exit_reason"] == "INVALIDATED"]
        missed = sum(1 for r in invalidated if str(r["exit_reason"] or "").upper() == "MISSED_TARGET")
        before_fill = sum(1 for r in invalidated if str(r["exit_reason"] or "").upper() == "INVALIDATED_BEFORE_FILL")
        active = sum(1 for r in rows if bool(r["is_active"]) and r["state"] not in TERMINAL_STATES)
        rr_values = [_finite_float(r["rr"]) for r in rows if r["triggered"] and r["rr"] is not None]
        net_r = sum((max(0.0, _finite_float(r["rr"])) if r["won"] else -1.0 if r["lost"] else 0.0) for r in rows)
        extended = self._resolved_outcome_analytics(symbol)
        denominator = wins + losses
        return {
            "total_setups": total, "total_cisd": cisd, "triggered": triggered,
            "wins": wins, "losses": losses, "invalidated": len(invalidated),
            "missed_target": missed, "invalidated_before_fill": before_fill,
            "active_open": active,
            "win_rate": (wins / denominator * 100.0) if denominator else 0.0,
            "net_r": net_r,
            "average_rr_triggered": (sum(rr_values) / len(rr_values)) if rr_values else 0.0,
            "fill_rate": (triggered / cisd * 100.0) if cisd else 0.0,
            **extended,
            "disclaimer": "SQLite chart-touch lifecycle metrics; not broker-executed P&L.",
        }

    def performance_stats(self, symbol: Optional[str] = None) -> dict[str, Any]:
        """Read-only outcome metrics based on recorded setup lifecycle events."""
        return self._performance_query(symbol)

    def symbol_performance(self) -> list[dict[str, Any]]:
        with self._lock:
            symbols = [r["symbol"] for r in self._conn.execute(
                "SELECT DISTINCT symbol FROM setups ORDER BY symbol"
            ).fetchall()]
        output = []
        for symbol in symbols:
            stats = self._performance_query(symbol)
            output.append({
                "symbol": symbol, "setups": stats["total_setups"],
                "triggered": stats["triggered"], "wins": stats["wins"],
                "losses": stats["losses"], "win_rate": stats["win_rate"],
                "net_r": stats["net_r"],
            })
        return output

    def stage_funnel(self, symbol: Optional[str] = None) -> dict[str, Any]:
        clauses, params = [], []
        if symbol:
            clauses.append("s.symbol=?")
            params.append(str(symbol).strip().upper())
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT e.event_type, COUNT(DISTINCT e.setup_id) AS n "
                f"FROM events e JOIN setups s ON s.setup_id=e.setup_id {where} "
                "GROUP BY e.event_type", params
            ).fetchall()
        counts = {r["event_type"]: int(r["n"]) for r in rows}
        return {
            "H4": {"NEW_OB": counts.get("NEW_OB", 0),
                   "OB_MITIGATED": counts.get("OB_MITIGATED", 0)},
            "H1": {"H1_SWEEP": counts.get("H1_SWEEP", 0)},
            "M15": {key: counts.get(key, 0) for key in (
                "M15_CISD", "ENTRY_READY", "ENTRY_TRIGGERED",
                "TARGET_50_PERCENT", "TARGET_HIT", "STOP_LOSS_HIT")},
        }

    def analytics_by_session(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        where = "WHERE s.symbol=?" if symbol else ""
        params = [str(symbol).strip().upper()] if symbol else []
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT CASE
                    WHEN CAST(strftime('%H', COALESCE(s.entry_time, s.first_seen)) AS INTEGER) < 7 THEN 'ASIA'
                    WHEN CAST(strftime('%H', COALESCE(s.entry_time, s.first_seen)) AS INTEGER) < 12 THEN 'LONDON'
                    WHEN CAST(strftime('%H', COALESCE(s.entry_time, s.first_seen)) AS INTEGER) < 21 THEN 'NEW_YORK'
                    ELSE 'ROLLOVER' END AS session,
                    COUNT(*) AS setups,
                    SUM(CASE WHEN EXISTS(SELECT 1 FROM events e WHERE e.setup_id=s.setup_id AND e.event_type='TARGET_HIT') THEN 1 ELSE 0 END) AS wins,
                    SUM(CASE WHEN EXISTS(SELECT 1 FROM events e WHERE e.setup_id=s.setup_id AND e.event_type='STOP_LOSS_HIT') THEN 1 ELSE 0 END) AS losses
                FROM setups s {where}
                GROUP BY session ORDER BY session
                """, params
            ).fetchall()
        return [dict(r) for r in rows]

    def analytics_by_regime(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        where = "WHERE market_regime IS NOT NULL"
        params: list[Any] = []
        if symbol:
            where += " AND symbol=?"
            params.append(str(symbol).strip().upper())
        with self._lock:
            rows = self._conn.execute(
                f"SELECT market_regime AS regime, COUNT(*) AS setups, "
                "SUM(CASE WHEN EXISTS(SELECT 1 FROM events e WHERE e.setup_id=setups.setup_id AND e.event_type='TARGET_HIT') THEN 1 ELSE 0 END) AS wins, "
                "SUM(CASE WHEN EXISTS(SELECT 1 FROM events e WHERE e.setup_id=setups.setup_id AND e.event_type='STOP_LOSS_HIT') THEN 1 ELSE 0 END) AS losses "
                f"FROM setups {where} GROUP BY market_regime ORDER BY market_regime", params
            ).fetchall()
        return [dict(r) for r in rows]

    def update_signal_context(self, symbol: str, cisd_time: Any, *,
                              market_regime: str, signal_score: float,
                              news_risk: str, news_context: str = "") -> int:
        stamp = norm_time(cisd_time)
        if not stamp:
            return 0
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE setups SET market_regime=?, signal_score=?, news_risk=?, news_context=?, updated_at=? "
                "WHERE symbol=? AND cisd_time=?",
                (str(market_regime), float(signal_score), str(news_risk),
                 str(news_context)[:1000], now_iso(), str(symbol).upper(), stamp),
            )
            return int(cur.rowcount)

    def upsert_economic_events(self, events: list[dict[str, Any]]) -> int:
        inserted = 0
        with self._lock, self._conn:
            for event in events:
                cur = self._conn.execute(
                    "INSERT INTO economic_events(event_id,event_time,currency,impact,title,actual,forecast,previous,source,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id) DO UPDATE SET "
                    "event_time=excluded.event_time,currency=excluded.currency,impact=excluded.impact,"
                    "title=excluded.title,actual=excluded.actual,forecast=excluded.forecast,"
                    "previous=excluded.previous,source=excluded.source,updated_at=excluded.updated_at",
                    (event["event_id"], event["event_time"], event["currency"], event["impact"],
                     event["title"], event.get("actual"), event.get("forecast"), event.get("previous"),
                     event.get("source"), now_iso()),
                )
                inserted += max(0, cur.rowcount)
        return inserted

    def replace_economic_events_for_source(self, events: list[dict[str, Any]], source: str) -> int:
        """Atomically replace one provider snapshot so cancelled/removed events vanish."""
        inserted = 0
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM economic_events WHERE source=?", (str(source),))
            for event in events:
                cur = self._conn.execute(
                    "INSERT INTO economic_events(event_id,event_time,currency,impact,title,actual,forecast,previous,source,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id) DO UPDATE SET "
                    "event_time=excluded.event_time,currency=excluded.currency,impact=excluded.impact,"
                    "title=excluded.title,actual=excluded.actual,forecast=excluded.forecast,"
                    "previous=excluded.previous,source=excluded.source,updated_at=excluded.updated_at",
                    (event["event_id"], event["event_time"], event["currency"], event["impact"],
                     event["title"], event.get("actual"), event.get("forecast"), event.get("previous"),
                     str(source), now_iso()),
                )
                inserted += max(0, cur.rowcount)
        return inserted

    def economic_events(self, *, start: Optional[str] = None, end: Optional[str] = None,
                        currencies: Optional[list[str]] = None, limit: int = 200) -> list[dict[str, Any]]:
        clauses, params = [], []
        if start:
            clauses.append("event_time>=?")
            params.append(start)
        if end:
            clauses.append("event_time<=?")
            params.append(end)
        if currencies:
            vals = [str(c).upper() for c in currencies]
            clauses.append("currency IN (" + ",".join("?" for _ in vals) + ")")
            params.extend(vals)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(int(limit), 1000)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM economic_events" + where + " ORDER BY event_time LIMIT ?", params
            ).fetchall()
        return [dict(r) for r in rows]

    def analytics_by_news_risk(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        where = "WHERE news_risk IS NOT NULL"
        params: list[Any] = []
        if symbol:
            where += " AND symbol=?"
            params.append(str(symbol).strip().upper())
        with self._lock:
            rows = self._conn.execute(
                f"SELECT news_risk AS risk, COUNT(*) AS setups, "
                "SUM(CASE WHEN EXISTS(SELECT 1 FROM events e WHERE e.setup_id=setups.setup_id AND e.event_type='TARGET_HIT') THEN 1 ELSE 0 END) AS wins, "
                "SUM(CASE WHEN EXISTS(SELECT 1 FROM events e WHERE e.setup_id=setups.setup_id AND e.event_type='STOP_LOSS_HIT') THEN 1 ELSE 0 END) AS losses "
                f"FROM setups {where} GROUP BY news_risk ORDER BY news_risk", params
            ).fetchall()
        return [dict(r) for r in rows]

    def analytics_summary(self) -> dict[str, Any]:
        """Aggregate lifecycle outcomes, funnel and delivery records from SQLite."""
        with self._lock:
            setup_rows = self._conn.execute(
                "SELECT state, COUNT(*) AS n FROM setups GROUP BY state"
            ).fetchall()
            event_rows = self._conn.execute(
                "SELECT event_type, COUNT(*) AS n FROM events GROUP BY event_type"
            ).fetchall()
            delivery_rows = self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM outbox GROUP BY status"
            ).fetchall()
            total_setups = int(self._conn.execute("SELECT COUNT(*) FROM setups").fetchone()[0])
            total_events = int(self._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        return {
            "setups_by_state": {r["state"]: int(r["n"]) for r in setup_rows},
            "events_by_type": {r["event_type"]: int(r["n"]) for r in event_rows},
            "notifications_by_status": {r["status"]: int(r["n"]) for r in delivery_rows},
            "total_setups": total_setups, "total_events": total_events,
            "performance": self.performance_stats(),
            "symbol_breakdown": self.symbol_performance(),
            "stage_funnel": self.stage_funnel(),
            "session_breakdown": self.analytics_by_session(),
            "regime_breakdown": self.analytics_by_regime(),
            "news_risk_breakdown": self.analytics_by_news_risk(),
            "score_breakdown": self.analytics_by_score(),
        }

    # ---------------- outbox ----------------
    def enqueue(self, setup_id: str, event_type: str, event_time: Any,
                chat_id: int, body: str) -> bool:
        et = norm_time(event_time) or now_iso()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO outbox"
                "(setup_id, event_type, event_time, chat_id, body, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                (setup_id, str(event_type), et, int(chat_id), body, now_iso()),
            )
            return cur.rowcount > 0

    def has_alert(self, setup_id: str, event_type: str) -> bool:
        """True when this stage was actually queued/sent to someone (not cancelled)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM outbox WHERE setup_id=? AND event_type=? "
                "AND status IN ('pending','sent') LIMIT 1",
                (setup_id, str(event_type)),
            ).fetchone()
            return row is not None

    def pending_notifications(self, limit: int = 20) -> list[dict]:
        """Read due, unclaimed notifications (primarily for diagnostics/tests)."""
        now = now_iso()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM outbox WHERE status='pending' AND attempts < ? "
                "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                "AND (claim_until IS NULL OR claim_until <= ?) "
                "ORDER BY id LIMIT ?",
                (MAX_DELIVERY_ATTEMPTS, now, now, int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def claim_pending_notifications(self, owner: str, limit: int = 20,
                                    lease_seconds: int = 180) -> list[dict]:
        """Atomically lease due rows to one worker across threads/processes.

        BEGIN IMMEDIATE serializes competing claimers. Expired leases are
        reclaimable after a worker crash; owner checks prevent a stale worker
        from marking a row sent after another worker has reclaimed it.
        """
        from datetime import datetime, timedelta, timezone
        now_dt = datetime.now(timezone.utc)
        now = now_dt.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
        until = (now_dt + timedelta(seconds=max(30, int(lease_seconds))))
        until_s = until.replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M:%S")
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(
                    "UPDATE outbox SET claim_owner=?, claim_until=? "
                    "WHERE id IN (SELECT id FROM outbox WHERE status='pending' "
                    "AND attempts < ? AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                    "AND (claim_until IS NULL OR claim_until <= ?) "
                    "ORDER BY id LIMIT ?)",
                    (str(owner), until_s, MAX_DELIVERY_ATTEMPTS, now, now, int(limit)),
                )
                rows = self._conn.execute(
                    "SELECT * FROM outbox WHERE status='pending' AND claim_owner=? "
                    "ORDER BY id", (str(owner),)
                ).fetchall()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return [dict(r) for r in rows]

    def mark_attempt(self, outbox_id: int, owner: str | None = None) -> None:
        with self._lock, self._conn:
            if owner is None:
                self._conn.execute(
                    "UPDATE outbox SET last_attempt_at=? WHERE id=? AND status='pending'",
                    (now_iso(), int(outbox_id)),
                )
            else:
                self._conn.execute(
                    "UPDATE outbox SET last_attempt_at=? WHERE id=? AND status='pending' AND claim_owner=?",
                    (now_iso(), int(outbox_id), str(owner)),
                )

    def mark_sent(self, outbox_id: int, owner: str | None = None) -> None:
        with self._lock, self._conn:
            where = "id=?" if owner is None else "id=? AND claim_owner=?"
            args = (now_iso(), int(outbox_id)) if owner is None else (now_iso(), int(outbox_id), str(owner))
            cur = self._conn.execute(
                f"UPDATE outbox SET status='sent', sent_at=?, next_attempt_at=NULL, last_error=NULL, "
                f"claim_owner=NULL, claim_until=NULL WHERE {where}", args,
            )
            if cur.rowcount:
                self._conn.execute(
                    "INSERT INTO meta(key, value) VALUES('health:last_delivery', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (now_iso(),)
                )

    def mark_failed(self, outbox_id: int, error: str, *, retryable: bool = True,
                    delay_seconds: Optional[int] = None, owner: str | None = None) -> None:
        """Record a failed attempt and schedule a persisted exponential retry."""
        from datetime import datetime, timedelta, timezone
        with self._lock, self._conn:
            if owner is None:
                row = self._conn.execute(
                    "SELECT attempts FROM outbox WHERE id=?", (int(outbox_id),)
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT attempts FROM outbox WHERE id=? AND claim_owner=?",
                    (int(outbox_id), str(owner)),
                ).fetchone()
            if row is None:
                return
            attempts = int(row["attempts"]) + 1
            terminal = (not retryable) or attempts >= MAX_DELIVERY_ATTEMPTS
            status = "failed" if terminal else "pending"
            delay = (max(1, min(int(delay_seconds), 86400)) if delay_seconds is not None
                     else RETRY_DELAYS_SECONDS[min(attempts - 1, len(RETRY_DELAYS_SECONDS) - 1)])
            next_at = None if terminal else (datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=delay)).isoformat(timespec="seconds")
            self._conn.execute(
                "UPDATE outbox SET attempts=?, status=?, last_error=?, next_attempt_at=?, "
                "claim_owner=NULL, claim_until=NULL WHERE id=?" + (" AND claim_owner=?" if owner is not None else ""),
                ((attempts, status, str(error)[:500], next_at, int(outbox_id), str(owner))
                 if owner is not None else
                 (attempts, status, str(error)[:500], next_at, int(outbox_id))),
            )

    def delivery_health(self) -> dict[str, Any]:
        """Small operational snapshot for /status and admin diagnostics."""
        with self._lock:
            counts = {r["status"]: int(r["n"]) for r in self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM outbox GROUP BY status")}
            oldest = self._conn.execute(
                "SELECT MIN(created_at) AS oldest FROM outbox WHERE status='pending'").fetchone()["oldest"]
            latest = self._conn.execute(
                "SELECT MAX(sent_at) AS latest FROM outbox WHERE status='sent'").fetchone()["latest"]
            meta = {r["key"]: r["value"] for r in self._conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE 'health:%'").fetchall()}
        scans = {k.split(":", 2)[2]: v for k, v in meta.items() if k.startswith("health:last_scan:")}
        return {"counts": counts, "oldest_pending_at": oldest,
                "last_sent_at": latest, "last_worker_heartbeat": meta.get("health:outbox_heartbeat"),
                "last_scans": scans}

    def mark_cancelled(self, outbox_id: int, reason: str, owner: str | None = None) -> None:
        """Stop retrying a queued alert when its recipient loses access."""
        with self._lock, self._conn:
            sql = ("UPDATE outbox SET status='cancelled', last_error=?, "
                   "claim_owner=NULL, claim_until=NULL WHERE id=?")
            args = (str(reason)[:500], int(outbox_id))
            if owner is not None:
                sql += " AND claim_owner=?"
                args += (str(owner),)
            self._conn.execute(sql, args)

    def outbox_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM outbox GROUP BY status"
            ).fetchall()
        return {r["status"]: r["n"] for r in rows}