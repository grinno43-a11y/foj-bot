# Architecture Decision Records (ADR)

This document captures the strategic, architectural, and operational decisions made during the development of the FOJ Trading Bot. It follows the standard ADR format: **Context** (the problem), **Decision** (the solution), and **Consequences** (the trade-offs).

---

## Phase 1: Strategy & Core Logic

### ADR-001: Multi-Timeframe Pipeline Architecture
**Status:** Accepted | **Date:** 2026-11-15

**Context:** The strategy required a robust, rule-based approach to identify high-probability reversal setups without subjective discretion.

**Decision:** Implement a strict top-down pipeline: H4 Point of Interest (POI) → H1 Liquidity Sweep → M15 Change in State of Delivery (CISD) → M15 Entry (Order Block, FVG, or Inducement).

**Consequences:**
* *Positive:* Eliminates emotional trading; creates a highly testable, deterministic logic flow.
* *Negative:* Rigid structure may miss highly volatile, non-structural market moves.

### ADR-002: Fixing the "Dead Branch" (M15 OB Revisit Bug)
**Status:** Accepted | **Date:** 2026-11-18

**Context:** Backtesting revealed 0 M15 Order Block (OB) entries over 77 trades. The root cause was a logic error in the OB candidate scan: it started checking for "revisits" at `i+1` (the bar immediately after the OB). In continuous markets, the next bar naturally overlaps the OB, causing the algorithm to falsely reject every valid candidate.

**Decision:** Implement a "leave-then-revisit" window. The algorithm now requires price to fully clear the OB zone before checking if it returns.

**Consequences:**
* *Positive:* Revived the M15 OB model, which subsequently became the most profitable entry model (+54.7R).
* *Negative:* None. This was a pure bug fix restoring intended behavior.

### ADR-003: Unification of Stop Loss Rules (The "1-Pip Stop" Fix)
**Status:** Accepted | **Date:** 2026-11-19

**Context:** The Inducement (IDM) entry model used arbitrary overrides for its stop loss (nearest FVG or a `min/max` fallback). When an entry sat beyond the sweep extreme, the fallback manufactured an exactly 1-pip stop loss, accepting geometrically invalid trades.

**Decision:** Eliminate all stop loss overrides in the IDM model. The stop loss is now strictly the **locked sweep extreme ± buffer**, identical to the STANDARD model. Geometrically invalid entries are rejected.

**Consequences:**
* *Positive:* Aligns the stop loss with the core invalidation rule. Eliminates the 1-pip stop factory.
* *Negative:* Rejects some historical setups that previously resulted in massive outlier winners (e.g., a 33.9R trade). Accepted as a necessary trade-off for structural integrity.

### ADR-004: Execution Philosophy (No Breakeven Rule)
**Status:** Accepted | **Date:** 2026-11-19

**Context:** The backtester showed that 32.5% of losing trades reached +1R before stopping out. A common retail fix is to move the Stop Loss to Breakeven (BE) at +1R.

**Decision:** Explicitly reject the BE rule. The philosophy is "let winners run, cut losers short." The SL remains static at the structural invalidation point.

**Consequences:**
* *Positive:* Preserves the strategy's ability to capture massive 5R–25R runners without being stopped out by market noise.
* *Negative:* Accepts a lower win rate and deeper drawdowns in exchange for a higher Profit Factor and Expectancy.

---

## Phase 2: Architecture & Code Quality

### ADR-005: Modularization of Entry Models
**Status:** Accepted | **Date:** 2026-11-19

**Context:** `strategy/entries.py` was a monolithic module. The IDM model had a hidden, implicit dependency on the FVG logic to calculate its stop loss, obscuring the root cause of bugs.

**Decision:** Refactor into a dedicated package (`strategy/entries/`) with strict separation: `base.py`, `order_block.py`, `fvg.py`, `inducement.py`, and `selector.py`.

**Consequences:**
* *Positive:* Cross-model dependencies became immediately visible and were eliminated. Testability improved significantly.
* *Negative:* Required updating import paths across the codebase.

### ADR-006: Live/Backtest Parity via Centralized Configuration
**Status:** Accepted | **Date:** 2026-11-19

**Context:** The live scanner and the backtester had hardcoded, divergent defaults for critical filters (e.g., `filter_bad_arrays`, `min_ob_pips`). This meant it was possible to backtest a profitable configuration that the live bot would never trade.

**Decision:** Move all strategy parameters to a single source of truth: `strategy/config.py`. Both the live pipeline and the backtest harness must import their defaults from this module.

**Consequences:**
* *Positive:* Guarantees that forward testing measures the exact same logic as historical testing.
* *Negative:* Requires strict discipline to update `config.py` rather than hardcoding values in new scripts.

### ADR-007: Elimination of Look-Ahead Bias & Cache Freeze
**Status:** Accepted | **Date:** 2026-11-19

**Context:**
1. `LuxSwingPoint` only tracked `pivot_time`, but a pivot is only *knowable* at confirmation. Filtering by pivot time leaked future data.
2. The data provider returned the forming candle. If persisted to Parquet, the cache "freshness" check would pass, freezing partial OHLC data and causing "ghost signals."

**Decision:**
1. Add `confirmed_time` to `LuxSwingPoint` and filter structure by it.
2. Strip the forming bar *before* writing to Parquet.

**Consequences:**
* *Positive:* Eliminates structural look-ahead bias and ghost signals. Backtests now reflect reality.
* *Negative:* Slightly reduces available targets; touch-monitoring requires a small network request to fetch the live forming bar.

---

## Phase 3: Backtesting & Risk Management

### ADR-008: Configurable Portfolio Risk & Target Guardrails
**Status:** Accepted | **Date:** 2026-11-19

**Context:** The backtest hardcoded 1% compounding risk. Furthermore, the structural target finder sometimes selected targets with 300R+ RR, which are theoretically profitable but practically untradeable.

**Decision:**
1. Add `RISK_MODE` ("FIXED" or "PERCENT") and `FIXED_RISK_AMOUNT` to config.
2. Add `MIN_TARGET_RR` and `MAX_TARGET_RR` guardrails.

**Consequences:**
* *Positive:* Allows realistic simulation of fixed-dollar risk (e.g., $250/trade). Prevents untradeable targets from skewing expectancy.
* *Negative:* None. Purely additive flexibility.

### ADR-009: Forward Testing Viability (Concentration Check)
**Status:** Accepted | **Date:** 2026-11-19

**Context:** Before deploying live, we needed to know if setups were distributed evenly or clumped into a few volatile weeks. Clumped setups lead to long, psychologically difficult dry spells in live trading.

**Decision:** Create `tools/plot_setups_per_day.py` to aggregate trades by week, calculate the "active week percentage," and identify the longest dry spell.

