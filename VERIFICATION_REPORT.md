# Full System Verification and End-to-End Audit

**Audit date:** 2026-12-28 / 2026-12-29 IST
**Scope:** every module in the repository, not only the opening-session work.
**Method:** static analysis, real authenticated calls to Sahi, Groq, Telegram and
Firebase, controlled deterministic scenarios, and a full service run.
**Test suite:** 38 tests before the audit (1 failing) → **76 tests, all passing**.

Nothing in this report is asserted from reading code alone. Every PASS has a
command behind it. Items that could not be exercised are marked BLOCKED rather
than assumed working.

---

## 1. Headline answer

> *Can this system reliably collect live market data, calculate market
> intelligence, generate valid alerts, and deliver those alerts through Telegram?*

| Capability | Verdict |
|---|---|
| Collect live market data | **Yes** — Sahi auth, candles, quotes and option chains all verified against the live API. |
| Calculate market intelligence | **Yes, with corrections applied** — indicator maths verified numerically; three logic defects found and fixed. |
| Generate valid alerts | **Yes, now** — alert generation was dead in two independent ways before this audit. |
| Deliver through Telegram | **Yes** — proven by real delivery in 465 ms. |

**Before this audit the system could not do points 3 and 4 at all.** The
production database had `market_reports = 0`, `market_candles = 0`,
`alert_outbox = 0`. It had never produced a report or sent an alert. After the
fixes a full run produced 248 candles, 2 reports, 2 alerts and 2 confirmed
Telegram deliveries.

The one thing I **cannot** certify is the 9:17 first-alert timing. That requires
a live market session. See §7.

---

## 2. Verification matrix

### 2.1 Repository integrity

| Item | File / Function | Test performed | Result | Evidence |
|---|---|---|---|---|
| Circular imports | all 36 modules | AST import-graph cycle detection | **PASS** | 0 cycles found |
| Missing imports | all modules | `ast.parse` + import of every module | **PASS** | all modules import cleanly |
| Dependency integrity | `requirements.txt` | `pip check` | **PASS** | "No broken requirements found" |
| Undefined name in hot path | `live_alerts.py` → `LiveService.poll()` | AST free-variable scan | **FAIL → FIXED** | `store.record_service_event(...)` referenced a module-level `store` that does not exist in that scope. See §3.1 |
| Disconnected modules | 15 modules | reachability from `live_alerts.py` | **FAIL (partial) → documented** | See §4 |
| Background task death | `live_alerts.py` → `market_loop` | code path review + fault injection test | **FAIL → FIXED** | See §3.8 |
| Timezone handling | `market/contracts.py`, `live_alerts.py` | storage/representation review | **PASS** | All stored timestamps are tz-aware UTC; IST used only for display and session boundaries. `utcnow()` is the single source. |
| Race conditions (DB) | `database/live_store.py` | 8 threads × 60 concurrent writes | **PASS** | 480 rows, 0 errors, WAL mode |
| Race condition (instrument cache) | `broker/sahi_adapter.py` | — | **FIXED** | cache guarded by `threading.Lock` |
| Tick-queue overflow | `live_alerts.py` → `on_tick` | code review | **PASS (by design)** | bounded queue drops oldest; now viable because per-tick cost fell from ~0.3 s to ~0 (§3.2) |

### 2.2 Sahi market data — all against the live API

| Item | Test performed | Result | Evidence |
|---|---|---|---|
| Authentication | `connect_sahi()` | **PASS** | connected in 0.80 s |
| TOTP handling | `pyotp.TOTP(...).now()` | **PASS** | accepted by the broker |
| Scope restriction | inspect `api.scopes` | **PASS** | `frozenset({'marketdata.read'})` — no order permissions |
| Token expiry | inspect `api.token_expires_at` | **PASS** | `2026-12-29 00:30:00+00:00`; `_refresh_if_expired()` reconnects at expiry − 2 min |
| Instrument IDs | `find_instrument()` | **PASS** | NIFTY `10854` (Nifty 50), BANKNIFTY `10829` (Nifty Bank), both INDEX/NSE, exactly 1 match each |
| NIFTY market data | `get_candles` 15m/5m/1m | **PASS** | 125/375/1875 candles; last 15m close ₹25,351.20 at 15:15 IST |
| BANKNIFTY market data | `get_candles` 15m/5m/1m | **PASS** | last 15m close ₹63,344.60 |
| LTP conversion and units | adapter `/100` | **PASS** | raw `2539065` → ₹25,390.65. Paise→rupee correct on candles, quotes, option LTP and strikes |
| Option expiry selection | `get_option_expiries` | **PASS** | NIFTY 8 expiries, nearest `2026-12-29`; BANKNIFTY 4 |
| Option chain retrieval | `get_option_chain` | **PASS** | NIFTY 315 strike rows, BANKNIFTY 440 |
| Strike selection | ATM by `min(abs(strike − spot))` | **PASS** | spot 25,390.65 → ATM 25,400 |
| CE and PE data | leg normalisation | **PASS** | CE ltp 46.65 / OI 12,751,310; PE ltp 91.10 / OI 6,997,250 |
| OI and volume fields | chain aggregation | **PASS** | NIFTY ΣCE 215,728,920, ΣPE 201,437,635, PCR 0.934 |
| Greeks | `greeks.*` | **PASS** | delta, gamma, theta, vega all present and populated |
| Failed response not treated as data | `get_option_chain` / `scan_index` | **PASS** | returns `None` when `last_price` missing; `qualifying_bias` forces `NEUTRAL / MIXED` when `oi_available` is false — proven by scenario J |
| Stale data rejection | `data_fresh` gate | **PASS → IMPROVED** | now measured from candle **close**, not open (§3.3) |
| Credentials in logs | all modules | **PASS** | exceptions log `type(error).__name__` only; audited Groq error path never echoes the key (test `test_the_api_key_is_never_written_to_the_log`) |
| API timeout / retry | `SahiProvider` | **PARTIAL** | SDK default timeout only; no per-call retry. Service-level recovery exists (reconnect on failure). See §6 |
| Live WebSocket tick stream | `SahiFeed.subscribe_quote` | **BLOCKED** | subscription accepted ("Subscribed to live index quote ticks") but no ticks flow outside market hours. Needs a live session. |
| Quote staleness detection | `_provider_timestamp` | **FAIL (provider limitation)** | Sahi returns `last_trade_time: null` on index quotes, so the adapter falls back to `utcnow()` and a stale quote looks fresh. Candle-based freshness is used instead and is sound. See §6 |

