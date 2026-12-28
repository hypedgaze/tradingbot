"""Read-only Sahi market monitor with gated Telegram alerts.

Run from the project root with: python live_alerts.py
This application never invokes broker order endpoints.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from broker.sahi_auth import connect_sahi
from broker.sahi_adapter import SahiProvider
from market.derivatives_intelligence import analyze_derivatives
from analysis.detector_engine import build_default_registry
from config import (
    MARKET_TIME_ONLY,
    POLL_INTERVAL_SECONDS,
    TELEGRAM_ADMIN_ID,
    TELEGRAM_BOT_TOKEN,
    DATABASE_PATH,
    GROQ_API_KEY,
    GROQ_MODEL,
    NEWS_RSS_FEEDS,
    NEWS_POLL_INTERVAL_SECONDS,
    FIREBASE_ENABLED,
    FIREBASE_PROJECT_ID,
    FIREBASE_CREDENTIALS_JSON,
    FIREBASE_CREDENTIALS_PATH,
    NSE_HOLIDAY_DATES,
    DATABASE_URL,
    REDIS_URL,
    GROQ_TIMEOUT_SECONDS,
    GROQ_MAX_RETRIES,
    GROQ_REQUESTS_PER_MINUTE,
    GROQ_INPUT_COST_PER_MILLION,
    GROQ_OUTPUT_COST_PER_MILLION,
    TELEGRAM_POLLING_MODE,
    STRATEGY_ALERTS_ENABLED,
)
from database.live_store import LiveStore
from database.firebase_adapter import FirebaseMirror
from database.postgres_adapter import PostgresMirror
from cache.redis_adapter import RedisAdapter
from intelligence.groq_client import GroqClient
from intelligence.groq_news import GroqNewsExtractor
from intelligence.news_ingestion import article_hash, fetch_rss_feed
from market.contracts import QuoteTick, utcnow
from intelligence.market_engine import (
    INDICES,
    LOOKBACK_DAYS,
    TIMEFRAME,
    analyse_ema,
    analyse_oi,
    calculate_market_score,
)
from risk.filters import qualifying_bias
from telegram_bot import build_application, deliver_pending_alerts

DB_PATH = DATABASE_PATH
IST = ZoneInfo("Asia/Kolkata")
MIN_POLL_SECONDS = 30
CANDLE_STALE_MINUTES = 40

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logging.getLogger("telegram.ext").setLevel(logging.WARNING)
logger = logging.getLogger("fno.live")


class LiveService:
    def __init__(self, store: LiveStore, status: dict[str, str], tick_callback=None, firebase=None, postgres=None, groq_client=None):
        self.store = store
        self.status = status
        self.tick_callback = tick_callback
        self.firebase = firebase
        self.postgres = postgres
        self.groq_client = groq_client
        self.api = None
        self.provider = None
        self.feed = None
        self.feed_thread = None
        self.feed_failed = False
        self.instruments: list[dict] = []
        self.instrument_names: dict[int, str] = {}
        self.latest_reports: dict[str, dict] = {}
        self.last_tick_bias: dict[str, str] = {}

    def _stop_feed(self) -> None:
        if self.feed is not None:
            try:
                self.feed.stop()
            except Exception as error:
                logger.warning("Feed stop failed (%s).", type(error).__name__)
            self.feed = None

    def connect(self) -> bool:
        self._stop_feed()
        self.api = connect_sahi()
        if self.api is None:
            self.status["feed"] = "disconnected"
            return False
        try:
            self.provider = SahiProvider(self.api)
            instruments = self.provider.get_instruments()
            self.instruments = [
                {
                    "id": instrument.provider_instrument_id,
                    "company_name": (
                        "Nifty 50" if instrument.canonical_symbol == "NIFTY"
                        else "Nifty Bank" if instrument.canonical_symbol == "BANKNIFTY"
                        else instrument.provider_symbol
                    ),
                }
                for instrument in instruments
            ]
        except Exception as error:
            logger.error("Instrument master load failed (%s).", type(error).__name__)
            self.status["feed"] = "disconnected"
            self.api = None
            return False
        self.status["feed"] = "connected"
        logger.info("Sahi connected; instrument master loaded.")
        self.instrument_names = {}
        for index_name, company_name in INDICES.items():
            item = next((row for row in self.instruments if row.get("company_name") == company_name), None)
            if item:
                self.instrument_names[int(item["id"])] = index_name
        if self.tick_callback and self.instrument_names:
            try:
                from sahiapi import SahiFeed

                self.feed = SahiFeed(self.api)
                self.feed.subscribe_quote(list(self.instrument_names), self.tick_callback)
                self.feed_thread = threading.Thread(
                    target=self._consume_feed,
                    name="sahi-marketdata-consumer",
                    daemon=True,
                )
                self.feed_thread.start()
                logger.info("Subscribed to live index quote ticks.")
            except Exception as error:
                logger.error("Live tick stream could not start (%s).", type(error).__name__)
                self.feed = None
                self.status["feed"] = "degraded"
        return True

    def _consume_feed(self) -> None:
        try:
            if self.feed is not None:
                self.feed.consume()
        except Exception as error:
            logger.error("Live tick stream ended (%s).", type(error).__name__)
            self.status["feed"] = "degraded"
            self.feed_failed = True

    def process_tick(self, data: dict, meta: dict) -> None:
        if MARKET_TIME_ONLY and not market_is_open():
            return
        if meta.get("type") == "error":
            logger.warning("Sahi rejected a live feed subscription.")
            self.status["feed"] = "degraded"
            return
        if meta.get("type") != "quote_tick":
            return
        self.status["last_tick"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        self.status["feed"] = "live"
        index_name = self.instrument_names.get(meta.get("instrument_id"))
        if not index_name:
            return
        baseline = self.latest_reports.get(index_name)
        tick_price = data.get("last_trade_price")
        if baseline is None or tick_price is None or not baseline.get("data_fresh"):
            return
        tick_price = float(tick_price) / 100
        instrument = None
        if self.provider is not None:
            instrument = next(
                (
                    item for item in self.provider.get_instruments()
                    if item.provider_instrument_id == str(meta.get("instrument_id"))
                ),
                None,
            )
        if instrument is not None:
            now = utcnow()
            self.store.save_quote_tick(QuoteTick(
                instrument=instrument,
                source_timestamp=now,
                collected_at=now,
                ltp=tick_price,
                bid=float(data["bid_price"])/100 if data.get("bid_price") is not None else None,
                ask=float(data["ask_price"])/100 if data.get("ask_price") is not None else None,
                volume=int(data["volume"] or 0) if data.get("volume") is not None else None,
                open_interest=int(data["open_interest"] or 0) if data.get("open_interest") is not None else None,
                source="sahi_websocket",
            ))
        ema21 = baseline.get("ema21")
        if ema21 is None:
            return
        old_price_score = 1 if baseline["price"] > ema21 else (-1 if baseline["price"] < ema21 else 0)
        new_price_score = 1 if tick_price > ema21 else (-1 if tick_price < ema21 else 0)
        live_report = dict(baseline)
        live_report["price"] = tick_price
        live_report["score"] = baseline["score"] - old_price_score + new_price_score
        live_report["bias"] = qualifying_bias(live_report)
        old_bias = self.last_tick_bias.get(index_name, baseline["bias"])
        self.last_tick_bias[index_name] = live_report["bias"]
        if live_report["bias"] == old_bias or live_report["bias"] == "NEUTRAL / MIXED":
            return
        live_report["trigger"] = "live quote tick"
        live_report["captured_at"] = datetime.now(IST).isoformat(timespec="seconds")
        if self.groq_client:
            explanation = self.groq_client.explain_signal({
                "instrument": index_name,
                "direction": live_report["bias"],
                "price": live_report["price"],
                "ema9": live_report["ema9"],
                "ema21": live_report["ema21"],
                "rsi": live_report["rsi"],
                "score": live_report["score"],
                "pcr": live_report["pcr"],
                "data_fresh": live_report["data_fresh"],
                "oi_available": live_report["oi_available"],
            })
            if explanation:
                live_report["groq_explanation"] = explanation
        key = f"{index_name}:{baseline['candle_timestamp']}:{live_report['bias']}"
        alert_id = self.store.create_alert(key, index_name, self.format_alert(live_report))
        if alert_id is not None:
            logger.info("Live tick changed %s bias to %s.", index_name, live_report["bias"])

    def _refresh_if_expired(self) -> None:
        if self.feed_failed:
            logger.info("Reconnecting after live tick stream failure.")
            self.feed_failed = False
            self.api = None
            self.connect()
            return
        expiry = getattr(self.api, "token_expires_at", None)
        if expiry is None:
            return
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc) + timedelta(minutes=2):
            logger.info("Sahi token is expired or near expiry; reconnecting.")
            self.api = None
            self.connect()

    def scan_index(self, index_name: str, company_name: str) -> dict | None:
        if self.api is None:
            return None
        canonical_symbol = "NIFTY" if index_name == "NIFTY" else "BANKNIFTY"
        instrument = next(
            (
                item for item in self.provider.get_instruments()
                if item.canonical_symbol == canonical_symbol
            ),
            None,
        )
        if instrument is None:
            logger.warning("Instrument missing for %s.", index_name)
            return None

        instrument_id = int(instrument.provider_instrument_id)
        now = datetime.now(timezone.utc)
        normalized_candles = self.provider.get_candles(
            instrument,
            TIMEFRAME,
            now - timedelta(days=LOOKBACK_DAYS),
            now,
        )
        candles = [
            [
                int(candle.source_timestamp.timestamp() * 1000),
                candle.open * 100,
                candle.high * 100,
                candle.low * 100,
                candle.close * 100,
                candle.volume,
            ]
            for candle in normalized_candles
        ]
        if not candles:
            logger.warning("No candle data for %s.", index_name)
            return None
        candles = sorted(candles, key=lambda candle: candle[0])
        latest_candle = candles[-1]
        candle_time = datetime.fromtimestamp(latest_candle[0] / 1000, timezone.utc)
        age_minutes = (now - candle_time).total_seconds() / 60
        data_fresh = (
            candle_time.astimezone(IST).date() == now.astimezone(IST).date()
            and 0 <= age_minutes <= CANDLE_STALE_MINUTES
        )
        if len(candles) < 60:
            logger.warning("Insufficient candle history for %s (%d).", index_name, len(candles))
            return None

        detector_candles = [
            {
                "open": candle.open,
                "high": candle.high,
                "low": candle.low,
                "close": candle.close,
                "volume": candle.volume,
            }
            for candle in normalized_candles
        ]
        for candle in normalized_candles:
            self.store.save_candle(candle)
        detections = build_default_registry().run(detector_candles)
        self.store.save_detections(
            canonical_symbol,
            TIMEFRAME,
            int(latest_candle[0]),
            detections,
        )

        technical = analyse_ema(candles)
        expiries = self.provider.get_option_expiries(instrument)
        expiry = expiries[0] if expiries else None
        chain = self.provider.get_option_chain(instrument, expiry) if expiry else None
        oi = None
        if chain:
            self.store.save_option_chain(chain)
            derivatives = analyze_derivatives(chain)
            oi = {
                "expiry": derivatives.expiry,
                "call_oi": derivatives.call_oi,
                "put_oi": derivatives.put_oi,
                "pcr": derivatives.pcr,
                "call_wall": {"strike": derivatives.call_wall, "oi": 0},
                "put_wall": {"strike": derivatives.put_wall, "oi": 0},
            }
        score, reasons = calculate_market_score(technical, oi)
        price = float(technical["price"])
        pcr = oi.get("pcr") if oi else None
        expiry = str(oi["expiry"]) if oi else ""
        ce_change = derivatives.call_oi_change if chain else 0
        pe_change = derivatives.put_oi_change if chain else 0
        report = {
            "index_name": index_name,
            "candle_timestamp": int(latest_candle[0]),
            "candle_time_ist": candle_time.astimezone(IST).isoformat(timespec="minutes"),
            "captured_at": datetime.now(IST).isoformat(timespec="seconds"),
            "price": price,
            "ema9": float(technical["ema9"]) if technical["ema9"] is not None else None,
            "ema21": float(technical["ema21"]) if technical["ema21"] is not None else None,
            "rsi": float(technical["rsi"]) if technical["rsi"] is not None else None,
            "pcr": float(pcr) if pcr is not None else None,
            "expiry": expiry or None,
            "call_wall": oi["call_wall"]["strike"] if oi else None,
            "put_wall": oi["put_wall"]["strike"] if oi else None,
            "call_oi_change": ce_change if chain else None,
            "put_oi_change": pe_change if chain else None,
            "score": int(score),
            "reasons": reasons,
            "data_fresh": data_fresh,
            "oi_available": oi is not None,
        }
        report["bias"] = qualifying_bias(report)
        report["news_events"] = self.store.latest_news_events(10)
        return report

    def poll(self) -> None:
        self._refresh_if_expired()
        if self.api is None and not self.connect():
            return
        for index_name, company_name in INDICES.items():
            try:
                previous = self.store.latest_report(index_name)
                report = self.scan_index(index_name, company_name)
                if report is None:
                    continue
                self.status["last_poll"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
                self.status["last_data"] = "fresh" if report["data_fresh"] else "stale"
                self.latest_reports[index_name] = report
                inserted = self.store.save_report(report)
                if not inserted:
                    continue
                if self.firebase:
                    self.firebase.write(
                        "market_reports",
                        f"{index_name}:{report['candle_timestamp']}",
                        report,
                    )
                if self.postgres:
                    self.postgres.write_json(
                        "market_reports",
                        f"{index_name}:{report['candle_timestamp']}",
                        report,
                    )
                self.last_tick_bias[index_name] = report["bias"]
                if (
                    STRATEGY_ALERTS_ENABLED
                    and report["bias"] in {"BULLISH", "BEARISH"}
                    and report["data_fresh"]
                    and report["oi_available"]
                    and (previous is None or previous.get("bias") != report["bias"])
                ):
                    if self.groq_client:
                        explanation = self.groq_client.explain_signal({
                            "instrument": report["index_name"],
                            "direction": report["bias"],
                            "price": report["price"],
                            "ema9": report["ema9"],
                            "ema21": report["ema21"],
                            "rsi": report["rsi"],
                            "score": report["score"],
                            "pcr": report["pcr"],
                            "supporting_reasons": report["reasons"],
                            "data_fresh": report["data_fresh"],
                            "oi_available": report["oi_available"],
                        })
                        if explanation:
                            report["groq_explanation"] = explanation
                    alert_key = f"{index_name}:{report['candle_timestamp']}:{report['bias']}"
                    alert_id = self.store.create_alert(
                        alert_key, index_name, self.format_alert(report)
                    )
                    if alert_id is not None:
                        logger.info("New %s assessment queued for %s.", report["bias"], index_name)
                logger.info(
                    "%s price=%.2f score=%+d bias=%s fresh=%s",
                    index_name, report["price"], report["score"], report["bias"], report["data_fresh"],
                )
            except Exception as error:
                logger.error("%s poll failed (%s).", index_name, type(error).__name__)
                self.status["feed"] = "degraded"
                # Recreate the authenticated client on the next cycle after any
                # broker failure; the SDK does not refresh expired tokens itself.
                self._stop_feed()
                self.api = None

    @staticmethod
    def format_alert(report: dict) -> str:
        emoji = "📈 🟢" if report["bias"] == "BULLISH" else "📉 🔴" if report["bias"] == "BEARISH" else "⚖️ 🟡"
        pcr_line = f"PCR: {report['pcr']:.3f}" if report["pcr"] is not None else "PCR: unavailable"
        oi_line = (
            f"Call/Put OI walls: {report['call_wall']:.0f} / {report['put_wall']:.0f}"
            if report["call_wall"] is not None and report["put_wall"] is not None
            else "OI walls: unavailable"
        )
        return (
            f"F&O INTELLIGENCE {emoji} — {report['index_name']} {report['bias']}\n"
            f"15-minute assessment · {report['candle_time_ist']} IST"
            f" · {report.get('trigger', 'completed candle')}\n"
            f"Underlying: ₹{report['price']:.2f}\n"
            f"EMA 9/21: ₹{report['ema9']:.2f} / ₹{report['ema21']:.2f}\n"
            f"RSI 14: {report['rsi']:.1f} | Score: {report['score']:+d}/4\n"
            f"{pcr_line}\n{oi_line}\n"
            + (
                f"\nAI context: {report['groq_explanation'].headline}\n"
                f"{report['groq_explanation'].explanation}\n"
                if report.get("groq_explanation") else ""
            )
            + "\n"
            "Informational market assessment, not a trade recommendation. "
            "No orders are placed. Validate data and manage risk independently."
        )


def market_is_open(now: datetime | None = None) -> bool:
    now = (now or datetime.now(IST)).astimezone(IST)
    if now.weekday() >= 5:
        return False
    if now.strftime("%Y-%m-%d") in NSE_HOLIDAY_DATES:
        return False
    market_open = now.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = now.replace(hour=15, minute=30, second=0, microsecond=0)
    return market_open <= now <= market_close


async def run() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in the local .env before starting the service.")
    if not TELEGRAM_ADMIN_ID:
        raise RuntimeError("Set TELEGRAM_ADMIN_ID in the local .env before starting the service.")
    if not str(TELEGRAM_ADMIN_ID).isdigit():
        raise RuntimeError("TELEGRAM_ADMIN_ID must be the administrator's numeric Telegram user ID.")
    if str(TELEGRAM_ADMIN_ID) == str(os.getenv("TELEGRAM_CHAT_ID", "")):
        logger.info("Administrator ID equals the legacy TELEGRAM_CHAT_ID value; using it explicitly.")
    if POLL_INTERVAL_SECONDS < MIN_POLL_SECONDS:
        raise RuntimeError(f"POLL_INTERVAL_SECONDS must be at least {MIN_POLL_SECONDS}.")

    store = LiveStore(DB_PATH)
    firebase = FirebaseMirror(
        enabled=FIREBASE_ENABLED,
        project_id=FIREBASE_PROJECT_ID,
        credentials_json=FIREBASE_CREDENTIALS_JSON,
        credentials_path=FIREBASE_CREDENTIALS_PATH,
    )
    postgres = PostgresMirror(DATABASE_URL)
    redis = RedisAdapter(REDIS_URL)
    store.register_user(str(TELEGRAM_ADMIN_ID), None, "Administrator", approved=True)
    status = {"feed": "starting", "last_poll": "never", "last_data": "unknown", "last_tick": "never"}
    loop = asyncio.get_running_loop()
    tick_queue: asyncio.Queue[tuple[dict, dict]] = asyncio.Queue(maxsize=100)

    def on_tick(data: dict, meta: dict) -> None:
        def enqueue() -> None:
            if tick_queue.full():
                try:
                    tick_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            tick_queue.put_nowait((data, meta))
        loop.call_soon_threadsafe(enqueue)

    def record_groq_usage(usage, estimated_cost):
        store.record_groq_usage(
            GROQ_MODEL,
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
            estimated_cost,
        )

    groq_client = GroqClient(
        api_key=GROQ_API_KEY,
        model=GROQ_MODEL,
        timeout_seconds=GROQ_TIMEOUT_SECONDS,
        max_retries=GROQ_MAX_RETRIES,
        requests_per_minute=GROQ_REQUESTS_PER_MINUTE,
        input_cost_per_million=GROQ_INPUT_COST_PER_MILLION,
        output_cost_per_million=GROQ_OUTPUT_COST_PER_MILLION,
        usage_callback=record_groq_usage,
    )
    service = LiveService(store, status, on_tick, firebase, postgres, groq_client)

    def status_text() -> str:
        return (
            f"Sahi feed: {status['feed']}\n"
            f"Last poll: {status['last_poll']}\n"
            f"Last live tick: {status['last_tick']}\n"
            f"Latest data: {status['last_data']}\n"
            f"Strategy alerts enabled: {STRATEGY_ALERTS_ENABLED}\n"
            f"Polling interval: {POLL_INTERVAL_SECONDS}s"
        )

    application = build_application(TELEGRAM_BOT_TOKEN, store, str(TELEGRAM_ADMIN_ID), status_text, firebase)
    await application.initialize()
    await application.start()
    if application.updater is None:
        raise RuntimeError("Telegram polling updater is unavailable.")

    should_poll = (
        TELEGRAM_POLLING_MODE == "true"
        or (TELEGRAM_POLLING_MODE == "auto" and bool(os.getenv("RAILWAY_ENVIRONMENT")))
    )
    if not should_poll:
        logger.info("Telegram polling disabled. Set TELEGRAM_POLLING_MODE=true to enable this instance.")
    else:
        await asyncio.sleep(5)
        await application.updater.start_polling(
            poll_interval=10.0,
            timeout=10,
            drop_pending_updates=True,
            bootstrap_retries=-1,
            allowed_updates=["message", "callback_query"],
        )
        logger.info("Telegram bot polling started. Market orders are not enabled by this service.")

    async def healthcheck(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=3)
            while await asyncio.wait_for(reader.readline(), timeout=3) not in (b"\r\n", b"\n", b""):
                pass
            path = request_line.split(b" ")[1] if len(request_line.split(b" ")) > 1 else b"/"
            if path not in (b"/health", b"/healthz"):
                status_code, payload = 404, {"ok": False}
            else:
                status_code = 200
                payload = {
                    "ok": True,
                    "feed": status["feed"],
                    "last_poll": status["last_poll"],
                    "last_tick": status["last_tick"],
                    "last_data": status["last_data"],
                }
            body = json.dumps(payload, separators=(",", ":")).encode()
            reason = "OK" if status_code == 200 else "Not Found"
            headers = (
                f"HTTP/1.1 {status_code} {reason}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
            )
            writer.write(headers.encode() + b"Connection: close\r\n\r\n" + body)
            await writer.drain()
        except (asyncio.TimeoutError, IndexError, ValueError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    port = int(os.getenv("PORT", "8080"))
    health_server = await asyncio.start_server(healthcheck, "0.0.0.0", port)
    logger.info("Health endpoint listening on port %d.", port)

    async def market_loop() -> None:
        session_open_alert_date = None
        while True:
            if not MARKET_TIME_ONLY or market_is_open():
                today = datetime.now(IST).strftime("%Y-%m-%d")
                if session_open_alert_date != today:
                    session_open_alert_date = today
                    store.create_alert(
                        f"MARKET_OPEN:{today}",
                        "MARKET",
                        "🔔 MARKET OPEN — Indian cash market session is open.\n"
                        "The bot is monitoring NIFTY 50 and BANK NIFTY live. "
                        "Only validated, risk-gated setup alerts will be sent.",
                    )
                    await deliver_pending_alerts(application, store, firebase)
                await asyncio.to_thread(service.poll)
                if groq_client.configured:
                    reports = store.get_latest_reports(2)
                    if reports:
                        summary = groq_client.summarize_market({
                            "session_date": today,
                            "market_reports": reports,
                            "note": "Summarize only these verified report fields. Do not calculate or invent levels.",
                        })
                        if summary:
                            store.create_alert(
                                f"MARKET_SUMMARY:{today}",
                                "MARKET",
                                "🧠 MARKET SUMMARY\n"
                                f"{summary.summary}\n\n"
                                f"Supporting: {', '.join(summary.key_supporting_factors) or 'None identified'}\n"
                                f"Risks: {', '.join(summary.key_risk_factors) or 'None identified'}\n"
                                f"Uncertainty: {summary.uncertainty}\n"
                                "Informational only; not a trade recommendation.",
                            )
                await deliver_pending_alerts(application, store, firebase)
            else:
                status["feed"] = "waiting for market hours"
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

    poll_task = asyncio.create_task(market_loop())

    async def news_loop() -> None:
        extractor = GroqNewsExtractor(client=groq_client)
        while True:
            if NEWS_RSS_FEEDS:
                for feed_entry in NEWS_RSS_FEEDS:
                    try:
                        if "::" in feed_entry:
                            source, feed_url = feed_entry.split("::", 1)
                        else:
                            source, feed_url = "Financial news", feed_entry
                        articles = await asyncio.to_thread(fetch_rss_feed, feed_url, source)
                        for article in articles:
                            event_hash = article_hash(article)
                            if not redis.claim_once("news_event", event_hash):
                                continue
                            event = extractor.extract(article)
                            if event is None:
                                continue
                            payload = {
                                "event_timestamp_ms": int(event.event_timestamp.timestamp() * 1000),
                                "collected_at_ms": int(article.collected_at.timestamp() * 1000),
                                "source": event.source,
                                "source_url": event.source_url,
                                "affected_assets": list(event.affected_assets),
                                "sentiment": event.sentiment,
                                "impact_level": event.impact_level,
                                "summary": event.summary,
                                "confidence": event.confidence,
                                "event_type": event.event_type,
                                "raw": event.evidence,
                            }
                            if store.save_news_event(event_hash, payload):
                                if firebase:
                                    firebase.write("news_events", event_hash, payload)
                                postgres.write_json("news_events", event_hash, payload)
                    except Exception as error:
                        logger.warning("News feed failed (%s).", type(error).__name__)
            await asyncio.sleep(max(60, NEWS_POLL_INTERVAL_SECONDS))

    news_task = asyncio.create_task(news_loop())

    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()
    for shutdown_signal in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(shutdown_signal, main_task.cancel)
        except (NotImplementedError, RuntimeError):
            pass

    try:
        while True:
            data, meta = await tick_queue.get()
            await asyncio.to_thread(service.process_tick, data, meta)
            await deliver_pending_alerts(application, store, firebase)
    except asyncio.CancelledError:
        raise
    finally:
        poll_task.cancel()
        news_task.cancel()
        await asyncio.gather(poll_task, news_task, return_exceptions=True)
        service._stop_feed()
        health_server.close()
        await health_server.wait_closed()
        await application.updater.stop()
        await application.stop()
        await application.shutdown()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Live alert service stopped by operator.")


if __name__ == "__main__":
    main()