**Consequences:**
* *Positive:* Proved the strategy yields ~8-10 setups/week with zero dead weeks (after warmup). Green-lit the strategy for live forward testing.
* *Negative:* None.

> **Note (2026-11-25):** the green-light conclusion above rests on a 119-day, 38-symbol window and is contradicted by later multi-year runs. See Open Items — this record has NOT been amended.

---

## Phase 4: Operations & Deployment

### ADR-010: Operational Model (Signal-Only Bot)
**Status:** Accepted | **Date:** 2026-11-19

**Context:** Building a fully automated execution engine (broker API integration, dynamic lot sizing, websocket fill monitoring) adds massive complexity and execution risk.

**Decision:** Deploy initially as a **Signal Bot**. The bot scans 24/7, tracks state via SQLite, and sends Telegram alerts for ENTRY_READY, HIT_TP, and HIT_SL. The user executes manually.

**Consequences:**
* *Positive:* Drastically reduces deployment risk. Allows the user to verify broker fills vs. chart touches before trusting an API.
* *Negative:* Requires manual intervention to place trades.

### ADR-011: Zero-Cost Infrastructure (GitHub Student Pack)
**Status:** Accepted | **Date:** 2026-11-19

**Context:** Running a 24/7 Python bot requires a VPS. Paid options (AWS, DigitalOcean) require a credit card and incur monthly costs. Free PaaS (Render, Railway) go to sleep after 15 minutes of inactivity.

**Decision:** Utilize the **GitHub Student Developer Pack** to claim $200 in DigitalOcean credits. Deploy a $6/mo Ubuntu Droplet, running the bot persistently via `tmux`.

**Consequences:**
* *Positive:* Provides 2+ years of professional-grade, 24/7 hosting for $0 out-of-pocket. No credit card required.
* *Negative:* Credits expire after 1 year; requires migration or payment eventually. Requires manual `tmux` management rather than automated `systemd` services.

---

## Phase 5: A/B Deployment & Conversational AI

### ADR-012: Two-Repo A/B Deployment
**Status:** Accepted | **Date:** 2026-11-22

**Context:** BoS beat fractal on risk-adjusted terms (MaxDD 5.85% vs 14.38%, Sharpe 1.96 vs 1.34), but 35 executed trades over 104 days is too small a sample to declare a winner. A live comparison on identical market data was required.

**Decision:** Two separate repositories (`foj-bot-fractal`, `foj-bot-bos`) on two VPS instances, with `H4_OB_ENGINE` hardcoded in each repo's `strategy/config.py`. The env-var override built earlier was rejected in favour of physical isolation. The startup banner is the verification gate.

**Consequences:**
* *Positive:* Zero ambiguity about which engine a box runs; an experimental change to one engine cannot break the other.
* *Negative:* Every shared fix must be applied twice. Drift is now manual discipline — it already failed once when the same config was pasted into both folders and BosBot printed `H4 OB ENGINE : fractal`.

### ADR-013: Conversational AI Layer (DashScope)
**Status:** Accepted | **Date:** 2026-11-22
> **Superseded by ADR-025 (2026-11-26).** BoS retired; one repo, one engine ("foj").

**Context:** The bot was command-only. The user wanted to speak naturally ("scan the indices for me") while keeping every slash command functional.

**Decision:** An LLM tool-calling layer that wraps existing Python functions rather than reimplementing strategy logic, housed in a `bot/ai/` package. Provider is Alibaba Cloud DashScope via the standard `openai` SDK pointed at the **workspace-scoped** compatible endpoint. Registered as a `MessageHandler` after all `CommandHandler`s; blocking SDK calls wrapped in `asyncio.to_thread`.

**Consequences:**
* *Positive:* One API key serves both bots (keys are account-scoped, not bot-scoped). Provider is swappable by changing `AI_BASE_URL` and `AI_MODEL` only.
* *Negative:* Prompt contents (strategy description, watchlist, metrics) are visible to the provider — never place credentials in AI context. The generic `dashscope.aliyuncs.com` endpoint returns 401 for a workspace key.

### ADR-014: Two-Tier AI Memory
**Status:** Accepted | **Date:** 2026-11-22

**Context:** The handler rebuilt a two-message array every turn, so the bot had no memory of prior turns. The user also wanted a nickname that survives restarts.

**Decision:** Two deliberately separate tiers. Short-term: rolling transcript in `state.AI_CHAT_HISTORY`, capped at 30 messages, RAM-only. Long-term: nickname and notes in the existing `SetupStore.meta` table under `ai:*:<chat_id>` keys — no schema migration. A nickname change clears the transcript and rebuilds the system prompt before the final reply. `/nickname` and `/memory` write and inspect storage without model involvement.

**Consequences:**
* *Positive:* Identity and preferences survive restarts; stored state is inspectable, which is what diagnosed the rename bug.
* *Negative:* A rename costs the last ~15 exchanges of context. Necessary — 15 turns of the bot using its old name out-vote a single system line.

### ADR-015: Deterministic Telegram Rendering
**Status:** Accepted | **Date:** 2026-11-22

**Context:** LLM output arrives as Markdown by habit. Sent as plain text the asterisks show literally; sent with `parse_mode="Markdown"` a single stray asterisk raises `Can't parse entities` and the message is lost. Prompt instructions alone did not hold on long answers.

**Decision:** Never trust model formatting. `bot/ai/format.py` converts Markdown to Telegram's supported HTML subset deterministically, chunks at 3800 characters while repairing `<pre>` blocks across chunk edges, and falls back to stripped plain text on any send failure. `bot/utils.safe_send` is deliberately left unchanged — the command handlers send plain-text signals through it and that path already works.

**Consequences:**
* *Positive:* Correct rendering regardless of model output; delivery never fails silently; long answers chunk instead of hitting the 4096 limit.
* *Negative:* Prompt-side formatting rules are now hints rather than guarantees, and the converter must be maintained against new Markdown constructs.

---

## Phase 6: Instrument Universe

### ADR-016: Symbol Resolution Split (LLM Semantics, Code Catalog)
**Status:** Proposed | **Date:** 2026-11-22

**Context:** The first design added a ~200-entry static alias table. The user challenged it. Two jobs had been conflated: nickname→concept ("ustec"→US Tech 100), which the LLM does well, and concept→attribute (`GER40`→`I_DEU_IDX_EUR`), which is unknowable without introspection. Earlier guessing at `I_USA_100`-style names caused every index to fail before any fetch was attempted.

**Decision:** The LLM supplies *search intent* via `search_instruments` and never outputs a backend attribute name. Code owns `CANONICAL_MAP`, an index of all ~1504 attributes built from `dir(instruments)`, a pure offline `resolve()`, and a ~30-entry alias set solely so slash commands work without an API call. Only attributes present in the catalog that also return live bars can be committed.

