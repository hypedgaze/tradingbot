# Implementation Status

## Implemented

- Provider-neutral market contracts for instruments, quotes, candles and option chains.
- Sahi adapter for normalized prices, timestamps, expiry and Greeks fields.
- SQLite schema for candles, ticks, reports, news events, technical features, market signals, paper/live outcomes, Telegram users and alert history.
- WAL, foreign keys and schema migration marker for the one-worker SQLite deployment.
- 100+ registered deterministic technical, volatility, volume, candlestick, range and statistical detectors.
- Detector registry, stable detector IDs/versions, evidence payloads and feature persistence.
- Derivatives intelligence for PCR, call/put walls, OI changes, IV skew, ATM IV and unusual volume ratios.
- Independent risk plan validation, ATR stop/target assumptions, spread gating and quantity sizing.
- Paper-trade lifecycle and stop/target outcome accounting with slippage and brokerage assumptions.
- Event-driven backtest engine with conservative intrabar stop-first handling and win rate, profit factor, expectancy, average R and drawdown metrics.
- Centralized Groq client with Pydantic schemas, retries, timeout, rate limiting and usage/cost recording. Live connectivity is verified: a real authenticated structured request succeeds (see VERIFICATION_REPORT.md).
- Optional Firebase Firestore mirror for Telegram users, access requests and alert history; SQLite remains authoritative. The service account is valid but the Cloud Firestore API is disabled for the project, so the mirror is currently inactive.
- Groq news extraction into a structured, validated event contract.
- RSS/Atom official and financial-news ingestion with duplicate hashes.
- Logistic-regression baseline with chronological train/test split, accuracy and Brier score.
- Unified multi-factor decision engine with NO_TRADE defaults.
- Telegram commands, approval workflow, alert outbox, per-recipient delivery and retry backoff.
- Sahi live quote streaming, 15-minute REST polling and Railway health endpoint.
- Pre-open Sahi preparation, 30-second opening-window polling, opening-range/gap/velocity/volume stages and `/opening` diagnostics.
- UTC/IST service-event, alert latency and opening-session record tables.
- Docker, Railway volume/IaC and GitHub workflow configuration.

- Forward scope on every directional alert: ATR-scaled expected move, first/projected/stretch levels, an explicit invalidation level, and ATM option premium travel from exchange-supplied Greeks.

## Not yet statistically validated or production-certified

- Exact 9:17 AM first-alert attribution cannot be proven until Railway/Sahi timestamps and Telegram response logs are retained for that session. Component latencies have been measured (see VERIFICATION_REPORT.md); the session-level claim has not been made.
- Backtesting cannot read stored candles: `LiveStore` has no candle query method.
- Opening-stage confidence values are fixed constants, not calibrated probabilities.
- Historical detector/strategy performance.
- Walk-forward XGBoost/LightGBM model training.
- Calibrated confidence probabilities from measured outcomes.
- Futures basis and instrument-specific futures data.
- Market-depth and selected option-tick persistence through the live loop.
- Full intraday cash-equity and stock-fundamental modules.
- PostgreSQL/Redis best-effort mirror adapters are implemented; horizontal SQLite replacement remains optional.
- Live licensed news-provider integrations beyond generic RSS/Atom.
- Holiday calendar and exchange-session data.
- Broker live-order support (intentionally excluded).

## External requirements

1. Replace and securely rotate Sahi API credentials, TOTP secret and Telegram token.
2. Set Sahi API scope to marketdata.read only. Do not enable order permissions.
3. Set Railway variables: SAHI_API_KEY, SAHI_API_SECRET, SAHI_TOTP_SECRET, TELEGRAM_BOT_TOKEN, TELEGRAM_ADMIN_ID, LIVE_DB_PATH, POLL_INTERVAL_SECONDS and MARKET_TIME_ONLY.
4. Attach Railway volume at /data and set RAILWAY_RUN_UID=0 if required by volume permissions.
5. Set RAILWAY_TOKEN in GitHub for IaC plan/apply automation.
6. Create a dedicated GitHub repository and enable Railway source autodeploy or GitHub merge workflow.
7. Obtain Groq API access and set GROQ_API_KEY/GROQ_MODEL if AI news extraction is needed.
8. Select licensed or official RSS/API news sources and confirm redistribution terms.
9. Supply clean historical multi-timeframe NIFTY/BANKNIFTY OHLCV and options-chain datasets.
10. Supply broker-approved historical candle and option-chain entitlements, including timestamps and corporate/derivative data availability.
11. Define an explicit paper-trade setup, entry rule, stop rule, target rule and expiry policy for every promoted strategy.
12. Add an exchange holiday/calendar dataset and futures/stock instrument master if expanding beyond index options.
13. Choose PostgreSQL for multi-service storage and Redis only after SQLite volume/shard limits are exceeded.
14. Validate live Sahi WebSocket instrument subscriptions and test the exact quote/option payload fields during market hours.
15. Obtain paid Railway plan support if ALWAYS restart is required; verify continuous healthchecks and volume backup access.

No order-placement permissions or live-trading automation are enabled.
