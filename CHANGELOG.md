\# Changelog



All notable changes to the FOJ Trading Bot project will be documented in this file.



The format is based on \[Keep a Changelog](https://keepachangelog.com/en/1.1.0/),

and this project adheres to \[Semantic Versioning](https://semver.org/spec/v2.0.0.html).




## [Unreleased] - 2026-12-12

### Added
- `/timezone` command: each chat chooses its own display timezone through a region -> city picker, a typed IANA name (`/timezone Europe/London`), or `/timezone status|clear`. It is registered in `main.py` as a command handler and listed in both the public and admin Telegram slash menus. Stored in `SetupStore` meta (`prefs:display_tz:<chat_id>`); lifecycle alerts are rendered per recipient at enqueue time. Stored timestamps and the AI assistant clock stay UTC/server time. (ADR-046)
- `tests/test_main_command_wiring.py`: proves `/timezone` is registered once, appears in the public and admin menus, and that every menu entry has a handler.
- `tests/test_make_dump.py`: proves `tools/make_dump.py` skips `.foj-*` backup folders and never leaks `.env`.
- `tests/test_h4_lookback_docs.py`: fails when the `H4_SWING_LOOKBACK` value quoted in `strategy/target.py` or `README.md` drifts from `strategy/config.py`.

### Changed
- `H4_SWING_LOOKBACK` is 8 (was 3) for the H4 fractal structure engine: regime, H4 range, equilibrium and target selection. H4 order-block spotting is unaffected (`H4_OB_LOOKBACKS = (3, 4)`, ADR-026). A pivot is confirmed `length // 2` bars after it forms, so confirmation now takes 4 H4 bars instead of 1; recorded backtests and engine fingerprints taken at 3 are not comparable. (ADR-045)
- `ALERT_DISPLAY_TZ` (`FOJ_ALERT_TZ`) now defaults to `Africa/Lagos` instead of `UTC`, matching `.env.example` and the VPS behaviour. It is the fallback for chats without a `/timezone` preference.
- `tools/make_dump.py` no longer walks `.foj-*` backup folders; the dump manifest reports how many were skipped.

### Fixed
- `strategy/target.py` and `README.md` said the H4 swing lookback was 3 while `strategy/config.py` sets 8. The earlier 2026-12-03 entry and ADR-034 describe the original value of 3 and are left as history; ADR-045 supersedes the value.
- `tools/make_dump.py` could dump stale copies of live modules from `.foj-*-backup-*` snapshots, so patches anchored on the dump could target a dead version.

---

## [Unreleased] - 2026-12-03

### Added
- FOJ lifecycle-driven per-symbol scan cadence: H4 every 4 hours, H1 hourly after OB discovery, and M15 every 15 minutes after a sweep. Failed scans retry after 60 seconds.
- Persistent two-tier OB tracking: the two newest unmitigated OBs per symbol stay HOT; older unmitigated OBs are archived COLD and promoted if mitigated. Older mitigated setups remain HOT until terminal.
- H4 swing-high/swing-low targets using the H4 structure lookback of 3, with confirmation-time gating shared by live scanning and backtesting.
- Shared causal timing helper that starts entry monitoring only after the CISD M15 candle has closed.
- Telegram admin/subscriber roles, time-limited subscription records, manual grant/revoke commands, audit log, and delivery-time entitlement checks.
- Admin-only service layer in `bot/services/`, MT5 timeframe diagnostic, and additional regression tests.
- Typed AI administrator tools for system status, subscription grants/revocations, customer listing, audit inspection and self-service alert controls. AI revocation requires a separate confirmation message; AI scans share the global scan lock.
- Clarified that durable Telegram outbox delivery uses bounded retries and can duplicate a message after an ambiguous network timeout; AI runtime errors no longer expose raw exception text to customers.

### Changed
- `FILTER_BAD_ARRAYS` remains centralized in `strategy/config.py`, defaults OFF, and the Telegram banner/status reflects the actual config.
- Removed redundant M15 swing-structure calculation from the live and backtest target paths.
- Preserved the existing package layout and introduced a service layer rather than moving dozens of files and breaking stable imports.
- Updated README and ADRs through ADR-044.

### Fixed
- Removed pre-confirmation entry fills that could be counted inside the CISD candle.
- Expired subscriptions are excluded from future alert fan-out; pending messages to expired/unsubscribed recipients are cancelled before delivery.
- Failed market-data scans no longer wait for a full 4-hour/1-hour/15-minute cadence before retrying.

### Notes
- Subscription granting is currently manual; a payment-provider webhook and per-customer watchlist isolation are not implemented.
- The live MT5 integration still requires a Windows host running a logged-in MetaTrader 5 terminal.

---

\## \[Unreleased] - 2026-11-19



\### ðŸš€ Added

\- \*\*Weekly Concentration Plotter\*\*: Added `tools/plot\_setups\_per\_day.py` to visualize setup distribution, detect dry spells, and validate forward-testing viability.

\- \*\*Configurable Portfolio Risk\*\*: Added `STARTING\_BALANCE`, `RISK\_MODE` ("FIXED" or "PERCENT"), `FIXED\_RISK\_AMOUNT`, and `RISK\_PERCENT` to `strategy/config.py` for flexible backtest simulation (e.g., flat $250 risk).

\- \*\*Target RR Guardrails\*\*: Added `MIN\_TARGET\_RR` and `MAX\_TARGET\_RR` to config to prevent untradeable structural targets (e.g., 300R) from skewing backtest results.

\- \*\*Live/Backtest Parity\*\*: Unified `FILTER\_BAD\_ARRAYS`, `REGIME\_MODE`, and `MIN\_OB\_PIPS` across `config.py`, `backtest\_all\_pairs.py`, `pipeline.py`, and `recent\_setup\_status.py` to ensure zero drift between live scanning and historical testing.



\### ðŸ› ï¸ Fixed

\- \*\*M15 OB Revisit Bug\*\*: Fixed a critical logic error where the OB candidate scan started at `i+1`, causing continuous markets to falsely flag the immediate next bar as a "revisit" and reject all valid Order Blocks. (Restored leave-then-revisit window).

\- \*\*IDM 1-Pip Stop Factory\*\*: Removed the arbitrary FVG-stop override and the `min/max(sweep\_extreme, entry\_price)` fallback in `inducement.py`. The Inducement model now strictly uses the locked sweep extreme Â± buffer, rejecting geometrically invalid entries instead of manufacturing 1-pip stops.

\- \*\*Look-Ahead Bias in Structure\*\*: Updated `LuxSwingPoint` to include `confirmed\_time`. Range and target selection now filter by `confirmed\_time` instead of `pivot\_time`, preventing the strategy from using future knowledge of a swing point.

\- \*\*Cache Forming-Bar Freeze\*\*: Modified `data/market\_data.py` to strip the forming candle \*before\* saving to Parquet. This prevents partial OHLC data from being cached and falsely flagged as "fresh," ensuring close-based rules only evaluate completed bars.

\- \*\*Missing Config Imports\*\*: Resolved `ImportError` for `MIN\_OB\_PIPS` and risk parameters in `backtest\_all\_pairs.py` and `pipeline.py`.



\### ðŸ—ï¸ Changed (Architecture \& Hygiene)

\- \*\*Entries Package Split\*\*: Refactored the monolithic `strategy/entries.py` into a modular package (`strategy/entries/`) with dedicated files: `base.py`, `order\_block.py`, `fvg.py`, `inducement.py`, and `selector.py`. This eliminated hidden cross-model dependencies and improved testability.

\- \*\*Project Layout Tidy\*\*: 

&#x20; - Moved historical trade logs to `reports/trades/` (tracked).

&#x20; - Moved backtest outputs to `reports/backtests/` (gitignored).

&#x20; - Renamed `foreign\_bot\_research` to `research/` and untracked the `market\_data/` CSV dumps to keep the repo lightweight.

&#x20; - Moved `make\_dump.py` into `tools/` and updated it to exclude runtime artifacts.

\- \*\*Dukascopy Symbol Mapping\*\*: Corrected the instrument map to resolve 38/38 symbols successfully, including proper concatenated index names (e.g., `I\_USATECH\_IDX\_USD`) and removal of the duplicate `GER30` alias.

\- \*\*Test Suite Expansion\*\*: Expanded `tests/test\_entries.py` and `tests/test\_h1\_sweep.py` to include strict regression guards for the OB revisit fix, the IDM sweep-extreme stop rule, and beyond-the-raid rejection logic. (Suite now passes at 55 tests).



\### ðŸ—‘ï¸ Removed

\- Removed hardcoded `min\_ob\_pips=5.0` from pipeline and diagnostic scripts in favor of the centralized `MIN\_OB\_PIPS = 0.0` config default.

\- Removed legacy, unused MT5-only stubs (quarantined to `\_attic/`).



\---



\## \[1.0.0] - Initial Baseline

\- Core multi-timeframe logic established (H4 POI â†’ H1 Sweep â†’ M15 CISD â†’ Entry).

\- Telegram bot scaffolding and SQLite state management (`setup\_store.py`) implemented.

\- Initial backtesting harness with multiprocessed Dukascopy data fetching.



## 2026-12-04 â€” Notification System V2 and Telegram UI
- Added persisted per-recipient subscriber records and cancellation of queued alerts when alerts are disabled.
- Added durable exponential retry scheduling (`next_attempt_at`), attempt timestamps, permanent/transient delivery classification, RetryAfter support, and queue health metadata.
- Made lifecycle persistence failures fail the scan so autoscan retries instead of advancing cadence after a failed database write.
- Prevented historical lifecycle events from being fanned out to subscribers who joined later; onboarding now sends a current active-setup snapshot.
- Added stable notification IDs, HTML-safe event templates, distinct missed-target/invalidation wording, and delivery health visibility.
- Added interactive grouped instrument navigation for `/instruments`, `/addpair`, `/removepair`, and `/scanpair`, with pagination, confirmation, per-user sessions, and watchlist-aware filtering.
- Redesigned `/start`, added alert toggles, registered Telegram slash-command suggestions, and configured the commands menu button.
- Added lifecycle persistence, retry/backoff, recipient-isolation, subscriber, and notification-render tests.


## 2026-12-04 â€” Strategy filter/configuration centralization

### Changed
- Centralized strategy timing constants, external-structure minimum lookback, reversal data sufficiency, CISD pivot classification, RB wick/body ratio, and the legacy FVG-stop lookback in `strategy/config.py`.
- Updated strategy modules and the ATR lookback diagnostic to consume those values rather than duplicate numeric defaults.
- Centralized the default HOT-OB selection limit used by setup identity selection.
- Exposed `min_ob_pips` as an explicit pipeline parameter with the central config value as its default, preserving live/backtest parity and allowing deliberate test/diagnostic overrides.
- Kept structural invariants (such as three-candle FVG geometry and strict price-side checks) in their implementation modules; these are algorithm definitions, not independent tunable filters.
- All defaults retain their previous values; this change is configuration centralization, not a strategy retune.


### Market regime acceptance hardening

- Added acceptance coverage for uptrend, downtrend, ranging and volatility-expansion regimes.
- Invalid, incomplete, non-finite or inverted OHLC inputs now resolve to UNKNOWN instead of raising or producing a misleading classification.
- Documented closed-candle input expectations and deterministic thresholds.

## AI Trading Intelligence acceptance patch

- Added a read-only `get_signal_intelligence` tool for symbol-specific evidence bundles.
- Exposes deterministic score component ledgers and flags stored/recomputed score mismatches.
- Joins scanner-held signal snapshots with bounded SQLite setup history, symbol lifecycle metrics and calendar freshness/risk context.
- Explicitly labels signal-time context, stale/unavailable sources, and the absence of a refreshed quote/candle; preserves the lifecycle-not-broker-P&L disclaimer.
- Adds acceptance tests for evidence composition, unavailable data, malformed context, score mismatch and non-finite persisted values.