**Consequences:**
* *Positive:* Less code than the original design, better fuzzy/typo handling, and non-AI paths (`/addpair`, backtest, prewarm) keep identical semantics. Hallucinated symbols are structurally uncommittable.
* *Negative:* A genuinely new upstream non-FX instrument still needs a manual `CANONICAL_MAP` entry.

### ADR-017: Open Instrument Universe
**Status:** Proposed | **Date:** 2026-11-22

**Context:** The 38-symbol ceiling was not the watchlist — it was `resolve_symbol()`'s `len(s) != 6 or not s.isalpha()` rejection. Introspection confirmed 1504 available attributes, and the existing 28 FX pairs were already the complete 8-currency major/cross matrix.

**Decision:** Default watchlist reduced to 11 (7 majors + BTCUSD/ETHUSD + NAS100/SP500) as a starting point, not a limit. Any instrument is addable through one shared `data/watchlist_manager.py` used by both the slash commands and the AI. Addition is gated on a live probe, duplicate feeds are rejected, and state persists to `watchlist.txt` plus `symbol_overrides.json`.

**Consequences:**
* *Positive:* Universe 38→1504; dead feeds and duplicate feeds are refused at the door with a reason; default scan is faster.
* *Negative:* The watchlist is global per bot, not per user. Equity CFDs become reachable but violate the continuous-market assumptions in the H1/H4 state machines (see ADR-002).

### ADR-018: Price-Aware Instrument Tick Sizing
**Status:** Accepted (amended 2026-11-25; originally Proposed) | **Date:** 2026-11-22

**Context:** `_effective_pip_size()` returned `0.0001` for any unrecognised symbol. Adding BTCUSD at ~95,000 would demand a 0.0005 minimum stop and a 0.002 entry window, filtering out every signal silently — indistinguishable from "the engine found nothing."

**Decision:** Three-tier resolution: an explicit override table reproducing the existing 38-symbol baseline exactly, then the FX quote rule using the **last three characters** of a 6-letter pair (not a substring search), then a price-magnitude fallback. `run_pipeline` now fetches candles *before* resolving tick size so unlisted instruments are sized from real price.

**Consequences:**
* *Positive:* Arbitrary additions produce correctly-scaled risk maths; existing backtest baselines remain bit-identical.
* *Negative:* The magnitude fallback is a heuristic, not a broker tick specification. `tools/backtest_all_pairs.py` still carries its own copy of the old table and must be pointed at this function before backtesting new symbols.

> **Amended 2026-11-25:** the backtest pip-table divergence stated above is resolved. See Amendments.

---

## Phase 7: Entry Model Discipline

### ADR-019: Config-Driven Entry Model Enablement with Fall-Through
**Status:** Accepted | **Date:** 2026-11-25

**Context:** INDUCEMENT was the worst entry model in every parity run. Fractal 3.9y: 130 trades, −35.6R, PF 0.67. BoS 3.8y: 29 trades, −16.4R, PF 0.37. `M15_OB` was the only model green in both (+7.9R / +12.0R). Two candidate causes could not be separated from the logs: (a) `pivot_count > 2` counts ZigZag legs before the break, making it a choppiness/elapsed-time proxy rather than inducement detection; (b) the entry price is adversely selected — for a bull, IDM enters at the *lowest* pre-break low, which sits just above the raid extreme, so the limit only fills if price retraces nearly the entire move, i.e. when the setup is failing. 416 of 866 fractal signals (~48%) expired at TP without ever filling, consistent with entries placed too deep.

**Decision:** `ENABLED_ENTRY_MODELS` in `strategy/config.py`, default `("M15_OB",)`. The selector resolves it at **call time**, so live, backtest and diagnostics inherit one switch with no per-caller edits. When a CISD classifies INDUCEMENT but IDM is disabled, the selector **falls through** to the enabled OB/FVG search on that same CISD (option b) rather than rejecting the setup (option a). `MIN_TARGET_RR` raised to 3.0 in the same batch.

**Consequences:**
* *Positive:* one switch, no drift; setups whose only flaw was the IDM classification are recovered as OB entries; explicit `enabled_models=` preserved for unit tests and A/B diagnostics.
* *Negative:* executed trade count is **not** "previous minus IDM/FVG" — fall-through recovers setups and the portfolio cap/correlation filter re-selects. Combined with the RR floor and a shortened window, the effect of any single change cannot be attributed from one run.

### ADR-020: Retain the Trailing ZigZag for M15 CISD
**Status:** Accepted | **Date:** 2026-11-25

**Context:** questioned whether `ZigZagEngine(prd=5)` is adequate for M15 CISD detection, or whether it should be replaced by the `LuxFractalStructure` engine already used for M15 targets.

**Decision:** retain. The trailing window (`highs[i] == max(highs[i-4:i+1])`) is causal — knowable at the close of bar `i`. Snapshots are detached, so later same-side replacements cannot rewrite a range already consumed; `first`/`second` are locked at first detection and never revised. prd=5 ≈ 75 minutes is a defensible M15 micro-leg. The ordering gate (bull requires first=HIGH, second=LOW) returning `None` is **correct by design**: a new low after the sweep bar closed means the raid is still extending, and `_find_ultimate_sweep` responds by advancing to the next, deeper sweep event. Changing it to "keep scanning with a stale range" would be a regression.

**Consequences:**
* *Positive:* no baseline invalidation; the profitable model is untouched; the losing model is disabled rather than the detection engine re-engineered.
* *Negative:* M15 now knowingly runs two structure definitions — ZigZag(5) for the CISD range, Lux(4) for target swings. Accepted as a documented inconsistency, not fixed. `pivot_count > 2` remains a time proxy.

### ADR-021: Funnel Attribution — Sweep Failure vs CISD Failure
**Status:** Proposed — defect diagnosed, fix NOT yet applied | **Date:** 2026-11-25

**Context:** `_find_ultimate_sweep` returns `("no_sweep" if not saw_any_cisd else "no_cisd")`, but `saw_any_cisd` only flips True *after* a CISD is found. When sweeps exist and every CISD attempt fails — the common case — the label is `"no_sweep"` and the funnel increments `no_h1_sweep`. The fractal 3.9y run's `no_h1_sweep 2692` therefore conflates "no sweep ever formed" with "sweeps formed but no CISD validated", and `no_cisd 246` understates CISD attrition.

**Decision (pending):** track `saw_any_sweep` separately and return `"no_cisd"` when at least one sweep was observed but none produced a CISD.

