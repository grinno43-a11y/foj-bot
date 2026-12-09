# FOJ Trading Bot V2 — Linux VPS deployment

This release contains the eight accepted upgrades. The Windows acceptance run completed with **249 passed**. The package intentionally excludes `.env`, `data/watchlist.txt`, and `data/foj_state.sqlite3`.

## Deployment topology

The bot runs on the Linux VPS. MetaTrader 5 remains on the Windows PC and is exposed only on Windows loopback. A reverse SSH tunnel makes that bridge available to the VPS on `127.0.0.1:8001`. **Do not expose the RPyC bridge port to the public internet**; the bridge protocol is not an internet-facing authenticated API.

The Windows PC, MT5 terminal, and reverse tunnel must remain online for VPS market data to work. If the PC sleeps or disconnects, the VPS loses its MT5 feed.

## 1. Upload from Windows PowerShell

Save this ZIP in Downloads, then run:

```powershell
scp -P 30820 "$env:USERPROFILE\Downloads\foj_trading_bot_v2_complete_249_tests.zip" foj@135.125.222.195:/home/foj/
```

## 2. Extract into a separate release directory on the VPS

SSH in:

```powershell
ssh -p 30820 foj@135.125.222.195
```

On the VPS:

```bash
mkdir -p "$HOME/releases/foj-v2-20261206"
unzip -q "$HOME/foj_trading_bot_v2_complete_249_tests.zip" -d "$HOME/releases/foj-v2-20261206"
cd "$HOME/releases/foj-v2-20261206/foj-trading-bot-v2"
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip wheel
python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
nano .env
```

Set the following in `.env` without sharing the secret values in chat:

```dotenv
TELEGRAM_BOT_TOKEN=YOUR_REAL_TOKEN
TELEGRAM_ADMIN_IDS=YOUR_NUMERIC_TELEGRAM_ID
FOJ_DATA_PROVIDER=mt5
MT5_BRIDGE_HOST=127.0.0.1
MT5_BRIDGE_PORT=8001
MT5_BRIDGE_TIMEOUT=120
FOJ_DB_PATH=data/foj_state.sqlite3
FOJ_AUTO_SCAN=false
FOJ_FAST_MONITOR=true
FOJ_ECONOMIC_CALENDAR_ENABLED=false
AI_ENABLED=true
```

Add your AI key(s) only if you want AI enabled. Keep calendar disabled until a real provider URL and key have been configured. Keep autoscan disabled during first boot. Do not copy your Windows `.env` wholesale without reviewing it; preserve credentials privately and never paste them into chat.

## 3. Start the MT5 bridge on Windows

On the Windows PC where the MT5 terminal is installed, open PowerShell in the extracted V2 project folder, activate its environment and ensure the MT5 terminal is running and logged in:

```powershell
.\.venv\Scripts\Activate.ps1
python tools/mt5_bridge_server.py --host 127.0.0.1 --port 8001
```

Keep this window running. The bridge binds only to loopback.

## 4. Open a private reverse SSH tunnel from Windows to the VPS

Open a **second** PowerShell window on Windows and run:

```powershell
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -R 127.0.0.1:8001:127.0.0.1:8001 -p 30820 foj@135.125.222.195
```

Keep this window running too. If SSH asks for host-key confirmation, verify the fingerprint with your VPS provider before accepting. Prefer SSH key authentication. This creates a VPS-local listener; no public firewall rule for TCP 8001 is needed.

## 5. Verify on the VPS before starting the bot

In the SSH session on the VPS, return to the project directory and run:

```bash
cd "$HOME/releases/foj-v2-20261206/foj-trading-bot-v2"
. .venv/bin/activate
python ops/doctor.py
```

The MT5 bridge should report `REACHABLE` on `127.0.0.1:8001`. The database may initially report `MISSING`; that is expected on first boot and will be created by the app. Configuration checks for Telegram and AI must pass if AI is enabled.

## 6. First start in foreground

Start manually first so startup errors are visible:

```bash
python main.py
```

Confirm Telegram responds and the bot logs show successful market-data initialization. Stop with Ctrl+C. Do not enable autoscan until the bridge is reachable, symbols are verified, and the watchlist has been intentionally populated.

## 7. Optional systemd service after foreground verification

Use a service unit with the exact release path. Example (replace `PROJECT_DIR` with the absolute path printed by `pwd`):

```ini
[Unit]
Description=FOJ Trading Bot V2
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=foj
WorkingDirectory=PROJECT_DIR
EnvironmentFile=PROJECT_DIR/.env
ExecStart=PROJECT_DIR/.venv/bin/python PROJECT_DIR/main.py
Restart=on-failure
RestartSec=10
KillSignal=SIGINT
TimeoutStopSec=30
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=PROJECT_DIR

[Install]
WantedBy=multi-user.target
```

Install it as `/etc/systemd/system/foj-trading-bot-v2.service`, then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now foj-trading-bot-v2
sudo systemctl status foj-trading-bot-v2 --no-pager
journalctl -u foj-trading-bot-v2 -f
```

The reverse SSH tunnel must remain connected separately. For unattended operation, configure Windows Task Scheduler or a managed SSH tunnel service to reconnect it after network interruptions; do not expose port 8001 publicly.

## Rollback

This release is extracted under a new versioned directory. The original project and its service are not overwritten. To roll back, stop `foj-trading-bot-v2` and restore the previous service configuration/working directory. Keep the database backup before switching any live data directory.

## Safety notes

- Signal-only mode; no automated order execution is enabled by this deployment guide.
- The initial `.env` keeps `FOJ_AUTO_SCAN=false`.
- Do not open TCP 8001 to the internet. The RPyC bridge is intended for a private loopback/SSH-tunnel connection.
- Calendar integration remains disabled until a provider is configured and validated.
- Do not replace the original project or its database during staging.
