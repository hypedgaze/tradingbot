# F&O Intelligence — Read-only live alert service

This application combines Sahi 15-minute index candles and option-chain positioning for NIFTY and BANKNIFTY, stores reports/options snapshots in SQLite, and sends gated directional assessments to approved Telegram users. It is **read-only**: the service does not call broker order endpoints and does not provide entry, stop-loss, or target recommendations. Assessments are heuristic and are not validated trading signals.

## What runs

- A Sahi WebSocket quote subscription receives live index ticks. Tick changes can trigger an assessment immediately when the latest technical/options report is fresh and the data-quality/confluence gates remain satisfied.
- Every configured poll interval (default 300 seconds), the service fetches completed 15-minute candles and the nearest option expiry for both indices, calculates the existing EMA/RSI/PCR score, saves reports and option snapshots, and queues only a new directional bias transition for delivery.
- SQLite stores snapshots, reports, Telegram user access states, and per-recipient alert delivery state in `database/market_data.db`.
- Telegram `/start` registers a private-chat user as `PENDING`. The configured admin is approved automatically. Admin commands: `/pending`, `/users`, `/approve ID`, `/reject ID`, `/revoke ID`. Approved users can use `/market`, `/nifty`, `/banknifty`, `/signals`, and `/status`.
- Telegram messages are retried individually when delivery fails. Telegram does not provide idempotent `sendMessage`; a process crash after Telegram accepts a message but before SQLite records success can result in a duplicate on restart.
- The service uses the read-only `marketdata.read` scope. Sahi tokens are not refreshed by the SDK; this service reconnects when an expiry is reported and after a broker request fails.

## Local setup (Windows PowerShell)

1. Create a Telegram bot with BotFather. Start a private conversation with the bot from the administrator account and retrieve the administrator's **numeric user ID**. Add other intended users only after you have their IDs or let them request access via `/start`.
2. In the Sahi developer/account portal, keep the API credential restricted to **marketdata.read**. Do not enable order permissions for this project.
3. Copy `.env.example` to `.env` and fill in the Sahi key, secret, TOTP secret, Telegram bot token, and admin user ID. Never paste those values into chat or commit `.env`.
4. Install dependencies in the project virtual environment with `.\venv\Scripts\python.exe -m pip install -r requirements.txt`.
5. Start the service from the project root using `.\venv\Scripts\python.exe live_alerts.py`. Keep the computer awake and connected to the internet during the session. `Ctrl+C` stops it.
6. In Telegram, use `/start` with the bot. The admin should see themselves as approved; new users remain pending until approved. `/status` reports feed state.
7. Verify operation during NSE market hours with `/status`; make sure reports are being saved and that the Sahi subscription is accepted before relying on any notifications.

Set `POLL_INTERVAL_SECONDS` to adjust REST snapshot frequency (minimum 30 seconds; 300 is the default). `MARKET_TIME_ONLY=true` restricts broker polling to weekdays 09:15–15:30 IST. Live quote ticks remain the trigger between snapshots, but analysis freshness is capped at 40 minutes. There are no market holiday-calendar checks yet.

## Validation

Run offline tests without contacting Sahi, Groq or Telegram using `.\venv\Scripts\python.exe -m unittest discover -s tests -v`.

Run dependency checks:

```powershell
.\venv\Scripts\python.exe -m pip check
```

Run the real Groq connectivity test only after setting `GROQ_API_KEY` locally:

```powershell
.\venv\Scripts\python.exe -m unittest tests.test_groq_firebase.GroqFirebaseTests.test_real_groq_structured_connectivity -v
```

Run the service locally:

```powershell
.\venv\Scripts\python.exe live_alerts.py
```

## Groq and Firebase architecture

Groq is a dedicated language-intelligence service in [intelligence/groq_client.py](intelligence/groq_client.py) and [intelligence/groq_news.py](intelligence/groq_news.py). It supports Pydantic-validated news extraction, market summaries and signal explanations. Its numerical inputs come only from verified Sahi, detector, derivatives and risk results. The client has retry, timeout, per-minute rate limiting, token usage recording and estimated-cost support. It returns no operational signal by itself.