**Consequences:**
* *Positive:* makes the CISD stage measurable; "is the ZigZag doing fine?" becomes answerable from data rather than opinion.
* *Negative:* until applied, any per-stage attrition read from the funnel is unreliable, and all historical funnel comparisons carry the same conflation.

---

## Phase 8: Data Resilience & Cache Discipline

### ADR-022: Provider Rate-Limit Circuit Breaker
**Status:** Accepted | **Date:** 2026-11-25

**Context:** Dukascopy sits behind AWS CloudFront. Every symbol and every timeframe returned an HTML `403 Request blocked` page — an IP-level edge block, not a symbol-mapping or code fault. The retry ladder was amplifying it: 4 outer attempts × `create_session(retries=7)` = up to **28 HTTP requests per logical fetch**, per symbol, per timeframe, across 4 workers, with only 14 seconds of total backoff against a block lasting minutes to hours.

**Decision:** detect 403/429/CloudFront markers and raise `DukascopyBlocked` immediately with no retry; latch a process-wide `_blocked` flag so no further requests are issued that run; reduce session retries 7→2 and outer attempts 4→3; longer backoff with jitter for genuine transient errors; truncate exception text, since CloudFront returns a full HTML page.

**Consequences:**
* *Positive:* a block aborts in seconds instead of prolonging itself; logs stay readable; the prewarm run correctly stopped 25 remaining fetches after the first block rather than hammering the edge.
* *Negative:* one blocked series aborts the rest of the run by design — partial results rather than a complete-but-throttled run. Recovery requires waiting 30–60 minutes.

### ADR-023: Offline Backtest Mode and Knowable-Range Clamping
**Status:** Accepted | **Date:** 2026-11-25

**Context:** two independent causes of perpetual re-fetching. (1) The backtester padded its window by +7 days at the **end**, so the requested end was always in the future; no cache can contain bars that do not exist yet, so `cmax >= e` was permanently false and every series top-upped on every run. (2) There was no cache-only path, so a historical backtest needed network even when all data was local.

**Decision:** clamp the effective end to the last **closed** bar (`_clamp_end`); remove the end pad (`fetch_end = end_dt`), since the worker filters to `end_dt` anyway; add `FOJ_OFFLINE=1`, which serves cache only, refuses forming-bar reads, and returns `latest_price = None`.

**Consequences:**
* *Positive:* historical backtests become zero-network and immune to edge blocks; the 24-minutes-per-symbol download disappears.
* *Negative:* offline is **backtest-only** — touch monitoring cannot function, deliberately. For windows where a series' cache begins inside the warmup pad, `cmin <= s` is false and the online path takes `needs_full_fetch`; offline is therefore *mandatory* for those runs, not an optimisation. Truncation is warned per series, never silent.

### ADR-024: Coverage Verdicts — Truncated Window vs Thin Warmup Pad
**Status:** Accepted | **Date:** 2026-11-25

**Context:** the first version of the coverage check compared cache start against `start − 7 days` and labelled any shortfall `SHORT-START`. It flagged 14 of 44 series and nearly prevented a valid backtest. The real gaps were 20–22h (AUDUSD/NZDUSD) and 44–47h (NAS100/SP500) **inside the pad**, leaving ~31–37 H4 warmup bars against the 9 the fractal scanner requires. Every tested bar was present.

**Decision:** three-way verdict — `SHORT-START` only when the cache begins after the tested window opens; `WARMUP-SHORT` when it begins inside the pad but before the window; `COVERS` otherwise. Report first bar, bar count, pad gap, and available warmup bars so sufficiency can be verified directly rather than asserted.

**Consequences:**
* *Positive:* blocking verdicts mean actual truncation; benign shortfalls are listed with evidence.
* *Negative:* D1 warmup can be as thin as 6 bars, which makes `ExternalStructure(length=6)` emit no swings. Harmless in the current configuration because `REGIME_MODE="none"` means `reversal_ctx` is computed but never gates a signal — a coupling that must be re-checked if the regime filter is ever enabled.

---

## Amendments

### ADR-018 amendment (2026-11-25) — Status: Proposed → Accepted

The stated negative consequence — "`tools/backtest_all_pairs.py` still carries its own copy of the old table and must be pointed at this function" — is **resolved**. The backtester now imports `_effective_pip_size` from `strategy.pipeline`, so live and backtest resolve tick size from one function.

**Correction, not drift:** the old local table returned `0.0001` for `BTCUSD` (no "JPY" substring, absent from its short lists), giving a ~0.0001 SL buffer on a ~95,000 instrument. The shared resolver returns `1.0`. Crypto and index SL buffers therefore change relative to pre-amendment baselines. This is a fix; earlier crypto/index results are not directly comparable.

---

## Open Items (as of 2026-11-25)

1. **ADR-021 counter fix not applied.** Funnel attrition at the CISD stage remains unmeasurable.
2. **`tools/prewarm_cache.py` is still a block-generator.** Hardcoded `2016-10-24 → 2026-11-07` across all symbols with no throttle or coverage-skip. GBPUSD M15 alone requested **3666 batches** and triggered the CloudFront block. Needs CLI dates, per-symbol targeting, coverage-skip and a request throttle.
3. **Test suite count confirmed.** 86 passing verified before the BoS retirement; 74 passing after (ADR-025). No longer an open item.
4. **`ENABLED_ENTRY_MODELS=("M15_OB",)` and `MIN_TARGET_RR=3.0` are unmeasured.** First run under the new config is in flight; no result recorded here yet.
5. **ADR-016 and ADR-017 are still marked `Proposed`** although both are implemented and running — recent runs resolved 11/11 symbols through the catalog and watchlist manager. Promotion to `Accepted` is a documentation decision, deliberately left open.
6. **ADR-009's green-light conclusion is superseded.** It rests on the 119-day, 38-symbol window. The 3.9-year runs show PF 0.88 (fractal, −86.1%, MaxDD 110.41%) and PF 0.91 (BoS, −13.6%, MaxDD 61.51%). The original text is preserved unamended pending a decision.

---

## Phase 9: Single-Engine Consolidation

### ADR-025: BoS Retirement and Single-Engine Rename
**Status:** Accepted | **Date:** 2026-11-26

**Context:** ADR-012's two-repo A/B existed to separate fractal from BoS on
identical market data. The multi-year runs did not support keeping both.
BoS rr3 produced 35 executed trades; its apparent ex-crypto robustness
(+2.0R) was one NZDUSD fill worth +14.4R — remove that single winner and the
ex-crypto book is −12.4R. Fractal's edge concentrated in crypto (+51.0R
crypto vs −14.8R ex-crypto). Neither engine demonstrated a diversified edge,
so BoS was not a proven alternative being discarded; it was a sample too
small to answer the question it was built to answer. Meanwhile the two-repo
discipline had already failed once: a stale dump, an overwritten liquidity
module, six failing tests, and recovery via a git snapshot.

