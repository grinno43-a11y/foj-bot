# FOJ Trading Bot

Private MT5-to-Telegram signal service. The application runs on the operator's host; customers receive access through Telegram subscriptions and do not receive the source code.

## Runtime requirements

- Python version supported by the installed dependencies.
- Telegram bot token in `.env`.
- Optional DashScope API key for the AI assistant.
- `data/watchlist.txt` is the persistent watchlist source of truth.
- Market data currently uses the MT5 provider. Windows deployments can use a local MT5 terminal; Linux VPS deployments require the configured MT5 bridge.

## Deployment modes

### Windows with local MetaTrader 5

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Configure `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ADMIN_IDS`, then run `python main.py`.

### Linux VPS with MT5 bridge

Create a Python virtual environment, install `requirements.txt`, and configure `.env` with the Telegram credentials plus `MT5_BRIDGE_HOST`, `MT5_BRIDGE_PORT`, and `MT5_BRIDGE_TIMEOUT` for the reachable bridge service. The MetaTrader5 Python wheel is Windows-only; the Linux bot communicates through the bridge.
## Windows setup

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set at least:

```dotenv
TELEGRAM_BOT_TOKEN=...
FOJ_DATA_PROVIDER=mt5
FOJ_AUTO_SCAN=true
TELEGRAM_ADMIN_IDS=YOUR_NUMERIC_TELEGRAM_USER_ID
```

Run `python main.py`. In Telegram, use `/myid` to obtain your numeric account ID, add it to `TELEGRAM_ADMIN_IDS`, restart, then use `/addpair` to populate the shared watchlist. Admins can grant a manual 30-day subscription with `/grant <telegram_user_id> [days]`; revoke with `/revoke <telegram_user_id>`. The AI assistant exposes the same approved admin operations after role checks, and asks for a separate confirmation message before an AI-initiated revocation. Customers start the bot privately and use `/alerts on` to subscribe to notifications.

## Scan cadence

The background scheduler is lifecycle-driven per symbol:

1. H4 discovery every 4 hours until a qualifying OB is found.
2. H4+H1 monitoring every hour until an H1 sweep is confirmed.
3. H4+H1+M15 monitoring every 15 minutes after the sweep, through CISD and entry/target/stop lifecycle.

This scheduler runs only when `FOJ_AUTO_SCAN=true` and at least one alert destination is subscribed. Manual scans remain available to licensed users.

## Signal targets and timing

Targets are selected from confirmed H4 swing highs/lows generated with `H4_SWING_LOOKBACK = 3`: bullish signals use an eligible H4 swing high above entry; bearish signals use an eligible H4 swing low below entry. Entry monitoring begins only after the M15 CISD candle closes. The 15-minute lifecycle scan continues after CISD so the bot can report entry trigger, halfway-to-target, TP, SL or invalidation.

## Customer model

The code stays on the operator's server. Telegram numeric user IDs are authorised as either admins or paid subscribers. Subscription grants are currently manual; a payment-provider webhook is not yet integrated. The watchlist and market scan are shared across subscribers, so this build sends the same signal universe to each customer. It is not yet a per-customer isolated strategy instance.

## Project layers

- `strategy/`: deterministic market logic and shared live/backtest timing.
- `data/`: MT5 market data, symbol catalogue, persistence, and subscription store.
- `bot/`: Telegram interface, signal lifecycle, notifications, AI tool bridge, and `bot/services/` orchestration/access control.
- `tools/`: backtesting, operational diagnostics, and code-dump utilities.
- `tests/`: regression tests for strategy, lifecycle, scheduler, access, and timing.

The project retains its existing import paths intentionally. The new service layer separates orchestration from strategy and adapters without a risky mass file move.