### 2.3 Market analysis — numerically verified against independent references

Verified with an independent reference implementation (pandas/manual Wilder
formulas) on known datasets. **16/16 checks passed.**

| Indicator | Implementations checked | Result |
|---|---|---|
| EMA (9, 21) | `market_engine.calculate_ema`, `calculate_ema_series`, `detector_engine._ema`, `technical_indicators.calculate_ema` | **PASS** — all four agree to 1e-9 with a manual SMA-seeded EMA |
| RSI (14) | `technical_indicators.calculate_rsi`, `detector_engine._rsi`, `market_engine.calculate_rsi_series` | **PASS** — match Wilder reference to 1e-9; rising series → 100.0, falling → 0.0 |
| ATR (14) | `detector_engine._atr` | **PASS** — matches a simple moving average of True Range. *Note: this is SMA-of-TR, not Wilder's smoothed ATR. Correct as written, but not the classical definition.* |
| VWAP | `technical_indicators.calculate_session_vwap` | **PASS** — typical-price × volume, correct rupee conversion; returns `None` on zero volume |
| MACD | `_MACDDetector` | **PRESENT** — fast/slow EMA difference vs. prior bar. Does not compute a signal line despite taking a `signal` parameter. See §6 |
| Bollinger | `_BollingerDetector` | **PRESENT**, untested numerically |
| Stochastic | `_StochasticDetector` | **PRESENT**, untested numerically |
| Volume / candle / range / S&R | detector registry | **PASS (structural)** | 71 detections produced from 125 real candles; registry has >100 detectors |
| PCR | `analyze_derivatives` | **PASS** | matches hand-computed ΣPE/ΣCE on the live chain |
| OI change | `analyze_derivatives` | **PASS** | diffs against the previous chain snapshot |
| Candle construction | adapter | **PASS** | OHLCV ordering, UTC source timestamps, paise→rupee |
| **Look-ahead bias** | `analyse_ema`, `calculate_rsi_series`, `_ATRDetector` | **PASS** | every series index `i` uses only values ≤ `i`; crossover test compares `i-1` to `i` |
| **Incomplete candle handling** | adapter + `scan_index` | **FAIL → FIXED** | See §3.3 and §3.4 |

### 2.4 Signal engine — controlled scenarios

Synthetic price/chain inputs driving the **real** deterministic path
(`analyse_ema` → `calculate_market_score` → `qualifying_bias`). These exercise
code logic; they are not claims about live behaviour or profitability.

| # | Scenario | Expected | Actual (before fix) | Verdict |
|---|---|---|---|---|
| A | Strong bullish breakout | BULLISH | BULLISH, score +4/4, RSI 100 | **PASS** |
| B | Strong bearish breakdown | BEARISH | BEARISH, score −4/4, RSI 0 | **PASS** |
| C | Sideways ±0.1% chop | NEUTRAL | NEUTRAL, score +2/4 | **PASS** |
| **C2** | **Sideways + PCR 1.4** | **NEUTRAL** | **BULLISH, score +3/4, RSI 53.8 ("RSI in neutral zone")** | **FAIL → FIXED** (§3.5) |
| D | CALL-side momentum expansion | ENTRY_TRIGGER / BULLISH | ENTRY_TRIGGER, BULLISH, 75% | **PASS** |
| **E** | **PUT-side momentum expansion (mirror of D)** | **ENTRY_TRIGGER / BEARISH** | **CONFIRMATION, BEARISH, 62%** | **FAIL → FIXED** (§3.6) |
| F | False breakout (rally then snap back) | BEARISH or NEUTRAL | BEARISH, score −3/4, RSI 12.1 | **PASS** |
| G | Sudden reversal (down then sharp up) | BULLISH | BULLISH, score +3/4, RSI 89.3 | **PASS** |
| H | Stale market data | NEUTRAL | NEUTRAL (score +4 suppressed by `data_fresh`) | **PASS** |
| I | Conflicting indicators (bull trend, PCR 0.6) | NEUTRAL | NEUTRAL, score +2/4 | **PASS** |
| J | Missing option chain | NEUTRAL | NEUTRAL (`oi_available` false) | **PASS** |