**Decision:** retire BoS. `OB_ENGINES = ("foj",)`. The surviving engine is
renamed from "fractal" to "foj" — the strategy's own name — because a label
that existed only to contrast with BoS is now misleading. `fractal`, `a`,
`legacy`, `original` and `h4poiscanner` remain as ALIASES so a stale config
or `--ob-engine fractal` resolves instead of crashing. Retired names raise
explicitly; a silent fallback is how the earlier drift went unnoticed.
`BOT_LABEL` becomes "FOJBot" and no longer branches on the engine.
`BOS_LOOKBACK_PAD` / `BOS_ALT_LOOKBACK_PAD` are removed from config.
`strategy/order_blocks_bos.py`, `tests/test_order_blocks_bos.py` and
`tools/sync_to_bos.py` were quarantined to `_attic/`, then deleted along with
the attic itself. The local `trading-bot-bos` working copy was deleted after
its backtest artefacts were archived.

**Verification (behaviour-neutral refactor):**
* Suite 86 → 74 passing, both confirmed by runs.
* OB-set fingerprints identical before and after via
  `tools/engine_fingerprint.py`: EURUSD `b4c8cab357c81b43` (29 zones),
  GBPUSD `73f5cb96252f880a` (31 zones). Spotting behaviour unchanged.
* Watchlist 32, `FILTER_BAD_ARRAYS=True`, `MIN_TARGET_RR=3.0` preserved.
* `--ob-engine` narrowed to `{foj}` in backtest, ob_debug and
  recent_setup_status without per-tool edits.

**Evidence preserved:** `reports/backtests/` is gitignored, so the BoS runs
were never in git history and would have been destroyed with the folder.
They are archived under `reports/archive/bos/` (tracked), commit `b02e900`,
pushed to origin. The claims above are re-checkable from those CSVs.

**Recovering the retired code:** `strategy/order_blocks_bos.py` is in this
repo's history — `git show de8213b:strategy/order_blocks_bos.py`.
`tests/test_order_blocks_bos.py` and `tools/sync_to_bos.py` were never
committed; their source survives only in `reports/full_code_dump.txt`
snapshots. The GitHub remote `foj-bot-bos` was left in place as a secondary
archive.

**Consequences:**
* *Positive:* one repo, one engine, no sync step, no drift surface. The
  startup banner and CLI choices cannot disagree with the registry.
* *Negative:* BoS is no longer runnable without a deliberate restore. Its
  experiment is closed rather than paused.
* *Open:* `H4_SWING_LOOKBACK` still drives BOTH the OB spotting window and
  the Lux structure window. Splitting them is the next batch; until then
  any lookback experiment also moves the H4 range, equilibrium, array
  filter and target bounds.

### ADR-026: Multi-Lookback OB Spotting with Shortest-Wins Dedupe
**Status:** Accepted | **Date:** 2026-11-26

**Context:** ADR-025 left the OB spotting window coupled to
H4_SWING_LOOKBACK, so any lookback experiment also moved the H4 range,
equilibrium, array filter and target bounds. We also wanted to test whether
a shorter fractal window (3) surfaces zones the 4-bar window misses, without
double-counting zones both windows find.

**Decision:** Add config.H4_OB_LOOKBACKS = (3, 4). H4POIScanner scans each
lookback, tags every zone with source_lookback, and merges them. The SHORTEST
lookback is canonical: all its zones are kept; a longer lookback's zone is
dropped only if it overlaps a kept canonical zone. Overlap = same direction +
price-zone intersection + overlapping active lifecycle
(confirmation -> invalidation, or end of data). H4_SWING_LOOKBACK is now used
by LuxFractalStructure only.

**Consequences:**
* *Positive:* OB spotting is decoupled from structure; lookback experiments no
  longer move range/equilibrium/array/target logic. Cross-lookback duplicates
  collapse to one zone, so funnel counts stay honest.
* *Negative:* Len-3 canonical means the merged set is NOT a superset of the
  old len-4 baseline; historical len-4 results are reproduced only with
  H4_OB_LOOKBACKS = (4,). Fingerprints moved on acceptance — expected and
  recorded as the new baseline.
* *Open:* whether 3+4 beats 4-only on the multi-year runs is unmeasured; this
  ADR records the mechanism, not a performance verdict.

### ADR-027: JForex as an Import-Only Data Path
**Status:** Accepted | **Date:** 2026-11-28

**Context:** The CloudFront WAF blocks the HTTP feed and the S3 bucket
returns AccessDenied for external accounts (Dukascopy support deflected to
Amazon). JForex connects over a different transport and a demo login works.

**Decision:** JForex is an IMPORT path, not a DataProvider. It is Java and
cannot serve the Python bot at runtime. A version-controlled Java strategy
(`tools/jforex/ExportBars.java`) writes BID bars as CSV with `time_ms` =
UTC epoch millis from `IBar.getTime()`, removing timezone ambiguity.
`tools/ingest_jforex.py` normalises and writes the existing
`data/cache/dukascopy_{SYM}_{TF}.parquet` format.

**Consequences:**
* No strategy, provider or market_data changes. Fingerprints unchanged.
* Ingest is report-only by default and verifies OHLC against the existing
  cache on overlapping timestamps before it will overwrite.
* Live scanning still needs a separate provider; JForex does not supply it.

---

## Phase 10: MT5 Consolidation & Naming Hygiene

### ADR-028: MT5 as the Sole Data Provider; Cache Retirement
**Status:** Accepted | **Date:** 2026-12-01
**Context:** Every historical data path failed: the Dukascopy HTTP feed is
blocked by a CloudFront WAF, the S3 bucket returns AccessDenied for external
accounts, JForex is Java and cannot serve the Python runtime, and the
TwelveData free tier cannot cover the watchlist. The MT5 terminal, however,
serves full history via `copy_rates_range`.
**Decision:** MT5 is now the ONLY provider. `data/market_data.py` is pure
online: no parquet cache (read or write), no top-up logic, no offline mode,
no coverage decisions. `FOJ_OFFLINE` is ignored; `offline_mode()` returns
False. Empty first responses are retried, because MT5 often returns nothing
on the first request for a symbol/timeframe until the terminal syncs it.
`dukascopy_provider.py`, `twelvedata_provider.py` and all prewarm / WAF / S3
tooling were deleted. `DATA_PROVIDER` defaults to `mt5`.
**Consequences:**
* *Positive:* one provider, one code path for live and backtest; no cache
  staleness, no mixed-vintage parquet, no edge-block retry amplification.
