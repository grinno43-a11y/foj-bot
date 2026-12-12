# FOJ Phase 2 implementation notes

Date: 2026-12-09

## Decisions preserved

- FOJ's canonical `foj` strategy and its H4 -> H1 -> M15 sequence are unchanged.
- No RB, BoS, CHoCH substitution, breaker, or alternative strategy logic was introduced.
- Provider identity and configured primary/fallback model identifiers are unchanged.
- Durable, provider-independent user memory remains the SQLite nickname/notes layer. The raw recent transcript remains temporary in RAM; this phase does not introduce a second persistent transcript store.
- The former fixed 900-token output cap is removed. By default, the provider's own generation default applies. Operators may optionally set `FOJ_AI_MAX_OUTPUT_TOKENS` to a positive integer if they want an explicit application-level cap. No provider context-window sizes are assumed.

## Implemented

1. AI mutation claims now require a successful tool of the matching operation type. A called-but-failed tool no longer counts as proof; a failed mutation is reported as unconfirmed and is not blindly repeated.
2. Market claims now require operation-specific successful read tools. A quote lookup cannot validate performance metrics; a performance query cannot validate a live quote.
3. Tool results are tracked separately from tool calls. JSON errors, `ok:false`, and failure status values do not count as successful evidence.
4. When the six-round tool execution limit is reached, the assistant gets one synthesis-only pass with tools disabled. If that fails, the user receives an explicit incomplete-operation message instead of a potentially empty response.
5. Primary/fallback provider errors are logged by exception type without logging request contents. If both providers fail, a clear provider error is raised and the user-facing handler returns its normal safe failure response.
6. Notification outbox rows now use atomic SQLite leases (`BEGIN IMMEDIATE`) with owner and expiry fields. Competing workers cannot claim the same due row simultaneously. Expired leases can be reclaimed after worker failure, and stale owners cannot mark reclaimed rows as sent or failed.
7. Delivery leases are cleared on success, failure, or cancellation. Existing retry/backoff and dead-letter behaviour is retained.
8. Added regression tests for lease exclusivity, lease expiry/reclaim, stale-owner protection, retry lease release, and AI claim guard behaviour.

## Validation

- Python compilation: passed.
- Focused tests: 57 passed.
- Broad suite excluding three Telegram-dependent collection modules: 229 passed, 6 failed, 3 skipped. All six failures are in notification-drain tests blocked by the missing `python-telegram-bot` dependency. The unrestricted full suite also cannot collect three Telegram-dependent modules.
- Live Telegram delivery: not tested.
- Live MT5: not tested.
- AI claim-guard regression tests: added but skipped because the environment lacks the `telegram` and/or `openai` dependencies.
- Live provider fallback: not tested.
- VPS deployment: not performed.

## Delivery semantics caveat

Telegram's send API does not provide a general idempotency key for these messages. A crash after Telegram accepts a message but before FOJ records success can still cause a duplicate after the lease expires. The lease prevents concurrent workers from starting the same delivery together; it does not create mathematically exactly-once delivery. The outbox remains at-least-once under ambiguous network outcomes.
