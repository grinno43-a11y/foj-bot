# FOJ Trading Bot V2 — Stability, Fundamentals & Signal Intelligence

This release keeps FOJ as a signal-generation and notification system. It does
not place, modify, or close broker orders.

## Included milestones and upgrades

1. **System health and recovery** — MT5 terminal/bridge health checks, bounded
   reconnect attempts, background-worker watchdog, 10-minute scan-lock ceiling,
   and deduplicated administrator alerts.
2. **Lifecycle analytics** — win/loss/invalidated/open counts, chart-touch win
   rate, realized R, average R:R for triggered setups, fill rate, symbol
   breakdown, H4/H1/M15 funnel, UTC session and stored regime/news-risk views.
3. **AI claim verification** — read-only setup history, event timeline,
   performance and economic-calendar tools; deterministic numeric output;
   factual market/performance assertions require a read tool in the same turn.
4. **Fundamentals and economic calendar** — configurable JSON feed adapter,
   normalized SQLite event store, pair-to-currency mapping, high-impact admin
   alerts and configurable signal blackout windows.
5. **Market regime detection** — deterministic closed-candle classification:
   TREND_UP, TREND_DOWN, RANGING, HIGH_VOLATILITY or UNKNOWN.
6. **Signal quality scoring** — deterministic 0–85 score and A/B/C/D grade
   based on R:R, H4 OB, H1 sweep, M15 CISD, regime alignment and news context.
7. **Expanded analytics** — session, regime and news-risk breakdowns.
8. **AI trading intelligence** — a read-only, symbol-specific evidence bundle
   joins scanner-held signal snapshots, deterministic score components, recent
   SQLite setup records, symbol lifecycle metrics and calendar availability.
   The AI explains returned evidence but does not generate or override signals.
   `/briefing` and `/report` provide deterministic Telegram summaries.

## Economic calendar provider contract

The calendar connector is intentionally provider-agnostic. Configure a JSON
endpoint; no vendor is hard-coded. The endpoint must return either a JSON array
or an object with an `events` or `data` array. Each item should include:

- `datetime` (or `event_time`, `date`, `time`): ISO-8601 timestamp
- `currency` (or `ccy`): ISO currency code such as USD, EUR, GBP; `country`
  and `country_code` are also accepted for common major economies (for example,
  US → USD and GB → GBP)
- `impact` (or `importance`): HIGH, MEDIUM, LOW (or 3, 2, 1)
- `event` (or `title` / `name`): event label
- Optional `actual`, `forecast`, `previous`, and stable `id`

Naive timestamps are treated as UTC. Invalid or incomplete individual rows are
skipped without discarding valid events from the same response. Only HTTP(S)
endpoints without embedded URL credentials are accepted. The adapter sends an
optional Bearer token from `FOJ_ECONOMIC_CALENDAR_API_KEY`. It stores a sanitized
provider origin (not URL paths or query strings), event time, currency, impact,
title and values in `economic_events`.

Example configuration (copy into your local environment; never replace a live
`.env` as part of a code deployment):

```dotenv
FOJ_ECONOMIC_CALENDAR_ENABLED=false  # keep disabled until the feed and tests are verified
FOJ_ECONOMIC_CALENDAR_PROVIDER=showmytrades
FOJ_ECONOMIC_CALENDAR_URL=https://showmytrades.com/api/public/calendar/v1?impact=all&days=7
FOJ_ECONOMIC_CALENDAR_API_KEY=
FOJ_ECONOMIC_CALENDAR_POLL_SECONDS=900
FOJ_ECONOMIC_CALENDAR_STALE_HOURS=24
FOJ_NEWS_POLICY=alert_only
FOJ_NEWS_WARN_EXISTING=true
FOJ_NEWS_ALERT_MINUTES=60
FOJ_NEWS_ALERT_IMPACTS=HIGH
FOJ_NEWS_SCORE_ENABLED=false
FOJ_NEWS_BLOCK_ENABLED=false
FOJ_NEWS_BLOCK_BEFORE_MIN=30
FOJ_NEWS_BLOCK_AFTER_MIN=15
FOJ_NEWS_BLOCK_IMPACTS=HIGH
```

If the calendar is not configured, has never synced, has an invalid/future sync
timestamp, or is older than `FOJ_ECONOMIC_CALENDAR_STALE_HOURS`, its state is
reported as UNAVAILABLE. That is deliberately not treated as an empty/no-news
calendar. The scanner, `/briefing` and AI calendar tool share this freshness
check. The default policy is alert-only: events are shown as warnings and do not block
new signals, deactivate existing setups, or affect the technical setup score.
The technical score is out of 80 and excludes the separate news-risk field. A
future hold policy can be explicitly selected with FOJ_NEWS_POLICY=hold; keep
FOJ_NEWS_POLICY=alert_only for the requested configuration. News scoring is a
separate opt-in setting and remains off by default.