* *Negative:* every backtest re-fetches from the terminal; requires a running,
  logged-in MT5 terminal on Windows. Chart/report tools fetch live instead of
  reading parquet.
* *Open:* the MT5 server-time offset is still unverified. Bar epochs are
  treated as naive UTC; if the broker clock is not UTC, every H4 boundary is
  shifted. Verify with `tools/probe_mt5_history.py` before trusting
  cross-broker comparisons.

### ADR-029: Fractal Structure Rename (Lux -> Fractal)
**Status:** Accepted | **Date:** 2026-12-02
**Context:** `LuxFractalStructure` / `LuxSwingPoint` in `lux_structure.py`
carried an informal "Lux" label that described nothing about the algorithm.
**Decision:** Renamed to `FractalStructure` / `FractalSwingPoint` in
`strategy/fractal_structure.py`; `lux_structure.py` deleted. The spotting
arithmetic is byte-identical — only identifiers changed — so H4 regime, H4
range, equilibrium, the array filter and target bounds are unaffected.
Backward-compat aliases (`LuxFractalStructure = FractalStructure`) remain in
`fractal_structure.py` so a stale reference resolves instead of crashing.
**Consequences:**
* *Positive:* the name describes the mechanism (Williams-fractal swing breaks).
* *Negative:* the rename must be applied to every importer AND every call site
  in one pass. A partial rename (import fixed, `LuxFractalStructure(` call
  sites left) is a runtime `NameError` that `py_compile` cannot catch — an
  import-smoke-test is the only reliable gate. Historical ADR text mentioning
  `LuxFractalStructure` is preserved unamended.

### ADR-030: Setup-Expiry Consolidation (Two Qualifiers Remain)
**Status:** Accepted | **Date:** 2026-12-01
**Context:** Four mechanisms could end a pending setup: time expiry
(`MAX_ENTRY_WAIT_DAYS`), H4 invalidation, miss (TP reached before fill), and
supersession (`SUPERSEDED`, driven by `invalidation_origin_ob`).
**Decision:** Time expiry and supersession are REMOVED. A pending order now
waits indefinitely and dies only by (a) H4 close-only invalidation or (b) the
target being hit before the entry fills (a miss). `MAX_ENTRY_WAIT_DAYS`,
`SetupState.EXPIRED`, `SetupState.SUPERSEDED` and `invalidation_origin_ob`
were deleted from config, `setup_identity.py`, the notifier and the replay
tooling.
**Consequences:**
* *Positive:* simpler lifecycle; no silent time-decay dropping structurally
  valid setups; no newer-OB replacement logic.
* *Negative:* a setup can sit unfilled indefinitely. Miss-rate and death-rate
  are the only pending-outcome metrics now.

### ADR-031: MT5-Backed Symbol Catalog & Empty-by-Default Watchlist
**Status:** Accepted | **Date:** 2026-12-02
**Context:** `symbol_catalog.py` was built on `dukascopy_python` package
introspection (~1504 `I_*` attributes). With Dukascopy retired that universe
no longer exists, and `/addpair`, `/instruments` and the AI instrument tools
would silently resolve nothing.
**Decision:** `symbol_catalog.py` rebuilt on `mt5.symbols_get()` — the universe
is whatever the logged-in terminal lists (tradeable symbols only). `instrument`
now means the BROKER SYMBOL NAME (e.g. `USATECH.IDX`); a canonical map plus
`mt5_provider._ALIASES` translate short names (`NAS100`). Separately, the
watchlist is now EMPTY BY DEFAULT: the old
`return symbols or list(_DEFAULT_SYMBOLS)` fallback is gone, so a cleared
watchlist stays cleared across restarts. `data/watchlist.txt` is the persisted
source of truth and `cfg.ALL_PAIRS` is mutated in place, never rebound. The
backtester gained an interactive A/B/C/D symbol-group menu plus `--group` /
`--symbols` overrides.
**Consequences:**
* *Positive:* the catalog reflects the real broker; no dead-package dependency;
  empty is a reachable, stable watchlist state.
* *Negative:* resolution needs the terminal reachable; non-FX canonical names
  still rely on the hand-maintained alias table.


### ADR-032: Signal-Native Reporting Names and Ledger
**Status:** Accepted | **Date:** 2026-12-03
**Context:** `plot_setups_per_day.py` buckets WEEKLY and plots signal
frequency, not daily counts and not money. Separately, a P&L-style report
built from `trades.csv` misrepresents a signal bot: that file holds only
what the portfolio simulation TOOK (correlation block + concurrency cap),
and omits every signal that never filled.
**Decision:** Rename to `tools/signal_cadence.py`. Add
`tools/signal_ledger.py`, which reads `signals.csv` and reports outcomes in
R: WIN (+RR), LOSS (-1R), MISS (target before fill, 0R), DEAD (H4
invalidation, 0R), OPEN. Currency is opt-in via `--risk` and labelled
hypothetical. Both views are shown: ALL SIGNALS and PORTFOLIO-TAKEN.
**Consequences:**
* *Positive:* names describe what the tools do; the ledger matches what the
  bot actually emits, including the alerts that produced no trade.
* *Negative:* ADR-009 and CHANGELOG still cite the old filename; preserved
  as history, superseded by this record.

---

## Phase 11: FOJ Signal Service & Lifecycle Cadence

### ADR-033: FOJ as a Subscription-Based Signal Service
**Status:** Accepted | **Date:** 2026-12-03

**Context:** The product direction is a private signal-and-alert service, not an
automated execution system. Customers should receive access through Telegram
without receiving source code or broker credentials.

**Decision:** Keep the strategy and runtime on the operator-controlled host.
Telegram numeric user IDs are assigned one of three roles: admin, active
subscriber, or no access. Admin IDs are configured through
`TELEGRAM_ADMIN_IDS`; admins can grant and revoke time-limited customer access
with `/grant` and `/revoke`. Subscribers use the bot privately and can opt into
signal notifications with `/alerts on`. Expired subscriptions are filtered
before new notifications are queued and again immediately before outbox
delivery. Admin actions are written to a local audit table.

**Consequences:**
* *Positive:* customers do not receive the application source; commands, AI
  tools and alert delivery share the same entitlement checks.
* *Negative:* grants are manual in this version. No payment gateway, recurring
  billing webhook, customer portal or per-customer watchlist isolation is
  implemented. All subscribers receive the same shared signal universe.
* *Open:* payment-webhook integration and tenant-specific configuration are
  future product work, not assumed to exist in this release.

### ADR-034: H4 Swing-Structure Targets
**Status:** Accepted (lookback value superseded by ADR-045) | **Date:** 2026-12-03

**Context:** The previous target selector used M15 swing structure, which did
not match the chosen H4 target timeframe for FOJ.