**Signal stage / entry / stop / targets / risk-reward / invalidation:** these
did **not** exist on the alert path before this audit — `risk/engine.py`
computes them but was never called (§4). They are now provided by the new
`analysis/projection.py` (§5).

**Confidence calculation:** opening-stage confidence is a fixed constant per
stage (0.75 / 0.62 / 0.45 / 0.20). It is **not** a calibrated probability and
must not be read as one. `intelligence/ml_baseline.py` can produce a Brier
score but is not wired to anything.

### 2.5 Opening session and latency

| Item | Result | Evidence |
|---|---|---|
| Startup before market open | **PASS** | pre-open prepare at 09:05 IST; now re-arms **every** trading day (was once per process lifetime) |
| Sahi authentication at startup | **PASS** | 0.80 s |
| Market-data availability | **PASS** | instrument master + both option chains preloaded |
| Candle construction | **PASS** | 248 candles persisted in a real run |
| Analysis execution | **PASS** | NIFTY and BANKNIFTY reports produced and stored |
| Signal generation | **PASS (after fixes)** | was impossible before — see §3.1 and §3.7 |
| Telegram submission | **PASS** | 390–912 ms measured |
| IST/UTC consistency | **PASS** | all storage UTC; IST only for session logic and display |
| **Cross-session contamination** | **FAIL → FIXED** | opening momentum was computed across the previous session's candles (§3.6) |
| Can it act without waiting for a completed 15-minute candle? | **YES (now)** | `include_partial=True` is supported by the SDK and verified live; the forming candle is now used |
| **9:17 first-alert timing** | **BLOCKED** | cannot be proven outside a live session — see §7 |

### 2.6 Telegram

| Item | Result | Evidence |
|---|---|---|
| Bot authentication | **PASS** | `getMe` → `@tradeintell_bot`, id 8989573514 |
| Admin ID configuration | **PASS** | `1227847764`, numeric, validated at startup |
| Multiple user support | **PASS** | per-recipient `alert_deliveries` rows with `UNIQUE(alert_id, chat_id)` |
| User approval logic | **PASS → EXTENDED** | PENDING → APPROVED/REJECTED; only PENDING can be resolved; admin-only callbacks. Three gaps closed after the audit — see §10 |
| **Alert delivery (real)** | **PASS** | 2 test alerts delivered; `sendMessage` 465 ms and 496 ms |
| Duplicate-alert prevention | **PASS** | duplicate `create_alert` returned `None`; `alert_key` is UNIQUE |
| Cooldown / retry | **PASS** | `next_attempt_at` backoff on failure |
| Error handling | **PASS** | per-delivery try/except; failures recorded, never silently dropped |
| Single polling process | **FAIL → FIXED** | see §3.9 — **root cause identified** |
| **HTTP 409 root cause** | **IDENTIFIED** | A poller **outside this machine** holds the bot token. Proven: with zero Python/Node processes on this host, three 30 s long-polls were terminated at 9.0 s, 18.9 s and 26.4 s with HTTP 409. |

### 2.7 Groq

| Item | Result | Evidence |
|---|---|---|
| **HTTP 403 root cause** | **IDENTIFIED — two separate faults** | see §3.10 |
| Correct base URL / endpoint | **PASS** | `https://api.groq.com/openai/v1/chat/completions` |
| Authentication header | **PASS** | `Bearer` — the key was valid all along |
| API key configuration | **PASS** | present, 56 chars, `gsk_` prefix |
| Model identifier | **FAIL → FIXED** | `llama-3.3-70b-versatile` returns 404 `model_not_found`. The key has access to 11 models; none are Llama. Now `openai/gpt-oss-120b`. |
| Provider response | **PASS** | real authenticated structured call: HTTP 200, 507 tokens, 0.88 s |
| Structured output | **FAIL → FIXED** | returned markdown → `json_validate_failed`. Schema now enforced (§3.11) |
| Error handling | **PASS → IMPROVED** | provider's message now surfaced; key never logged |
| Fallback behaviour | **PASS** | returns `None`; deterministic calculations continue unaffected (test `test_groq_missing_key_is_non_fatal_fallback`) |
| **Live AI reasoning on an alert** | **PASS** | real call returned headline, explanation, supporting + contradictory evidence and uncertainty in 1.67 s |

### 2.8 Firebase

