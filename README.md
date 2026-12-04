# Prosper dashboard

A Python Flask dashboard for market signals and paper trading. Without Angel
One credentials it starts in demo mode with simulated prices. It does not place
real orders.

## Run locally on Windows

Install Python 3.12, then open a PowerShell terminal in this folder:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe dashboard.py
```

Open `http://127.0.0.1:8050`. The existing `start_app.bat` is an alternative
Windows launcher. The local dashboard listens only on the local machine.

### Sign in

Every page and API needs a login. The first local start creates the account
`admin` / `Prosper@123` (printed in the console). After signing in with that
default password you must choose a new one (at least 8 characters) before the
dashboard opens. Sessions last 10 hours; use **Logout** or **Change password**
in the header. Changing the password signs out every other browser.

**Forgot password?** on the sign-in page sends a 6-digit code to the Telegram
chat of the dashboard bot (`TG_BOT_TOKEN` / `TG_CHAT_ID`, even if signal alerts
are switched off). The code is valid for 10 minutes and 5 attempts. Without a
configured bot, stop the dashboard and delete `auth.json` to recreate the
default account. Optional settings: `PROSPER_ADMIN_USERNAME` and
`PROSPER_ADMIN_PASSWORD` set the first account instead of the default (they are
only read when `auth.json` does not exist), and `PROSPER_SECRET_KEY` signs the
session cookie (otherwise a random key is kept in `.prosper_secret`). In React
dev mode, sign in at `http://localhost:5173/login?next=/app/`.

### New web app (preview)

A React version of the dashboard is being built in [frontend/](frontend/README.md).
`start_app.bat` builds it automatically (first run, and again whenever its source
changes) when Node.js 20+ is installed, then opens `http://127.0.0.1:8050/app/`;
without Node.js it starts the classic dashboard only. Run `start_app.bat dev` to
also start the React dev server with instant reload at
`http://localhost:5173/app/`. To build by hand: `cd frontend; npm ci; npm run build`.
It currently covers the Dashboard and
Positions screens and links to the classic dashboard for the rest. Both UIs use
the same engine and data, so changes in one appear in the other.

The header's data chip is green when Angel data is running (WebSocket connected
or REST mode) and red when connecting, the market is closed, or the
dashboard is using demo data. Hover over it for the status and last update;
the chip does not guarantee that the latest market price is fresh.

With Angel data, the dashboard uses the Angel WebSocket by default for live
prices and builds candles from ticks. It still fetches historical candles over
REST at startup and after reconnecting, and uses REST for login, contract
lookup and initial prices. Open paper positions are subscribed to the stream
again after a restart; if a streamed price is unavailable or older than
10 seconds, the dashboard can fall back to REST. The standalone signal script
uses REST polling rather than this dashboard feed. WebSockets reduce requests
but do not eliminate broker rate limits or guarantee uninterrupted data.

For live data, copy `.env.example` to `.env` and fill in the four `ANGEL_`
credentials. Optional Telegram and paper-trader secrets can also be set there.
Both the dashboard and signal script load `.env` from the project directory.
Existing process environment variables take precedence; Azure deployments
should use App Service settings instead. Keep `.env` private and never commit
credentials. Other local settings remain in `config.json`, which is also ignored.

## Telegram exit messages

After Telegram accepts a `BUY SIGNAL` or `SELL SIGNAL`, that exact option stays
open for its exchange, symbol and timeframe, so indices and segments never
share exits. A matching `BUY EXIT` or `SELL EXIT` with the same option is sent
once, timed at the first evaluated candle after the signal candle that shows:

- the opposite signal (the EXIT is sent before the new SIGNAL), or
- the strategy's own exit rule (Supertrend flip, MACD light bars).

The dashboard also sends an EXIT at the NSE/BSE or MCX square-off time from
Settings, or on the next run for a signal left over from an earlier day. A blank
square-off time turns this off for that market. Signals that Telegram did not
accept are not tracked. Failed EXIT messages are retried every 30 seconds.
Open signals are saved in `telegram_open_signals.json` in the data directory, so
they survive restarts. Exits are not checked while Telegram is off or in demo
mode.

## Application logs

Open the **Logs** tab to view background feed, signal, paper-order and Telegram
events by date. Times are in IST. Telegram acceptance is not proof of delivery
to a device. The view refreshes every five seconds and shows at most the last
256 KB of the selected day. The date list defaults to today and includes the
last 30 days, even when no events were logged on a particular day.

Logs are stored as `logs/YYYY-MM-DD/app.log` in the application's data
directory (`.` locally, `/home/prosper` on Azure, or `PROSPER_DATA_DIR` when
set). Cleanup runs on startup and hourly, keeping today and the previous 29
days. **Delete all logs** removes the application's daily log files after
confirmation; new events create a new file. Other files are left untouched.
The logs contain selected application events, not arbitrary third-party or
console output. Treat them as private: they may include trading information.

## API contract

The JSON API used by the dashboard, and the v1 API (`/api/v1`) for the planned
React and Android clients, are documented in
[docs/api-contract.md](docs/api-contract.md) with the OpenAPI spec in
[docs/openapi.yaml](docs/openapi.yaml). Run the tests with:

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest test_api_v1 test_appservice
```

## Azure deployment

See [DEPLOYMENT.md](DEPLOYMENT.md). On a fresh clone, copy the provided VS Code
deployment settings before deploying so local secrets and state are excluded:

```powershell
Copy-Item .\.vscode\settings.example.json .\.vscode\settings.json
```

Do not overwrite an existing settings file without reviewing it: it may contain
your selected deployment target. Deployment settings exclude local data only
when using the VS Code Azure App Service ZIP deployment.

## GitHub

`.gitignore` excludes local credentials, runtime data, databases, logs, Python
environments, and machine-specific VS Code settings. These files remain on your
computer but are not part of the repository. Review `git status` and staged
changes before committing, and never add publish profiles or passwords.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest -v test_appservice
```