**Decision:** Calculate target structure from `FractalStructure` on H4 using
`H4_SWING_LOOKBACK = 3`. A bullish signal targets the highest eligible
confirmed H4 swing high above entry (`HH`/`LH`); a bearish signal targets the
lowest eligible confirmed H4 swing low below entry (`LL`/`HL`). A swing is
eligible only when its `confirmed_time` is strictly before the CISD bar open.
Live scanning and the backtester call the same selector.

**Consequences:**
* *Positive:* targets use H4 structure and do not use a pivot before it was
  confirmed. The redundant M15 swing-structure pass is removed.
* *Negative:* a distant structural extreme can produce a large RR. Existing
  signal-quality `MIN_TARGET_RR` / `MAX_TARGET_RR` checks remain; no account
  sizing or portfolio risk controls are introduced into the live signal bot.

### ADR-035: Causal Post-CISD Entry Monitoring
**Status:** Accepted | **Date:** 2026-12-03

**Context:** Both live lifecycle monitoring and the historical simulator began
checking fills from the CISD candle's open. A touch earlier in that candle
could be counted even though CISD could only be confirmed at the candle close.

**Decision:** Add shared `strategy.timing` helpers. The CISD candle is treated
as confirmed at its open time plus 15 minutes. Entry fill, pending-target miss,
and subsequent trade-outcome monitoring begin at the first M15 bar whose open
is at or after that close. Both live and backtest use the same helper.

**Consequences:**
* *Positive:* removes the impossible pre-confirmation fill and keeps live/
  backtest event timing aligned.
* *Negative:* some entries previously counted on the CISD candle are now
  correctly excluded; prior result files using the old convention are not
  perfectly comparable.

### ADR-036: Two-OB Hot Memory and Cold Archive
**Status:** Accepted | **Date:** 2026-12-03

**Context:** Running the complete H1/M15 state machine across every historical
unmitigated OB on every scan is unnecessary. However, older zones must not be
forgotten because a later H4 mitigation may make one relevant again.

**Decision:** For each symbol, the two newest non-invalidated OBs across both
directions are HOT. Older still-unmitigated OBs are persisted in SQLite as
COLD and skip repeated H1/M15 processing. They remain visible to H4 discovery
and can be promoted when H4 reports mitigation. Any already-mitigated OB is
kept HOT until its lifecycle is terminal, even when it is older than the
newest two. Add `tracking_tier` to the setup table with an in-place migration.

**Consequences:**
* *Positive:* only two current unmitigated candidates receive immediate
  monitoring, while older unmitigated history is retained without repeated
  lower-timeframe work. Advanced setups are not abandoned mid-lifecycle.
* *Negative:* the HOT set can exceed two when older OBs have already been
  mitigated and still need sweep/CISD/entry monitoring. The limit applies to
  the current unmitigated candidates, not to unfinished active signals.

### ADR-037: Per-Symbol Lifecycle-Driven Scan Cadence
**Status:** Accepted | **Date:** 2026-12-03

**Context:** One global fixed scan interval wastes requests while a symbol is
waiting for H4 discovery and is too slow once an H1 sweep has opened the M15
confirmation stage.

**Decision:** Replace the global interval with a per-symbol staged scheduler:
H4 discovery every 4 hours until a qualifying OB is active; H4+H1 checks every
hour while waiting for mitigation and sweep; H4+H1+M15 checks every 15 minutes
after an H1 sweep until the signal lifecycle becomes terminal. A failed fetch
is retried after 60 seconds rather than waiting for the normal stage interval.

**Consequences:**
* *Positive:* data requests follow the setup's current lifecycle stage and
  the scanner moves to M15 as soon as the sweep is persisted.
* *Negative:* cadence state is in memory and resets conservatively on process
  restart; current setup states remain persisted in SQLite. The background
  scheduler still requires `FOJ_AUTO_SCAN=true` and at least one valid alert
  destination.

### ADR-038: Admin/Subscriber Access Control and Audit
**Status:** Accepted | **Date:** 2026-12-03

**Context:** A Telegram bot exposed to paying customers cannot rely on the AI
prompt to protect administrative commands or shared configuration.

**Decision:** Authorise by Telegram numeric user ID, not username. Guard slash
commands, callback actions, AI tool exposure and the tool execution service.
Admin-only operations include shared-watchlist mutation and subscription
administration. Subscriber operations require active entitlement and private
chat use. Admin grant/revoke/watchlist actions are written to an audit table
and `/audit` displays recent records. The `.env` file is never overwritten by
project update scripts.

**Consequences:**
* *Positive:* subscribers cannot modify shared settings by bypassing the AI
  or invoking a slash command directly; expired users stop receiving pending
  and new alerts.
* *Negative:* the system remains a single shared deployment. A separate
  database/schema or tenant key is required before offering independent
  watchlists, alert preferences or strategy configurations per customer.

### ADR-039: Incremental Service-Layer Structure
**Status:** Accepted | **Date:** 2026-12-03

**Context:** The repository already has useful `strategy/`, `data/`, `bot/`,
`tools/` and `tests/` boundaries. A wholesale move of dozens of modules would
create import churn without improving those boundaries.

**Decision:** Preserve established package paths and add `bot/services/` for
cross-cutting application orchestration such as access control and staged
cadence. Strategy decisions remain in `strategy/`; market-data and storage
adapters remain in `data/`; Telegram handlers remain in `bot/`; operational
scripts remain in `tools/`. The AI may call approved services but does not
implement strategy logic or bypass permission checks.

**Consequences:**
* *Positive:* clearer boundaries with low migration risk and no mass rename.
  Existing imports, database files and deployment commands remain compatible.
* *Negative:* legacy package names and some historical FOJ filenames remain
  for backward compatibility. A larger package split should only happen when
  it removes real coupling, with tests and migration shims.

### ADR-040: MT5 Bar Timestamps are UTC
**Status:** Accepted | **Date:** 2026-12-03

**Context:** ADR-028 left the MT5 timestamp offset unresolved and the provider
comment implied a possible broker-server offset correction. MetaQuotes'
Python API documentation states that bar times received from the terminal
are UTC; the broker's displayed server clock should not be added to the
returned epoch timestamps.

**Decision:** Keep `pd.to_datetime(epoch_seconds, unit="s")` as naive UTC and
apply no server-clock offset. Add `tools/verify_mt5_timeframes.py` to print
recent H4/H1/M15 opens as UTC for inspection. Broker-specific session candle
boundaries are observed from the actual feed; do not shift raw epochs.

**Consequences:**
* *Positive:* raw MT5 bars use one consistent UTC convention across
  timeframes; no guessed offset can corrupt recorded data.
* *Negative:* the actual broker's H4 session anchoring still needs to be
  inspected on the logged-in terminal with the diagnostic script.