Firebase is an optional application-level mirror. SQLite remains authoritative for quantitative and historical data. Firebase mirrors Telegram user registration, access requests, alert history and application reports through [database/firebase_adapter.py](database/firebase_adapter.py). Existing SQLite records are not migrated or deleted.

Configuration:

```dotenv
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-120b
GROQ_TIMEOUT_SECONDS=30
GROQ_MAX_RETRIES=3
GROQ_REQUESTS_PER_MINUTE=30
GROQ_INPUT_COST_PER_MILLION=0
GROQ_OUTPUT_COST_PER_MILLION=0
NEWS_RSS_FEEDS=
NEWS_POLL_INTERVAL_SECONDS=300

FIREBASE_ENABLED=false
FIREBASE_PROJECT_ID=
FIREBASE_CREDENTIALS_JSON=
FIREBASE_CREDENTIALS_PATH=
```

## Opening-session diagnostics

The application prepares Sahi before 09:15 IST, switches to 30-second polling during the opening window, preloads the first option chain, and records `service_events`, `opening_session_records`, and `latency_records`. Use `/opening` in Telegram for the latest opening-stage and measured latency summary.

The `/opening` command does not reconstruct missing historical timestamps. The exact first-alert latency can only be reported from measurements retained in the deployment database and Railway logs.

## Automated intelligence features

- The live loop starts polling at NSE 09:15 IST on weekdays and sends one emoji-formatted market-open reminder per trading date.
- Groq structured extraction runs against configured RSS/Atom feeds and persists deduplicated news events.
- Firebase and PostgreSQL can receive best-effort mirrors while SQLite remains the authoritative store.
- Redis can deduplicate news and alert processing when configured.
- Live reports, ticks and option chains are persisted with source and collection timestamps.
- BULLISH, BEARISH and NO-TRADE assessments use market freshness, multi-factor confluence and independent risk gates.
- Strategy promotion requires configurable backtest, paper-trading and calibration thresholds before a strategy is promoted.
- Paper-trade stop/target outcomes include brokerage and slippage assumptions, but live order placement remains disabled.

## Important operational limitations

This is a locally run prototype, not a hosted/monitored production service. The market-bias score is heuristic, the OI thresholds are not calibrated, and backtesting/paper trading have not been completed. A live WebSocket tick stream requires Sahi to approve the API key and the `marketdata.read` permission. Bot API delivery requires the recipient to have started the bot and be approved. Network, Sahi outages, rate limits, malformed or stale data, and market holidays can prevent updates. Never make trading decisions from these assessments alone.

## Verification status

See [VERIFICATION_REPORT.md](VERIFICATION_REPORT.md) for the full end-to-end audit:
what was tested against the live Sahi, Groq, Telegram and Firebase services, what
passed, what is still blocked, and the defects that were found and corrected.

See [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) for the complete implemented-versus-external checklist.

## Access approval

Nobody can use the bot or receive alerts until the administrator approves them.

1. A person contacts the bot — either `/start` or any plain private message.
   They are registered as `PENDING` and told their request was sent.
2. The administrator receives a prompt naming the person, with two buttons:
   **✅ Approve** and **❌ Reject**.
3. Pressing a button resolves the request, edits the prompt to show the outcome,
   and messages the person. An approved person starts receiving alerts from the
   next alert onwards; nothing already sent is backfilled.

Details:

- Only the configured `TELEGRAM_ADMIN_ID` can press the buttons. Anyone else gets
  "Administrator only." and the request stays pending.
- A request can only be resolved once; a second press reports the existing state.
- If a pending person makes contact again the administrator is reminded, at most
  once an hour per person, so a notification that was missed or deleted stays
  recoverable. The reminder carries the same buttons.
- `/pending` lists every waiting request, each with its own approve/reject
  buttons, so requests can always be resolved without typing a user id.