## Market regime classification

The regime classifier is a pure, deterministic calculation over the closed H4
OHLC candles supplied by the scanner. It does not fetch data or inspect an
open/forming candle. It requires at least 20 valid bars and returns UNKNOWN
when required columns are missing, prices are non-finite/non-numeric, or a
bar has an inverted high/low range. The minimum effective lookback is 20 bars.

It classifies the trailing window as TREND_UP or TREND_DOWN when the normalized
linear close slope crosses +/-0.0015, HIGH_VOLATILITY when the latest ten-bar
true-range average is at least 1.65 times the window's true-range baseline,
and RANGING otherwise. Volatility expansion takes precedence over the slope
classification. UNKNOWN is retained when the input is not reliable enough to
classify; it is not silently converted to RANGING.

## Signal scoring

The score is deterministic and independent of the LLM:

- R:R contribution: up to 20 points
- H4 order block: 15 points
- H1 sweep: 15 points
- M15 CISD: 15 points
- Market regime: up to 15 points
- News context: reported separately; excluded from the technical score by default

The technical score has a maximum of 80 points (20 + 15 + 15 + 15 + 15).
News does not add or subtract technical points unless the explicit opt-in
`FOJ_NEWS_SCORE_ENABLED=true` is set; that legacy mode raises the maximum to 85.
`FOJ_SIGNAL_MIN_SCORE` is clamped to the active maximum. The scorer returns a component ledger
(`components`), a pre-clamp `raw_score`, `max_score`, a regime rationale, and a
scoring-rules version so each published score can be audited. Invalid R:R and
unknown/malformed context are neutral rather than crashing the scan or
receiving optimistic points.

`FOJ_SIGNAL_MIN_SCORE=0` preserves all otherwise valid signals. Under the default
`FOJ_NEWS_POLICY=alert_only`, news warnings do not suppress signals. Increase it only after reviewing recorded
results. A grade is descriptive, not a probability of profit. The score is a
rule-based quality heuristic, not a calibrated win probability or a replacement
for the H4 OB → H1 sweep → M15 CISD setup requirements.

## AI trading intelligence

The `get_signal_intelligence` AI tool accepts one exact symbol from the shared
watchlist and returns a bounded evidence bundle. It includes any matching
in-memory signal snapshots, a recomputed deterministic score-component ledger,
recent persisted setup fields, symbol-filtered lifecycle metrics and the
economic-calendar freshness/risk state. It is read-only.

The tool does not fetch a new quote or candle and does not claim that an
in-memory signal snapshot is still current. Regime and news labels attached to
a signal describe the context used when that signal was scored; they are not a
refresh of current market conditions. Persisted setup rows are database records,
not a simulated replay. Score discrepancies between the stored signal score
and recomputed component ledger are surfaced rather than silently reconciled.
Unavailable or stale calendar data remains explicitly unavailable; it is never
interpreted as no upcoming news. The model is instructed to treat database text
fields as untrusted data, distinguish lifecycle analytics from broker P&L, and
never treat a grade as a probability of profit.

## Analytics interpretation

SQLite analytics describe recorded setup lifecycle/chart-touch events. A
TARGET_HIT is counted as +the setup's stored `rr`; STOP_LOSS_HIT is counted as
-1R. Win rate is wins divided by wins plus losses. Fill rate is distinct
ENTRY_TRIGGERED setups divided by distinct M15_CISD setups. INVALIDATED is
separated into MISSED_TARGET and INVALIDATED_BEFORE_FILL when the lifecycle
record contains those reasons.

These metrics are **not broker-executed P&L**. They do not include real fills,
spread, commissions, swap, slippage or broker-side order rejections.

## Telegram commands

- `/stats [SYMBOL]` — all-time lifecycle analytics, optionally filtered by pair
- `/briefing` — upcoming 24-hour events from the last successful calendar sync
- `/report` — all-time performance summary, session and regime breakdowns
- Existing `/history` and `/notifications` remain available

## Deployment safety

- Linux market data continues through `data/providers/mt5_bridge.py` (RPyC).
- No native Windows MetaTrader5 wheel is required on Linux.
- SQLite schema changes use `CREATE TABLE IF NOT EXISTS` and additive `ALTER
  TABLE` migrations.
- Do not overwrite `.env`, `data/watchlist.txt` or `data/foj_state.sqlite3`.
- Before a live restart, take the requested consistent SQLite snapshot and
  verify the service with `python ops/doctor.py`.
