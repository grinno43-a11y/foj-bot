# FOJ-Bot consolidated release

This archive is assembled from the supplied `foj-bot.zip` baseline with the reviewed Phase 1 and Phase 2 updates consolidated. Existing baseline-only project files were retained. The baseline `.env` file is included as explicitly requested.

## Included consolidation

- Phase 1 and Phase 2 implementation notes.
- Phase 1 MT5 tick/range and timezone presentation regression tests.
- Reviewed Phase 1/Phase 2 implementation and supporting tests.
- Follow-up correction to `bot/ai/handler.py` for the five AI claim-guard failures reported by the user:
  - Restored the explicit MT5/SQLite verification notice for unverified market claims.
  - Defined the allow-listed `_MARKET_READ_TOOLS` set; scan triggers are not read tools.
  - Preserved successful-read verification in the live path while supporting legacy direct callers that provide only `tools_called`.
  - Corrected classification of first-person watchlist persistence claims such as "I've updated your watchlist".
  - Ensured only a successful matching mutation can ground a watchlist mutation claim.

## Validation performed for this follow-up build

- Python AST/syntax parse of the updated AI handler: passed.
- Focused, dependency-free checks for the five reported claim-guard issues: passed.
- Full project pytest suite was not rerun successfully in this build environment because `python-telegram-bot` is not installed here. The user's Windows run before this patch reported 277 passed and 5 failed; the patch directly addresses those five failures, but a fresh full-suite result must be confirmed on the user's Windows environment.
- No live MetaTrader 5 connection, Telegram delivery, external AI provider, VPS deployment, or production `.env` configuration was exercised.

This is a corrected candidate build, not a guarantee of being bug-free. Install dependencies from `requirements.txt` and run `python -m pytest -q` before production deployment.

## Packaging notes

- `.env` is included because the project owner explicitly requested it. Treat this ZIP as secret-bearing: store and transfer it securely, and rotate credentials if it is shared with anyone unintended.
- Python bytecode caches and pytest caches are excluded from the release archive.