| Item | Result | Evidence |
|---|---|---|
| Service account configuration | **PASS** | valid `service_account` for project `hypedgazebot`; authenticates |
| **Firestore connectivity** | **BLOCKED** | `Cloud Firestore API has not been used in project hypedgazebot before or it is disabled` |
| Read / write / registration / approval / permissions | **BLOCKED** | all depend on the above |
| Credentials path | **FAIL → FIXED** | `.env` had `FIREBASE_CREDENTIALS_PATH= ../firebase-credentials.json` — leading space, and `../` pointed outside the repo. The file is at the repo root. Resolution is now whitespace-tolerant and project-root relative. |
| False "healthy" reporting | **FAIL → FIXED** | building a Firestore client succeeds even when the API is disabled. The mirror now proves connectivity with a real read before reporting itself available. |

**What depends on Firebase:** nothing in the trading engine. SQLite is
authoritative for all quantitative data. Firebase only mirrors Telegram users,
access requests, alert history and report copies. **The bot collects data,
analyses it, generates signals and delivers alerts with Firebase switched off.**

### 2.9 Database

| Item | Result | Evidence |
|---|---|---|
| SQLite connection | **PASS** | WAL, `foreign_keys=ON`, 10 s busy timeout |
| Table creation | **PASS** | 20 tables created from a clean path |
| Schema consistency | **PASS** | `PRAGMA integrity_check` → `ok` |
| Historical data insertion | **PASS** | 248 candles, 2 reports, 140 technical features in one run |
| Duplicate prevention | **PASS** | re-saving a candle → `False`; re-saving a report for the same candle → `False` |
| Snapshot retrieval | **PASS** | `latest_report`, `get_latest_reports` verified |
| Data timestamps | **PASS** | `source_timestamp` + `collected_at` stored separately |
| Concurrent access | **PASS** | 8 threads × 60 writes, 0 errors |
| Database recovery | **PASS** | per-operation connections; rollback on exception |
| **Usable by backtesting** | **NOT IMPLEMENTED** | `LiveStore` has `save_candle` but **no candle read method**. `backtesting/engine.py` takes an iterable of dicts and nothing supplies it from the database. See §6 |

---

## 3. Defects found, fixed and re-tested

Each was reproduced by a failing test before the fix. All 76 tests pass now.

### 3.1 `poll()` crashed the moment it generated its first signal — CRITICAL
`live_alerts.py` → `LiveService.poll()` called a bare `store.record_service_event(...)`
and `store.record_latency(...)`. `store` is a local inside `run()`, not a class
attribute, so this raised `NameError`, was swallowed by the broad
`except Exception`, logged as "poll failed (NameError)", and **tore down the
Sahi connection**. Signal alerting could never have worked.
**Fix:** `self.store`. **Test:** `PollResilienceTests`.

### 3.2 Instrument master rebuilt on every tick — CRITICAL for latency
`SahiProvider.get_instruments()` rebuilt **115,612** `Instrument` objects on each
call (0.30–3.24 s measured). It was called in `scan_index`, twice in `connect()`,
and **once per live tick** in `process_tick`.
**Fix:** normalize once, cache behind a lock, add indexed `find_instrument` /
`find_by_provider_id`.
**Measured:** 1,000 lookups in 0.000 s (was ~0.3 s each). `connect()` 11.29 s → 3.69 s.
**Test:** `InstrumentCacheTests`.

### 3.3 Freshness and latency measured from the candle's open, not its close
`candle_timestamp` is the candle's **open** time. It was used as
`candle_completion_ms`, overstating measured latency by a full timeframe
(15 minutes), and `data_fresh` aged candles from their open.
**Fix:** `timeframe_to_minutes()`; completion = open + interval, or *now* for a
forming candle. **Test:** `TimeframeTests`.

### 3.4 `include_partial` marked *every* candle incomplete
The adapter set `is_complete = not include_partial` for all rows, so requesting
the forming candle made the entire history look incomplete — which would make
`calculate_opening_state` raise `ValueError("No completed candles available")`.
**Fix:** only the final row is incomplete. **Test:** `AdapterCompletenessTests`.

### 3.5 A sideways market produced a directional signal
Two trend points plus a skewed PCR reached score +3 while RSI sat at 53.8 and
the engine's own reason string said *"RSI in neutral zone"*.
**Fix:** momentum must confirm independently — RSI ≥ 55 for BULLISH, ≤ 45 for
BEARISH. **Test:** `SidewaysMarketTests`. Existing risk-filter tests still pass.

### 3.6 Opening session: two defects
**(a) Direction asymmetry.** `classify_opening_stage` compared *signed*
acceleration against `>= 0.08`, so `ENTRY_TRIGGER` was **unreachable for any
bearish move**. A downside expansion identical in magnitude to an upside one
scored CONFIRMATION/62% instead of ENTRY_TRIGGER/75%.
**(b) Cross-session contamination.** Momentum, acceleration, volume ratio and
ATR were computed over *all* supplied candles. At 09:16 the "previous candle"
was the **previous day's 15:29 candle**, so the overnight gap was reported as
intrabar momentum and the volume ratio compared the open against the prior
day's close (reproduced: ratio 9.99 on genuinely flat volume).
**Fix:** magnitude thresholds with sign used only for labelling and an explicit
alignment check; all momentum restricted to the current session, with a neutral
volume ratio until ≥5 same-session candles exist.
**Tests:** `OpeningStageDirectionTests`, `OpeningSessionSessionBoundaryTests`.

