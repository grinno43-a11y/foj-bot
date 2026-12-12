# FOJ Phase 1 implementation notes

Date: 2026-12-09

## Decisions

- Durable AI memory remains provider-independent: nickname and explicitly saved notes live in SQLite metadata and are injected into each provider request.
- The recent 30-message transcript remains temporary in process memory. It is not duplicated into persistent storage. This is intentional: the durable memory is what must survive a provider switch; short-term context is conversational convenience.
- FOJ currently calls Gemini through the OpenAI-compatible Chat Completions interface. Gemini also offers a separate Interactions API with server-managed state, but that API is not used by this code path. Moving to it would be a provider-specific integration and would not replace FOJ's own portable memory store. See Google's [Interactions API guide](https://ai.google.dev/gemini-api/docs/get-started) for its stateful and stateless conversation modes.
- Signal scoring weights and raw scores are unchanged. User-facing live scores are normalized to a percentage out of 100; persisted legacy scores without a stored denominator are labelled as raw values rather than assigned an invented maximum.
- H4 nearest-block eligibility is ACTIVE status (not mitigated and not invalidated). Departure phase is reported separately; it is not silently added as an eligibility condition.

## Implemented

1. Added a direct MT5 tick retrieval method (`symbol_info_tick`) and a `get_current_tick` data-layer function. This path does not fetch candles or start a scanner.
2. Added AI tools for current MT5 quotes and the nearest eligible H4 order block. Both return deterministic, formatted results; stale quotes prevent distance calculations.
3. Added H4 inspection formation-time filters. Date-only end dates include the full date; timestamp end boundaries are exclusive. Filtering is applied to the OB anchor/formation timestamp after scanning a warm-up window.
4. Corrected timezone-aware MT5 historical boundaries: aware values are converted to UTC before passing naive UTC datetimes to MT5. Supplying only one range boundary now raises an explicit error rather than silently reverting to a recent-candle request.
5. Standardized user-facing timestamp formatting to Africa/Lagos while leaving stored and internal timestamps in UTC.
6. Corrected H4 inspection counts so total qualifying records and displayed records are separate.
7. Normalized live signal-quality presentation to `/100` without changing scoring weights or grades.
8. Updated memory diagnostics to explain which memory survives provider changes.

## Validation

- Python compilation: passed.
- Focused regression tests: 41 passed.
- Broad runnable suite: 212 passed, 3 skipped.
- The complete suite could not run in this environment because `python-telegram-bot` is not installed. Notification outbox tests also import that package. `rpyc` and native MT5 are also unavailable here, so no live bridge or MT5 test was performed.
- No Telegram API delivery, live MT5 quote, VPS deployment, or GitHub push was attempted.

## Operational caveats

- A stale MT5 tick is reported as stale or possibly market-closed; the terminal tick alone cannot prove the market's formal session status.
- The current AI transcript remains a 30-message in-memory window. Durable notes survive restart/provider changes; raw conversation transcript does not.
- The nearest-OB tool reports the nearest active block by distance to the current bid/ask midpoint (or MT5 last when a valid bid/ask pair is unavailable). Distance is zero when the reference price is inside the zone.