- `/approve ID`, `/reject ID` and `/revoke ID` remain available.
- A rejected person who contacts the bot again becomes `PENDING` for review.
- Group messages register nobody; access is private-chat only.

**This requires Telegram polling.** Incoming updates are only read when this
instance polls, so `/start` and the buttons do nothing unless
`TELEGRAM_POLLING_MODE=true` on **exactly one** running instance. Telegram serves
`getUpdates` to one consumer per bot token: a second one is refused with HTTP 409.
The service detects this at startup, says so plainly, and keeps delivering
outgoing alerts without command polling.

### Known operational requirements

- Exactly one process may poll Telegram. A second one — commonly a Railway
  deployment running alongside a local start — is refused by Telegram with
  HTTP 409. The service detects this, logs a single actionable warning, and
  continues delivering alerts without command polling.
- `STRATEGY_ALERTS_ENABLED` must be `true` for signal, opening-stage and tick
  alerts to be delivered. It is `false` in code by default.
- Firestore mirroring requires the Cloud Firestore API to be enabled for the
  configured Google Cloud project. SQLite remains authoritative either way.

## Railway deployment

The repository includes a Docker image, Railway health endpoint, persistent SQLite volume configuration, and a GitHub Actions workflow that plans/apply Infrastructure as Code changes.

One-time external setup:

1. Create or choose a dedicated GitHub repository for this project. Do not connect it to an unrelated existing repository.
2. In Railway, create a project and add this repository as the service source. Add a 1 GB volume mounted at `/data` and set `RAILWAY_RUN_UID=0` if the dashboard asks for volume permissions.
3. Set these Railway service variables; values must remain sealed and are never committed:
   - `SAHI_API_KEY`
   - `SAHI_API_SECRET`
   - `SAHI_TOTP_SECRET`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_ADMIN_ID`
   - `POLL_INTERVAL_SECONDS=300`
   - `MARKET_TIME_ONLY=true`
   - `LIVE_DB_PATH=/data/market_data.db`
4. Configure Railway `restartPolicyType=ALWAYS` and the `/health` healthcheck in the service dashboard unless the existing plan tooling owns them. A paid Railway plan is required for an Always restart policy.
5. Create a Railway project token for the target environment and add it to GitHub as `RAILWAY_TOKEN`.
6. Push a commit to the repository's production branch. Railway builds and restarts the service automatically when GitHub source autodeploy is enabled.

The GitHub workflow in `.github/workflows/railway-config.yml` posts an Infrastructure as Code plan on pull requests and applies approved configuration after a merge. Deployment does not require running commands locally after setup. The `.railway/railway.ts` file defines the single-worker, one-replica service and `/data` volume. A separate Railway volume backup schedule is also declared as daily.

A current limitation is that Railway cannot run replicas against the same volume. This prototype therefore uses exactly one replica. Use a database-backed architecture before attempting horizontal scaling.

## Provider-independent market data foundation

Market provider SDK objects are now translated into provider-neutral dataclasses under `market/contracts.py`: `Instrument`, `Candle`, `QuoteTick`, `OptionLeg`, `OptionChain`, and `MarketSnapshot`. The adapter boundary is `broker/provider.py`; Sahi-specific conversion lives in `broker/sahi_adapter.py`.

The normalized SQLite tables now include:

- `market_candles` — OHLCV history with source and collection timestamps
- `market_ticks` — live quote snapshots with source and collection timestamps
- `option_snapshots` — option-chain OI, volume, LTP, IV, and strike data
- `market_reports` — point-in-time heuristic assessments
- `alert_outbox` / `alert_deliveries` — durable notification state
- `telegram_users` — registration and access approval state

The remaining implementation stages are:

1. Backtesting and event replay over normalized candle/option history
2. News ingestion and provider-neutral event contracts
3. Groq structured extraction with JSON schema validation
4. Feature store and walk-forward machine-learning evaluation
5. Risk engine, paper trading, and outcome labels
6. PostgreSQL/Redis migration for production scale