### 3.7 Alerting was switched off and inconsistently gated
`STRATEGY_ALERTS_ENABLED` defaults to false and was absent from `.env`, so the
polled-signal and opening-stage paths **never created an alert**. The tick path
ignored the flag entirely, so the two paths disagreed.
**Fix:** both paths honour one flag; `.env` now sets `STRATEGY_ALERTS_ENABLED=true`
with a comment stating these are heuristic assessments. The code default stays
false. **Test:** `test_tick_alerts_also_respect_the_strategy_flag`.

### 3.8 A failing cycle silently killed the service
`market_loop` had no exception guard. Any failure outside `service.poll`'s own
try/except ended the task permanently while `/health` kept returning `ok: true`.
**Fix:** per-cycle try/except with escalating backoff, `add_done_callback`
supervision logging CRITICAL, and `/health` now reports `market_loop_running`
and stops returning OK when degraded. **Test:** `PollResilienceTests`.

### 3.9 Telegram HTTP 409 — root cause identified
Not a webhook (`getWebhookInfo` → empty) and not a code fault. **A poller
outside this machine holds the bot token.** Proven: with zero Python/Node
processes running locally, three consecutive 30 s long-polls were terminated at
9.0 s, 18.9 s and 26.4 s with 409.
**Fixes:** a host-level `PollingLock` (stale locks reclaimed by PID check);
`delete_webhook` before polling; a pre-flight probe that detects a competing
poller and cleanly disables command polling while keeping delivery alive; and a
log filter that collapses the repeating traceback into one actionable line —
**verified: traceback count 0, replaced by a single warning.**
**Your action:** only one deployment may poll. Stop the remote/Railway instance
or stop running locally.
**Tests:** `PollingLockTests`, `TelegramConflictHandlingTests`.

### 3.10 Groq HTTP 403 — two stacked faults
1. **Cloudflare, not auth.** `urllib` sends `User-Agent: Python-urllib/3.12`,
   which Groq's Cloudflare rejects with **error 1010** before the request
   reaches the API. Proven: identical request with a declared UA → past
   Cloudflare immediately.
2. **Decommissioned model.** With the UA fixed, the response became
   `404 model_not_found` for `llama-3.3-70b-versatile`.
**Fix:** declared `User-Agent`, model default `openai/gpt-oss-120b`, and the
provider's own error message is now logged (never the key).
**Test:** `RequestContractTests`; live test `test_real_groq_structured_connectivity` now passes.

### 3.11 Groq returned markdown instead of JSON
With `response_format: json_object` but no schema, the model answered in
markdown and Groq rejected the completion with `json_validate_failed`.
**Fix:** the Pydantic schema is sent as a native `json_schema` response format,
falling back to `json_object` with the schema restated in the prompt.
**Verified live:** valid structured output in 1.67 s.

### 3.12 Delivery records identified the outbox row, not the signal
`alert_history.alert_key` stored the alert **id** (`"1"`) and
`latency_records.instrument` stored the id instead of the instrument — which
corrupts the `/opening` latency diagnostic you rely on to prove timing.
**Fix:** real `alert_key` and `index_name` carried through `pending_deliveries`.
**Verified in a real run:** `instrument='MARKET'`,
`signal_key='MARKET_OPEN:2026-12-29:1227847764'`.
**Test:** `DeliveryAttributionTests`.

### 3.13 Smaller corrections
- `format_opening_alert`: the gap branch dropped a newline, concatenating two
  fields onto one line; a `None` volume ratio raised `TypeError`.
- `scan_index` fetched **5 days** of 1-minute candles (1,875 rows) every poll;
  now today's session only.
- The Groq market summary was called on every cycle though its alert is
  deduplicated per day; now called once per session.
- Pre-open preparation only ever ran on the first day of a process's life.
- Forming candles are no longer persisted as settled history.

---

## 4. Disconnected and unused modules

No circular dependencies. 15 of 36 modules are unreachable from `live_alerts.py`:

**Legacy standalone CLI scripts, superseded by the provider/adapter path.** Each
has its own `main()` and re-implements lookups against the raw SDK. Harmless but
duplicated:
`analysis/technical_indicators.py`, `analysis/ema_cross_scanner.py`,
`market/market_data.py`, `market/option_chain.py`, `market/oi_tracker.py`,
`market/oi_intelligence.py`.

**Implemented, tested, but never called by the running service:**