### ADR-041: Array Filter as a Single Central Configuration Switch
**Status:** Accepted | **Date:** 2026-12-03

**Context:** The startup UI reported the Array Filter as OFF while
`FILTER_BAD_ARRAYS` in `strategy/config.py` was ON. The displayed status and
executed pipeline therefore disagreed.

**Decision:** Keep `FILTER_BAD_ARRAYS` defined centrally in
`strategy/config.py`, default it to `False` for this FOJ configuration,
and render UI/status directly from that value. The backtester continues to
use the same config default and can explicitly override it for experiments.

**Consequences:**
* *Positive:* UI and execution configuration cannot silently diverge.
* *Negative:* changing the switch affects subsequent scans and backtests;
  it does not rewrite historical result files.


### ADR-042: Typed AI Admin Task Tools and Confirmation Boundaries
**Status:** Accepted | **Date:** 2026-12-03

**Context:** The conversational assistant could scan and manage instruments, but
important operator tasks such as inspecting runtime state, managing customer
entitlements and reviewing audit events were available only through slash
commands or not surfaced as typed tools. Also, an AI-triggered scan could be
queued repeatedly without taking the shared scan lock.

**Decision:** Expose explicit typed tools for system status, customer grant /
revoke, customer listing, recent admin audit, and the current chat's alert
subscription. Admin-only tools are hidden from subscriber tool schemas and
independently rejected by the Python executor. Revocation requested through
AI requires a matching confirmation from a separate Telegram message within
a short expiry window. AI-triggered scans acquire the same global scan lock
as command-triggered scans. Tool visibility is convenience; the executor is
the permission boundary.

**Consequences:**
* *Positive:* common operator tasks can be performed conversationally with
  results grounded in database or runtime state; concurrent scans are blocked.
* *Negative:* the assistant can perform only operations represented by
  registered tools. Arbitrary host administration, payment processing and
  unregistered configuration changes are deliberately not executable.

### ADR-043: Scan Cadence Continues Through Signal Resolution
**Status:** Accepted | **Date:** 2026-12-03

**Context:** The M15 stage begins after an H1 sweep and is needed to confirm
CISD. Stopping immediately after CISD would prevent the lifecycle from
observing entry trigger, halfway-to-target and final TP / SL events.

**Decision:** Keep the per-symbol cadence at 15 minutes after H1 sweep, not
only until CISD. Continue H4+H1+M15 lifecycle evaluation until the setup
reaches a terminal state (target hit, stop hit or invalidation).

**Consequences:**
* *Positive:* all downstream lifecycle alerts remain observable.
* *Negative:* symbols with open signal lifecycles continue consuming M15 data
  requests until terminal resolution.


### ADR-044: Telegram Outbox Delivery Semantics
**Status:** Accepted | **Date:** 2026-12-03

**Context:** The durable notification outbox retries failed Telegram sends and
dead-letters after a bounded number of attempts. Telegram/network timeouts can
be ambiguous: Telegram may have accepted a message even when the client did
not receive the success response.

**Decision:** Describe delivery as durable, bounded-retry delivery, not
exactly-once or at-most-once. Preserve the outbox event identity and retry
failed/ambiguous sends up to the configured limit. A duplicate is possible
after an ambiguous timeout; notification bodies include the stable setup ID
so users can recognise repeated events.

**Consequences:**
* *Positive:* transient delivery failures are retried and persistent failures
  become visible in the outbox.
* *Negative:* the system cannot guarantee exactly-once Telegram delivery.
  Operational monitoring should distinguish sent, pending and dead-lettered
  events.

### ADR-045: H4 Structure Lookback is 8
**Status:** Accepted | **Date:** 2026-12-12

**Context:** ADR-034 selects targets from `FractalStructure` on H4 and named
`H4_SWING_LOOKBACK = 3`. Since ADR-026 that constant drives only the fractal
structure engine (regime, H4 range, equilibrium, array filter, target
bounds); H4 OB spotting uses `H4_OB_LOOKBACKS = (3, 4)`. `strategy/config.py`
now sets the value to 8, while the README, ADR-034 and the
`find_target_liquidity` docstring still said 3.

**Decision:** `H4_SWING_LOOKBACK = 8` in `strategy/config.py` is the single
source of truth. Live scanning, the backtester and the target selector all
read it, so there is no live/backtest drift. `H4_OB_LOOKBACKS` is unchanged.
Confirmation-time gating from ADR-034 is unchanged. Prose that quotes the
number (README, the target docstring) is checked against config by
`tests/test_h4_lookback_docs.py`.

**Consequences:**
* *Positive:* code, tests and documentation agree on one value, and a future
  change to it fails a test instead of leaving stale prose.
* *Negative:* the engine confirms a pivot `length // 2` bars after it forms,
  so confirmation moves from 1 H4 bar (4 hours) at 3 to 4 H4 bars (16 hours)
  at 8. Range, regime and target points built from confirmed structure become
  available later. Backtest results and engine fingerprints recorded at 3 are
  not comparable and must be regenerated.
* *Open:* the backtest evidence for choosing 8 over 3 is not recorded in the
  repository. [Fill in: comparison run, date range and headline metrics.]

### ADR-046: Per-Chat Display Timezone
**Status:** Accepted | **Date:** 2026-12-12

**Context:** Alerts were rendered in one server-wide zone
(`ALERT_DISPLAY_TZ`), which is wrong for subscribers in other regions.
Storage, the scanner and the outbox must stay UTC.

**Decision:** Each chat may store a validated IANA zone in `SetupStore` meta
as `prefs:display_tz:<chat_id>`; an empty value means "use the server
default". `bot.notifier.display_zone_for(store, chat_id)` resolves the chat
preference and falls back to `ALERT_DISPLAY_TZ` (`FOJ_ALERT_TZ`, default
`Africa/Lagos`). `lifecycle._emit` renders each recipient's alert in that
recipient's zone when it enqueues the notification. `/timezone` (subscriber
access) offers a region -> city picker, a typed IANA name, `status` and
`clear`; a typed entry is consumed only in a private chat, before the AI text
handler. `main.py` registers the command handler and lists the command in the
public and admin slash menus. Stored timestamps and the AI assistant clock are
unchanged (UTC/server time).

**Consequences:**
* *Positive:* per-recipient rendering with no schema migration and no change
  to stored data.
* *Negative:* alerts already queued keep the formatting they were enqueued
  with. History, notification-history and stats views still format with the
  server default zone, so they do not yet follow the chat preference.
* *Open:* decide whether `/history`, `/notifications` and `/stats` should use
  `display_zone_for`, or reword the `/timezone` status text, which currently
  says history timestamps follow the chosen zone.
