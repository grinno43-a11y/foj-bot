# FOJ Telegram command reference

## Subscriber commands

| Command | Function |
|---|---|
| `/start` | FOJ Terminal command centre and inline navigation |
| `/help` | Opens the command centre |
| `/scan` | Manually scan the watched universe |
| `/scanpair SYMBOL` | Manually scan one watched symbol |
| `/scanpairs` | Select a subset of watched symbols for a manual scan |
| `/status` | Bot, MT5 provider, scan and notification-delivery health |
| `/setups` | Current in-memory confirmed signal snapshots |
| `/lastscan` | Most recent scan summary |
| `/history [SYMBOL]` | Persisted setup records, chronology and lifecycle stage |
| `/replay SETUP_ID` | Recorded database lifecycle events; not candle-by-candle replay |
| `/notifications` | Notification outbox history for this chat |
| `/stats [SYMBOL]` | Lifecycle and expanded performance analytics |
| `/report` | Consolidated performance report |
| `/briefing` | Upcoming economic events briefing |
| `/calendar` | Alias for `/briefing` |
| `/regime [SYMBOL]` | Deterministic market-regime classification from closed H4 candles |
| `/quality [SYMBOL]` | Deterministic signal-quality score and component ledger; persisted score fallback |
| `/verify SYMBOL` | Evidence audit: scanner snapshots, persisted records and calendar availability |
| `/ask QUESTION` | Ask the FOJ AI trading assistant using the same evidence-aware chat workflow |
| `/alerts` | Subscribe or unsubscribe from lifecycle alerts |
| `/preferences` | Configure notification categories |
| `/timezone [ZONE\|status\|clear]` | Choose the timezone used to display alerts in this chat |
| `/watchlist` | Show the shared watchlist |
| `/pairs` | List watched symbols |
| `/instruments` | Browse the instrument catalogue |
| `/nickname NAME` | Set the assistant's per-chat nickname |
| `/memory` | Manage assistant memory and notes |
| `/myid` | Show the Telegram user ID |

## Administrator-only commands

`/addpair`, `/removepair`, `/grant`, `/revoke`, `/users`, and `/audit`.

## Important scope notes

- `/history` and `/replay` read persisted setup and event records. They do not reconstruct every historical candle.
- `tools/backtest_all_pairs.py` is a separate command-line historical simulation tool; it is not exposed as a Telegram slash command in this version.
- Analytics are based on FOJ's recorded chart-touch lifecycle, not confirmed broker execution or broker P&L.
- Entry, stop-loss and take-profit are shown only when the strategy has validated and persisted a complete signal. Order-block candidates are not assigned fabricated trade levels.
- Image generation is not integrated into the Telegram bot in this version.