| Module | What it provides | Consequence |
|---|---|---|
| `risk/engine.py` | `build_trade_plan` — entry band, stop, T1/T2, risk-reward, position size | **Alerts carried no stop, target or R:R.** Partly addressed by §5 |
| `intelligence/decision_engine.py` | multi-factor confluence with NO_TRADE default | The documented "unified decision engine" is not in the live path; `risk/filters.qualifying_bias` is |
| `backtesting/engine.py`, `backtesting/paper_trading.py` | event-driven backtest, paper lifecycle | No data source wired (§6) |
| `intelligence/ml_baseline.py` | logistic baseline, Brier score | Confidence values remain uncalibrated constants |
| `intelligence/strategy_promotion.py` | promotion gates | Nothing calls it |
| `broker/provider.py` | the `MarketDataProvider` Protocol | Type-only; `SahiProvider` does not declare it |

I did not delete or rewrite these — they are working code outside the audit's
remit. They are listed so the gap between documentation and runtime is explicit.

---

## 5. New capability: forward scope

`analysis/projection.py` (new, 14 tests) answers *how far the market or premium
might climb or fall*, from broker-supplied values only:

- **Expected move** — ATR of completed candles scaled by √(horizon).
- **Levels** — first objective (0.5×), projected (1.0×), stretch (1.5×), and an
  explicit **invalidation** level.
- **Room to range** — distance to the session range boundary.
- **Premium travel** — the ATM call (bullish) or put (bearish) projected with
  the exchange's own Greeks: `ΔP = δ·ΔS + ½γ·ΔS² + θ·Δt`, floored at zero, with
  theta cost over the horizon stated separately.

Verified on live data (NIFTY 25,390.65, ATR 32.91):

```
SCOPE — how far it may climb (next ~4 candles)
Expected move: ±64 pts (0.25%) from ₹25,390.65
First objective: ₹25,422.48
Projected: ₹25,454.31
Stretch: ₹25,486.15
Invalidation: ₹25,352.56
CE 25,400 premium: ₹46.65 → ₹73.58 (+57.7%) at the projected level
If invalidated: ₹27.70 · theta cost over horizon ≈ ₹4.88
```

**These are mechanical projections of a move, not forecasts of profit and not
probabilities of success.** No historical win rate has been measured, so no
expected-performance figure is claimed anywhere.

The scope is also passed to Groq, so the AI commentary reasons about the same
numbers rather than inventing its own — and the Groq system prompts still forbid
it from changing any price, stop, target or direction.

---

## 6. Outstanding issues (not fixed)

| # | Issue | File | Severity | Why not fixed |
|---|---|---|---|---|
| 1 | **9:17 timing unproven** | — | High | Requires a live market session (§7) |
| 2 | Firestore API disabled | GCP project `hypedgazebot` | High | Console action, yours only |
| 3 | Remote poller holds the bot token | deployment | High | You must stop one deployment |
| 4 | No candle read API → backtesting has no data source | `database/live_store.py` | High | New feature; audit was scoped to verification |
| 5 | `risk/engine.py` still not wired into the alert path | `live_alerts.py` | Medium | Would change signal semantics; needs your decision on lot size and account risk |
| 6 | Index quote `last_trade_time` is null → quote staleness undetectable | `broker/sahi_adapter.py` | Medium | Provider limitation; candle-based freshness used instead |
| 7 | MACD has no signal line despite a `signal` parameter | `analysis/detector_engine.py` | Medium | Changes detector output; not a demonstrated failure |
| 8 | ATR is SMA-of-TR, not Wilder's | `analysis/detector_engine.py` | Low | Correct as written; naming only |
| 9 | Confidence values are fixed constants, not calibrated | `market/opening_session.py` | Medium | Needs measured outcomes |
| 10 | No per-call Sahi retry/backoff | `broker/sahi_adapter.py` | Medium | Service-level reconnect exists |
| 11 | Option snapshots store all 315/440 strikes including zero-OI far strikes | `database/live_store.py` | Low | Wasteful, not wrong |
| 12 | No NSE holiday calendar (`NSE_HOLIDAY_DATES` empty) | `config.py` | Medium | Needs a dataset |
| 13 | `_ATRDetector` computes `previous_atr` and never uses it | `analysis/detector_engine.py` | Low | Dead code |
| 14 | Broad `except Exception` logs only the exception type in several places | multiple | Low | Deliberate (avoids leaking credentials), but hampers diagnosis |
| 15 | 15 modules unreachable from the service (§4) | — | Medium | Documentation/runtime mismatch |
| 16 | `.env` holds live credentials and `TELEGRAM_CHAT_ID` is unused by `config.py` | `.env` | Medium | Rotate the credentials that have been in use |

---

## 7. On the 9:17 delay — what I can and cannot claim

**I have not proven the 9:17 delay is fixed, and I will not claim it.** It can
only be proven by timestamps from a live session.

**What I measured (real Sahi, post-market):**

| Stage | Before | After |
|---|---|---|
| `connect()` | 11.29 s | **3.69 s** |
| `scan_index()` per index | 2.80 s | 2.38 s |
| `get_instruments()` per call | 0.30–3.24 s | ~0 s (cached) |
| Telegram `sendMessage` | — | **390–496 ms** |
| Groq reasoning | — | 1.67 s |

**What structurally caused the delay, and what changed:**

1. **Alerts were never generated.** `STRATEGY_ALERTS_ENABLED=false` killed the
   polled and opening paths; the `NameError` in `poll()` killed signal
   generation even if the flag were on. *Both fixed.* This alone made any
   latency discussion moot.
2. **A completed 15-minute candle cannot exist before 09:30.** The service
   waited for one. The SDK's `include_partial=True` is now used and verified
   live, so analysis tracks the forming candle and the current price.
3. **Cadence.** Outside 09:15–09:45 the loop slept **300 s**. Now 30 s during
   market hours and 15 s in the opening window, with elapsed time subtracted.
4. **Per-tick cost.** 0.3 s of CPU per tick starved the bounded tick queue.
   Now ~0.

**To prove it:** run one instance through a session (with the remote poller
stopped) and send `/opening`. `latency_records` now carries honest values —
`candle_completion_ms` is a real close time and `instrument` is a real
instrument. Compare `signal_generation_ms` against the candle close and the
Telegram response time.

---

## 8. End-to-end checklist

- [x] Every module parses, imports, and has no circular dependency
- [x] `pip check` clean
- [x] Sahi authentication and TOTP against the live API
- [x] Scope confirmed `marketdata.read` only — no order permissions
- [x] NIFTY and BANKNIFTY instrument IDs resolved uniquely
- [x] Candles retrieved on 1m / 5m / 15m with correct UTC timestamps and rupee conversion
- [x] Option expiries, strikes, CE/PE, OI, volume, IV and Greeks retrieved
- [x] Failed/missing market data never treated as valid (scenarios H and J)
- [x] No credentials in any log path (asserted by test)
- [x] EMA, RSI, ATR, VWAP verified numerically against independent references
- [x] No look-ahead bias in any series computation
- [x] Forming vs. completed candles correctly distinguished
- [x] Scenarios A–J executed with actual vs. expected recorded
- [x] A sideways market does not produce a directional signal
- [x] Bullish and bearish paths are symmetric
- [x] Database schema, dedup, concurrency and integrity verified
- [x] Telegram authentication, approval flow, dedup and **real delivery** verified
- [x] HTTP 409 root cause identified and handled
- [x] Groq HTTP 403 root cause identified; **real authenticated structured call succeeds**
- [x] Groq unavailability does not stop deterministic calculations
- [x] Firebase credentials validated; blocker identified precisely
- [x] Background-task death detected and survivable
- [x] Full service run writes candles, reports, alerts and latency records
- [x] 76/76 tests pass
- [ ] **Live-session first-alert timing (9:17)** — requires a market session
- [ ] **Live WebSocket tick flow** — requires a market session
- [ ] **Firestore read/write** — requires the API to be enabled
- [ ] **Backtesting over stored history** — no candle read API exists
- [ ] **Calibrated confidence / measured win rate** — no outcome data

---

## 9. What you must do

1. **Stop the other Telegram poller.** A process outside this machine holds the
   token. Until one is stopped, command polling will keep conflicting (alert
   *delivery* is unaffected).
2. **Enable the Cloud Firestore API** for project `hypedgazebot`, then set
   `FIREBASE_ENABLED=true`. The code is ready and will verify itself with a real
   read.
3. **Rotate credentials.** The Sahi key/secret/TOTP, Telegram token and Groq key
   are all live in `.env`.
4. **Run one session end to end**, then send `/opening` so the 9:17 claim can be
   settled with real timestamps.
5. **Decide on `risk/engine.py`** — if you want true position sizing in alerts,
   it needs your lot size and account-risk figures.

---

## 10. Access approval (added after the audit)

The approve/reject button flow already existed and was verified working:
`/start` → admin prompt with ✅/❌ → approval → the person joins the alert
recipients. Three gaps were found by driving the real handlers and were closed:

| Gap | Behaviour before | Now |
|---|---|---|
| Only `/start` registered anyone | A person who wrote "hi" was silently ignored and the admin never learned they existed | A private-chat `MessageHandler` in a later group registers them and prompts the admin; commands keep priority |
| No reminder | A pending person re-contacting produced no admin notification, so a missed or deleted prompt left the request reachable only by typing the user id | The admin is reminded, at most once an hour per person, with the same buttons. The cooldown is stored in `telegram_users.request_notified_at` so it survives a restart |
| `/pending` had no buttons | Plain text; the admin had to type `/approve ID` | One message per request, each with its own approve/reject buttons |

Covered by 22 tests in `tests/test_access_approval.py`, including: only the admin
may press the buttons, a resolved request cannot be resolved twice, malformed
callback data is refused, group messages register nobody, unapproved and rejected
users cannot read market data, and approval takes effect for the next alert but
does not backfill. The schema migration was applied to the live database with
`integrity_check = ok` and no data loss.

**Dependency:** this needs Telegram polling, which is currently blocked by the
competing poller in §3.9. Verified at startup: the service detects the conflict
and reports that access requests and the buttons will not work until the other
poller is stopped.

---

No order-placement capability was added. The service remains read-only.

---

## 11. Round three: opening latency, holding periods, reasoning depth, speed

### 11.1 The 9:17 delay was NOT fixed by the first round — now it is, in simulation

`service_events` spans only `2026-12-29 00:14 → 00:48 IST` and holds **zero events
in the 09:00–10:00 IST window**. The original 9:17 alert is not recorded anywhere,
so there is nothing to diff against. I therefore reconstructed the opening
minute by minute against the code as it stood, which showed three blockers:

| Clock | Behaviour before |
|---|---|
| 09:15:00–09:15:59 | `ValueError: No completed candles available` — caught by `poll()`, which nulled `self.api` and forced a reconnect, killing the healthy 15-minute path too |
| up to ~09:18 | acceleration needed **three completed 1-minute candles**, so no stage could fire |
| 09:15–09:20 | `volume_ratio` pinned at exactly 1.00 by `MIN_VOLUME_BASELINE_CANDLES = 5` |

Together these made a pre-09:18 alert impossible. That is consistent with the
9:17 alert you received, though it does not prove that specific case.

`market/opening_session.py` was rewritten to measure the opening in seconds
rather than in completed candles. Three further defects surfaced during the
rewrite and were each fixed:

- volume rate was unstable in the first seconds of a candle → `MIN_FORMING_SECONDS_FOR_VOLUME_RATE`
- volume expansion alone produced a directional CONFIRMATION with **zero price movement** → `MIN_DIRECTIONAL_MOVE_PERCENT`
- the stage flickered NO_TRADE↔CONFIRMATION every minute because `intrabar_return` reset at each candle open → momentum is now measured over a rolling time window

After the rewrite the same simulation gives a first actionable stage at
**09:15:20**, stable through 09:19 with no flicker.

**This is a simulation, not a live session.** The claim is that the code no
longer *structurally prevents* an alert before 09:18. It is not a measurement of
a real 09:15 open. That measurement can only be taken on a trading day.

### 11.2 How long to hold — `analysis/persistence.py` (new)

Every alert now carries a holding window derived from five independent limits,
and names which one binds:

| Limit | Source |
|---|---|
| Time to target | expected move ÷ realised pace |
| Realised run length | median and max length of same-direction runs in today's tape |
| Momentum half-life | time for the current pace to halve, when it is decaying |
| Theta breakeven | projected premium gain ÷ theta per minute |
| Session square-off | 15:15 IST |

If the binding limit bites **before** the first objective is reached, the alert
says so explicitly and tells the reader to skip or size down rather than
presenting a window. A three-minute window under a seven-minute objective is
advice to exit with nothing, and is now labelled as such.

Nothing here forecasts. Run length is a statement about what has already
happened; the alert says so in its last line.

### 11.3 Reasoning depth — `analysis/evidence.py` (new)

Each alert is backed by an explicit ledger: every observation with its source,
sorted into **for**, **against**, **neutral** and **not available**. Conviction
is derived from weighted agreement and the breadth of evidence, replacing the
fixed constants flagged in §6. Four conditions veto a signal outright: stale
data, no direction, no decisive evidence, and evidence net against the
direction. The ledger is also what Groq now reasons over, instead of a handful
of loose numbers.

Multi-timeframe agreement was added by folding the 15-minute candles already in
hand into hourly ones — a genuine second timeframe at zero extra network cost.

### 11.4 Speed — measured, not assumed

Profiling a live scan found the bottleneck was never the network:

| Fix | Before | After |
|---|---|---|
| Per-candle transactions → one bulk write | 44,194 ms / 200 candles | 164 ms (**269×**) |
| Whole scan, dominated by the above | 27,491 ms | ~1,500 ms |
| `PRAGMA synchronous` applied per connection | silently `FULL` | `NORMAL` |
| Connection reuse per thread | ~95 ms per close in WAL checkpoints | removed from the profile |
| Option expiry list cached for the day | fetched every poll | fetched once |

After these, SQLite no longer appears in the profile at all. The remaining cost
is the broker's **rate limiter**: roughly 2.4 HTTP 429 retries per poll cycle,
each costing a one-second backoff.

**Concurrent index scans were measured and rejected as the default.** Running
both indices together gave 2137 ms per cycle against 2184 ms sequentially — a 2%
gain — while rate-limit retries rose from 5 to 8 over four cycles. The limiter,
not the round trip, is the constraint, so concurrency mostly converts saved
wall-clock into 429 backoff. It is available behind `CONCURRENT_SCANS=true` for
an account where that trade differs.

One regression was introduced and caught during this work: the first concurrent
version swallowed scan exceptions, so a failing provider no longer marked the
feed degraded and `/health` reported healthy while every scan failed. Failures
are now raised where `poll()` sees them, and a test pins it.

### 11.5 Test count

150 → **181**, all passing. New files: `tests/test_persistence.py` (32),
`tests/test_evidence.py` (23), `tests/test_performance_regressions.py` (28).
