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
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, time as clock_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from broker.sahi_auth import connect_sahi
from broker.sahi_adapter import SahiProvider
from market.derivatives_intelligence import analyze_derivatives
from analysis.detector_engine import build_default_registry, _atr
from analysis.projection import build_scope, format_scope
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
from market.opening_session import calculate_opening_state, classify_opening_stage
from intelligence.market_engine import (
    INDICES,
    LOOKBACK_DAYS,
    TIMEFRAME,
    analyse_ema,
    analyse_oi,
    calculate_market_score,
)
from risk.filters import qualifying_bias
from analysis.evidence import build_evidence, format_evidence
from analysis.persistence import build_holding_plan, format_holding_plan
from telegram.error import Conflict
from telegram_bot import build_application, deliver_pending_alerts

DB_PATH = DATABASE_PATH
IST = ZoneInfo("Asia/Kolkata")
MIN_POLL_SECONDS = 30
CANDLE_STALE_MINUTES = 40
OPENING_POLL_SECONDS = max(5, int(os.getenv("OPENING_POLL_SECONDS", "15")))
# Cadence inside market hours outside the opening window. The 300-second
# snapshot interval is only used when the market is closed.
MARKET_POLL_SECONDS = max(5, int(os.getenv("MARKET_POLL_SECONDS", "30")))
PREOPEN_MINUTES = 10
USE_FORMING_CANDLE = os.getenv("USE_FORMING_CANDLE", "true").lower() == "true"
# Off by default: measured against the live broker, concurrent index scans
# gained 2% of wall-clock and cost 60% more rate-limit retries.
CONCURRENT_SCANS = os.getenv("CONCURRENT_SCANS", "false").lower() == "true"

_TIMEFRAME_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "1d": 375}


def timeframe_to_minutes(timeframe: str) -> int:
    """Interval length in minutes for a provider timeframe string."""
    return _TIMEFRAME_MINUTES.get(timeframe, 15)


# How many primary candles are folded into one higher-timeframe candle for the
# multi-timeframe agreement check. 15m x 4 gives an hourly view at no extra
# network cost, since the candles are already in hand.
HIGHER_TIMEFRAME_FACTOR = 4


def opening_volume_baseline(
    candles, today, timeframe_minutes: int
) -> float | None:
    """Volume per minute in the opening candle of each prior session.

    The first minutes of a session have no in-session average to compare
    against, so relative volume is measured against how this instrument has
    actually opened on previous days. Returns the median to limit the effect
    of a single unusual open.
    """
    if timeframe_minutes <= 0:
        return None
    first_of_day: dict = {}
    for candle in candles:
        stamp = candle.source_timestamp.astimezone(IST)
        if stamp.date() >= today:
            continue
        if stamp.time() < clock_time(9, 15) or stamp.time() >= clock_time(9, 45):
            continue
        if stamp.date() not in first_of_day:
            first_of_day[stamp.date()] = float(candle.volume) / timeframe_minutes
    rates = sorted(value for value in first_of_day.values() if value > 0)
    if not rates:
        return None
    middle = len(rates) // 2
    if len(rates) % 2:
        return rates[middle]
    return (rates[middle - 1] + rates[middle]) / 2


def resample_candles(candles, factor: int):
    """Fold consecutive candles into larger ones, oldest first.

    A partial trailing bucket is dropped so the higher timeframe never
    reports a candle that has not finished forming.
    """
    if factor <= 1:
        return list(candles)
    folded = []
    for start in range(0, len(candles) - factor + 1, factor):
        bucket = candles[start:start + factor]
        folded.append([
            bucket[0][0],
            bucket[0][1],
            max(item[2] for item in bucket),
            min(item[3] for item in bucket),
            bucket[-1][4],
            sum(item[5] for item in bucket),
        ])
    return folded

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
        self.opening_chains: dict[str, object] = {}

    def _stop_feed(self) -> None:
        if self.feed is not None:
            try:
                self.feed.stop()
            except Exception as error:
                logger.warning("Feed stop failed (%s).", type(error).__name__)
            self.feed = None

    def connect(self) -> bool:
        self._stop_feed()
        auth_start_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        self.store.record_service_event("sahi_auth_start", None, auth_start_ms)
        self.api = connect_sahi()
        if self.api is None:
            auth_failed_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            self.store.record_service_event("sahi_auth_failed", None, auth_failed_ms)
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
        auth_complete_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        self.store.record_service_event(
            "sahi_auth_complete",
            None,
            auth_complete_ms,
            {"duration_ms": auth_complete_ms - auth_start_ms},
        )
        self.status["feed"] = "connected"
        logger.info("Sahi connected; instrument master loaded.")
        self.instrument_names = {}
        for index_name, company_name in INDICES.items():
            item = next((row for row in self.instruments if row.get("company_name") == company_name), None)
            if item:
                self.instrument_names[int(item["id"])] = index_name
        for canonical_symbol in ("NIFTY", "BANKNIFTY"):
            instrument = self.provider.find_instrument(canonical_symbol)
            if instrument is None:
                continue
            try:
                expiries = self.provider.get_option_expiries(instrument)
                if expiries:
                    chain = self.provider.get_option_chain(instrument, expiries[0])
                    if chain:
                        self.opening_chains[canonical_symbol] = chain
                        self.store.save_option_chain(chain)
            except Exception as error:
                logger.warning("Pre-open option-chain preparation failed for %s (%s).", canonical_symbol, type(error).__name__)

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
            instrument = self.provider.find_by_provider_id(meta.get("instrument_id"))
        if instrument is not None:
            now = utcnow()
            source_value = data.get("last_trade_time") or data.get("timestamp")
            source_timestamp = now
            if isinstance(source_value, (int, float)):
                numeric = float(source_value)
                if numeric > 10_000_000_000:
                    numeric /= 1000
                source_timestamp = datetime.fromtimestamp(numeric, timezone.utc)
            self.store.save_quote_tick(QuoteTick(
                instrument=instrument,
                source_timestamp=source_timestamp,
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
        if not STRATEGY_ALERTS_ENABLED:
            logger.info(
                "%s tick bias changed to %s; alert suppressed because "
                "STRATEGY_ALERTS_ENABLED is false.",
                index_name, live_report["bias"],
            )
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
                "projected_scope": live_report.get("scope"),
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
        instrument = self.provider.find_instrument(canonical_symbol)
        if instrument is None:
            logger.warning("Instrument missing for %s.", index_name)
            return None

        instrument_id = int(instrument.provider_instrument_id)
        now = datetime.now(timezone.utc)
        analysis_start_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        self.store.record_service_event("analysis_start", canonical_symbol, analysis_start_ms)
        # Requesting the forming candle keeps the assessment on the current price
        # instead of a close that may be a whole interval old. The adapter marks
        # only the final row incomplete, so completeness stays known downstream.
        normalized_candles = self.provider.get_candles(
            instrument,
            TIMEFRAME,
            now - timedelta(days=LOOKBACK_DAYS),
            now,
            include_partial=USE_FORMING_CANDLE,
        )
        normalized_candles = tuple(sorted(normalized_candles, key=lambda item: item.source_timestamp))
        if not normalized_candles:
            logger.warning("No candle data for %s.", index_name)
            return None
        if len(normalized_candles) < 60:
            logger.warning("Insufficient candle history for %s (%d).", index_name, len(normalized_candles))
            return None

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
        latest_normalized = normalized_candles[-1]
        latest_candle = candles[-1]
        candle_open_time = datetime.fromtimestamp(latest_candle[0] / 1000, timezone.utc)
        timeframe_minutes = timeframe_to_minutes(TIMEFRAME)
        candle_is_forming = not latest_normalized.is_complete
        # A candle only becomes usable when its interval closes; a forming candle
        # is current by definition.
        candle_completion_time = (
            now if candle_is_forming
            else candle_open_time + timedelta(minutes=timeframe_minutes)
        )
        candle_time = candle_open_time
        age_minutes = (now - candle_completion_time).total_seconds() / 60
        data_fresh = (
            candle_open_time.astimezone(IST).date() == now.astimezone(IST).date()
            and -1 <= age_minutes <= CANDLE_STALE_MINUTES
        )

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
        self.store.save_candles(
            candle for candle in normalized_candles if candle.is_complete
        )
        detections = build_default_registry().run(detector_candles)
        self.store.save_detections(
            canonical_symbol,
            TIMEFRAME,
            int(latest_candle[0]),
            detections,
        )

        today = now.astimezone(IST).date()
        previous_close = None
        prior_candles = [
            candle for candle in normalized_candles
            if candle.source_timestamp.astimezone(IST).date() < today
        ]
        if prior_candles:
            previous_close = float(prior_candles[-1].close)
        # Only today's minutes are relevant to the opening state, and fetching
        # five days of them cost a second on every poll for no benefit.
        session_start = now.astimezone(IST).replace(
            hour=9, minute=15, second=0, microsecond=0
        ).astimezone(timezone.utc)
        opening_candles = self.provider.get_candles(
            instrument,
            "1m",
            min(session_start, now) - timedelta(minutes=5),
            now,
            include_partial=USE_FORMING_CANDLE,
        )
        # Relative volume in the first minutes has no in-session average to
        # compare against, so prior sessions' opens supply the baseline. The
        # candles are already in hand, so this costs no extra request.
        using_minute_candles = bool(opening_candles)
        volume_baseline = opening_volume_baseline(
            normalized_candles, today, timeframe_minutes
        )
        opening_state = calculate_opening_state(
            opening_candles or normalized_candles,
            [],
            previous_close,
            now,
            baseline_volume_per_minute=volume_baseline,
            timeframe_minutes=1.0 if using_minute_candles else float(timeframe_minutes),
        )
        opening_stage, opening_direction, opening_reason, opening_confidence = classify_opening_stage(opening_state)
        self.store.record_opening_session({
            "instrument": canonical_symbol,
            "session_date": today.isoformat(),
            "previous_close": opening_state.previous_close,
            "opening_gap_percent": opening_state.opening_gap_percent,
            "opening_range_high": opening_state.opening_range_high,
            "opening_range_low": opening_state.opening_range_low,
            "current_price": opening_state.current_price,
            "intrabar_return_percent": opening_state.intrabar_return_percent,
            "velocity_per_minute": opening_state.velocity_per_minute,
            "acceleration": opening_state.acceleration,
            "volume_ratio": opening_state.volume_ratio,
            "atr_percent": opening_state.atr_percent,
            "stage": opening_stage,
            "direction": opening_direction,
            "reason": opening_reason,
            "confidence": opening_confidence,
        })

        technical = analyse_ema(candles)
        expiries = self.provider.get_option_expiries(instrument)
        expiry = expiries[0] if expiries else None
        chain = self.provider.get_option_chain(instrument, expiry) if expiry else None
        oi = None
        if chain:
            self.store.save_option_chain(chain)
            previous_chain = self.opening_chains.get(canonical_symbol)
            derivatives = analyze_derivatives(chain, previous_chain)
            self.opening_chains[canonical_symbol] = chain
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
            "opening_stage": opening_stage,
            "opening_direction": opening_direction,
            "opening_reason": opening_reason,
            "opening_confidence": opening_confidence,
            "opening_gap_percent": opening_state.opening_gap_percent,
            "opening_range_high": opening_state.opening_range_high,
            "opening_range_low": opening_state.opening_range_low,
            "opening_volume_ratio": opening_state.volume_ratio,
        }
        report["bias"] = qualifying_bias(report)
        report["candle_is_forming"] = candle_is_forming
        report["candle_completion_ms"] = int(candle_completion_time.timestamp() * 1000)
        report["timeframe"] = TIMEFRAME

        # Forward scope: how far the move may travel, and what that does to the
        # at-the-money premium. Built only from verified broker values.
        completed_for_atr = [
            {"high": candle.high, "low": candle.low, "close": candle.close}
            for candle in normalized_candles if candle.is_complete
        ]
        atr_value = _atr(completed_for_atr, 14)
        scope = build_scope(
            direction=report["bias"],
            spot=price,
            atr=atr_value,
            candle_minutes=timeframe_minutes,
            range_high=opening_state.opening_range_high,
            range_low=opening_state.opening_range_low,
            chain=chain,
        )
        report["atr"] = atr_value
        report["scope_text"] = format_scope(scope)
        report["scope"] = {
            "expected_move": scope.expected_move,
            "expected_move_percent": scope.expected_move_percent,
            "conservative_level": scope.conservative_level,
            "projected_level": scope.projected_level,
            "stretch_level": scope.stretch_level,
            "invalidation_level": scope.invalidation_level,
            "room_to_range": scope.room_to_range,
            "premium_option_type": scope.premium.option_type if scope.premium else None,
            "premium_strike": scope.premium.strike if scope.premium else None,
            "premium_entry": scope.premium.entry_premium if scope.premium else None,
            "premium_at_target": scope.premium.premium_at_target if scope.premium else None,
            "premium_at_stop": scope.premium.premium_at_stop if scope.premium else None,
            "premium_change_percent": scope.premium.premium_change_percent if scope.premium else None,
        }

        # Multi-timeframe agreement, folded from candles already fetched so the
        # check costs no extra request.
        higher_timeframe_bias = None
        higher = resample_candles(candles, HIGHER_TIMEFRAME_FACTOR)
        if len(higher) >= 30:
            higher_technical = analyse_ema(higher)
            higher_score, _ = calculate_market_score(higher_technical, oi)
            higher_timeframe_bias = qualifying_bias({
                "data_fresh": True,
                "oi_available": oi is not None,
                "pcr": pcr,
                "score": higher_score,
                "rsi": higher_technical.get("rsi"),
                "ema9": higher_technical.get("ema9"),
                "ema21": higher_technical.get("ema21"),
                "price": higher_technical.get("price"),
            })

        # Today's realised range against a normal day, for trend maturity.
        todays_candles = [
            candle for candle in normalized_candles
            if candle.source_timestamp.astimezone(IST).date() == today
        ]
        today_range = None
        if todays_candles:
            today_range = max(c.high for c in todays_candles) - min(c.low for c in todays_candles)
        daily_ranges = []
        by_day: dict = {}
        for candle in prior_candles:
            by_day.setdefault(candle.source_timestamp.astimezone(IST).date(), []).append(candle)
        for day_candles in list(by_day.values())[-10:]:
            daily_ranges.append(
                max(c.high for c in day_candles) - min(c.low for c in day_candles)
            )
        average_daily_range = (
            sum(daily_ranges) / len(daily_ranges) if daily_ranges else None
        )

        evidence = build_evidence(
            direction=report["bias"],
            price=price,
            ema9=report["ema9"],
            ema21=report["ema21"],
            rsi=report["rsi"],
            score=report["score"],
            pcr=report["pcr"],
            call_oi_change=report["call_oi_change"],
            put_oi_change=report["put_oi_change"],
            call_wall=report["call_wall"],
            put_wall=report["put_wall"],
            opening_stage=opening_stage,
            opening_direction=opening_direction,
            opening_volume_ratio=opening_state.volume_ratio,
            higher_timeframe_bias=higher_timeframe_bias,
            detections=detections,
            data_fresh=data_fresh,
            oi_available=oi is not None,
            room_to_range=scope.room_to_range,
            expected_move=scope.expected_move,
            trend_maturity_percent=(
                today_range / average_daily_range * 100
                if today_range and average_daily_range else None
            ),
        )
        report["evidence"] = evidence.as_dict()
        report["evidence_text"] = format_evidence(evidence)
        report["conviction"] = evidence.conviction
        report["evidence_veto"] = evidence.veto
        report["higher_timeframe_bias"] = higher_timeframe_bias

        holding = build_holding_plan(
            direction=report["bias"],
            spot=price,
            velocity_percent_per_minute=opening_state.velocity_per_minute,
            acceleration=opening_state.acceleration,
            scope=scope,
            session_closes=[float(c.close) for c in todays_candles],
            minutes_per_candle=float(timeframe_minutes),
            today_range=today_range,
            average_daily_range=average_daily_range,
            now=now,
        )
        report["holding_text"] = format_holding_plan(holding)
        report["holding"] = {
            "hold_minutes_low": holding.hold_minutes_low,
            "hold_minutes_high": holding.hold_minutes_high,
            "hard_exit_ist": holding.hard_exit_ist,
            "binding_constraint": holding.binding_constraint,
            "minutes_to_first_objective": holding.minutes_to_first_objective,
            "minutes_to_projected": holding.minutes_to_projected,
            "observed_run_minutes_median": holding.observed_run_minutes_median,
            "momentum_half_life_minutes": holding.momentum_half_life_minutes,
            "theta_breakeven_minutes": holding.theta_breakeven_minutes,
            "trend_maturity_percent": holding.trend_maturity_percent,
            "in_midday_lull": holding.in_midday_lull,
        }

        analysis_complete_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        self.store.record_service_event(
            "analysis_complete",
            canonical_symbol,
            analysis_complete_ms,
            {"duration_ms": analysis_complete_ms - analysis_start_ms},
        )
        report["analysis_complete_ms"] = analysis_complete_ms
        report["news_events"] = self.store.latest_news_events(10)
        return report

    def scan_all(self) -> dict[str, "Future[dict | None]"]:
        """Scan every index, returning one future per index.

        Sequential by default. The scans are independent and look like an
        obvious candidate for parallelism, but measurement against the live
        broker says otherwise: running both indices together took 2137 ms per
        cycle against 2184 ms sequentially, a 2% gain, while rate-limit
        retries rose from 5 to 8 over four cycles. The broker's limiter, not
        the round trip, is the binding constraint, so concurrency mostly
        converts saved wall-clock into 429 backoff and spends rate budget
        other calls need. CONCURRENT_SCANS=true opts in for an account or
        network where that trade is different.

        Either way the result is a future, so a failed scan raises in poll()
        rather than here: swallowing it left /health reporting a healthy feed
        while every scan was failing.
        """
        names = list(INDICES.items())
        if not CONCURRENT_SCANS:
            futures: dict[str, Future] = {}
            for name, company in names:
                future: Future = Future()
                try:
                    future.set_result(self.scan_index(name, company))
                except Exception as error:  # re-raised by poll()
                    future.set_exception(error)
                futures[name] = future
            return futures
        with ThreadPoolExecutor(max_workers=max(1, len(names)), thread_name_prefix="scan") as pool:
            return {
                name: pool.submit(self.scan_index, name, company)
                for name, company in names
            }

    def poll(self) -> None:
        self._refresh_if_expired()
        if self.api is None and not self.connect():
            return
        scans = self.scan_all()
        for index_name, company_name in INDICES.items():
            try:
                previous = self.store.latest_report(index_name)
                scan = scans.get(index_name)
                report = scan.result() if scan is not None else None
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
                            "opening_stage": report.get("opening_stage"),
                            "atr": report.get("atr"),
                            "projected_scope": report.get("scope"),
                            "higher_timeframe_bias": report.get("higher_timeframe_bias"),
                            "evidence_ledger": report.get("evidence"),
                            "holding_plan": report.get("holding"),
                        })
                        if explanation:
                            report["groq_explanation"] = explanation
                    alert_key = f"{index_name}:{report['candle_timestamp']}:{report['bias']}"
                    signal_generation_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                    alert_id = self.store.create_alert(
                        alert_key,
                        index_name,
                        self.format_alert(report),
                        signal_generation_ms,
                    )
                    if alert_id is not None:
                        self.store.record_service_event("signal_generated", index_name, signal_generation_ms, {"stage": report["bias"]})
                        self.store.record_latency({
                            "instrument": index_name,
                            "signal_key": alert_key,
                            # candle_timestamp is the candle's OPEN time; the
                            # candle is only usable once the interval closes.
                            "candle_completion_ms": int(report["candle_completion_ms"]),
                            "analysis_complete_ms": int(report["analysis_complete_ms"]),
                            "signal_generation_ms": signal_generation_ms,
                        })
                        logger.info("New %s assessment queued for %s.", report["bias"], index_name)

                opening_stage = report.get("opening_stage")
                if (
                    STRATEGY_ALERTS_ENABLED
                    and opening_stage in {"EARLY_WARNING", "CONFIRMATION", "ENTRY_TRIGGER"}
                    and report["data_fresh"]
                    and (previous is None or previous.get("opening_stage") != opening_stage)
                ):
                    opening_signal_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
                    opening_key = f"OPENING:{index_name}:{datetime.now(IST).strftime('%Y-%m-%d')}:{opening_stage}:{report['opening_direction']}"
                    opening_alert_id = self.store.create_alert(
                        opening_key,
                        index_name,
                        self.format_opening_alert(report),
                        opening_signal_ms,
                    )
                    if opening_alert_id is not None:
                        self.store.record_service_event(
                            "opening_stage_generated",
                            index_name,
                            opening_signal_ms,
                            {"stage": opening_stage, "direction": report["opening_direction"]},
                        )
                        logger.info("Opening %s queued for %s.", opening_stage, index_name)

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
    def format_opening_alert(report: dict) -> str:
        stage = report.get("opening_stage", "NO_TRADE")
        direction = report.get("opening_direction", "NEUTRAL")
        emoji = "📈 🟢" if direction == "BULLISH" else "📉 🔴" if direction == "BEARISH" else "⚖️ 🟡"
        stage_label = {
            "EARLY_WARNING": "STAGE A — EARLY WARNING",
            "CONFIRMATION": "STAGE B — CONFIRMATION",
            "ENTRY_TRIGGER": "STAGE C — ENTRY TRIGGER",
        }.get(stage, "NO TRADE")
        gap = report.get("opening_gap_percent")
        return (
            f"F&O OPENING {emoji}\n"
            f"Instrument: {report['index_name']}\n"
            f"Direction: {direction}\n"
            f"{stage_label}\n"
            f"Underlying: ₹{report['price']:,.2f}\n"
            + (f"Opening gap: {gap:.2f}%\n" if gap is not None else "Opening gap: unavailable\n")
        ) + (
            f"Opening range: ₹{report.get('opening_range_low'):,.2f}–₹{report.get('opening_range_high'):,.2f}\n"
            if report.get("opening_range_low") is not None and report.get("opening_range_high") is not None
            else "Opening range: unavailable\n"
        ) + (
            f"Volume ratio: x{report.get('opening_volume_ratio', 0) or 0:.2f}\n"
            f"Confidence: {report.get('opening_confidence', 0):.0%}\n"
            f"Reason: {report.get('opening_reason', 'No opening evidence')}\n"
        ) + (
            f"\n{report['scope_text']}\n" if report.get("scope_text") else ""
        ) + (
            f"\n{report['holding_text']}\n" if report.get("holding_text") else ""
        ) + (
            "\nStatus: Early evidence only; validate confirmation and risk before action.\n"
            "No orders are placed."
        )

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
            f"Opening stage: {report.get('opening_stage', 'NO_TRADE')} | "
            f"Direction: {report.get('opening_direction', 'NEUTRAL')}\n"
            f"Opening reason: {report.get('opening_reason', 'No opening evidence')}\n"
            + (f"\n{report['evidence_text']}\n" if report.get("evidence_text") else "")
            + (f"\n{report['scope_text']}\n" if report.get("scope_text") else "")
            + (f"\n{report['holding_text']}\n" if report.get("holding_text") else "")
            + (
                f"\nAI context: {report['groq_explanation'].headline}\n"
                f"{report['groq_explanation'].explanation}\n"
                if report.get("groq_explanation") else ""
            )
            + "\n"
            "Informational market assessment, not a trade recommendation. "
            "No orders are placed. Validate data and manage risk independently."
        )


CONFLICT_MESSAGE = (
    "Telegram returned HTTP 409 Conflict: another process is already polling this "
    "bot token. Telegram serves getUpdates to exactly one consumer per token. "
    "This is almost always a deployment (for example Railway) running at the same "
    "time as a local run, or two copies of the service. Stop one of them, then "
    "restart this instance to regain command polling."
)


class ConflictLogFilter(logging.Filter):
    """Collapse python-telegram-bot's repeated 409 tracebacks into one line."""

    def filter(self, record: logging.LogRecord) -> bool:
        exception = record.exc_info[1] if record.exc_info else None
        if isinstance(exception, Conflict):
            record.msg = CONFLICT_MESSAGE
            record.args = ()
            record.exc_info = None
            record.levelno = logging.WARNING
            record.levelname = "WARNING"
        return True


async def _another_poller_holds_the_token(application) -> bool:
    """Return True when Telegram reports a competing getUpdates consumer."""
    try:
        await application.bot.get_updates(limit=1, timeout=0)
        return False
    except Conflict:
        return True
    except Exception as error:
        logger.warning(
            "Could not check for a competing Telegram poller (%s); continuing.",
            type(error).__name__,
        )
        return False


class PollingLock:
    """Host-level guard so only one process polls Telegram getUpdates.

    Telegram serves getUpdates to a single consumer per bot token; a second
    consumer is rejected with HTTP 409 Conflict. A stale lock from a crashed
    process is reclaimed once its PID is gone.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.holder_pid: str | None = None
        self._acquired = False

    @staticmethod
    def _process_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except (OSError, ProcessLookupError, PermissionError) as error:
            return isinstance(error, PermissionError)
        return True

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    existing = self.path.read_text(encoding="utf-8").strip()
                except OSError:
                    existing = ""
                self.holder_pid = existing or "unknown"
                if existing.isdigit() and not self._process_alive(int(existing)):
                    logger.info("Reclaiming a stale Telegram polling lock from PID %s.", existing)
                    try:
                        self.path.unlink()
                    except OSError:
                        return False
                    continue
                return False
            else:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    stream.write(str(os.getpid()))
                self._acquired = True
                self.holder_pid = str(os.getpid())
                return True
        return False

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            self.path.unlink()
        except OSError:
            pass
        self._acquired = False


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

    app_start_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    store = LiveStore(DB_PATH)
    store.record_service_event("application_start", None, app_start_ms)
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
    polling_lock = PollingLock(Path(DB_PATH).parent / "telegram-polling.lock")
    if should_poll and not polling_lock.acquire():
        should_poll = False
        logger.error(
            "Another process on this host already polls Telegram (lock held by PID %s). "
            "Telegram allows exactly one getUpdates consumer per bot token; a second one "
            "receives HTTP 409 Conflict. This instance will deliver alerts but not poll.",
            polling_lock.holder_pid,
        )
    if not should_poll:
        logger.warning(
            "Telegram polling is disabled for this instance. Outgoing alerts are "
            "unaffected, but incoming updates are not read: /start is not seen, "
            "new users cannot request access, and the approve/reject buttons do "
            "nothing. Set TELEGRAM_POLLING_MODE=true on exactly one instance."
        )
    else:
        # A registered webhook also consumes updates and makes every getUpdates
        # call fail with HTTP 409. Clear it before polling.
        try:
            webhook = await application.bot.get_webhook_info()
            if webhook.url:
                await application.bot.delete_webhook(drop_pending_updates=True)
                logger.info("Cleared a registered Telegram webhook before polling.")
        except Exception as error:
            logger.warning("Could not inspect the Telegram webhook (%s).", type(error).__name__)

        async def on_error(update: object, context) -> None:
            error = context.error
            if isinstance(error, Conflict):
                logger.error(CONFLICT_MESSAGE)
                return
            logger.warning("Telegram update error (%s).", type(error).__name__)

        application.add_error_handler(on_error)

        # The polling loop lives in python-telegram-bot and logs a full
        # traceback for every 409, which buries real faults. Collapse it.
        logging.getLogger("telegram.ext.Updater").addFilter(ConflictLogFilter())

        # A poller on another host cannot be stopped from here, so detect it
        # before starting rather than entering a retry loop.
        conflicting = await _another_poller_holds_the_token(application)
        if conflicting:
            should_poll = False
            polling_lock.release()
            logger.error(CONFLICT_MESSAGE)
            logger.error(
                "Telegram command polling is disabled for this instance. Alert "
                "delivery continues, but access requests and the approve/reject "
                "buttons will not work until the competing poller is stopped."
            )
        else:
            await application.updater.start_polling(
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
                    "ok": status["feed"] != "degraded" and not poll_task.done(),
                    "feed": status["feed"],
                    "market_loop_running": not poll_task.done(),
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
        summary_alert_date = None
        prewarmed_date = None
        consecutive_failures = 0
        while True:
            cycle_started = time.monotonic()
            interval = POLL_INTERVAL_SECONDS
            try:
                now_ist = datetime.now(IST)
                preopen_start = now_ist.replace(
                    hour=9, minute=15 - PREOPEN_MINUTES, second=0, microsecond=0
                )
                today_key = now_ist.strftime("%Y-%m-%d")
                # Re-prepare every trading day, not only on the first day the
                # process happened to be running.
                if prewarmed_date != today_key and now_ist >= preopen_start:
                    prewarmed_date = today_key
                    if await asyncio.to_thread(service.connect):
                        store.record_service_event(
                            "preopen_prepare_complete", None,
                            int(datetime.now(timezone.utc).timestamp() * 1000),
                        )
                        logger.info("Pre-open Sahi connection and instrument/feed preparation complete.")
                    else:
                        logger.warning("Pre-open Sahi preparation failed; retries will continue.")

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
                    await deliver_pending_alerts(application, store, firebase)

                    # The daily summary is deduplicated by key, so the Groq call
                    # is made once per session rather than on every poll.
                    if groq_client.configured and summary_alert_date != today:
                        reports = store.get_latest_reports(2)
                        if reports:
                            summary = await asyncio.to_thread(groq_client.summarize_market, {
                                "session_date": today,
                                "market_reports": reports,
                                "note": "Summarize only these verified report fields. Do not calculate or invent levels.",
                            })
                            if summary:
                                summary_alert_date = today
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

                # Cadence: the opening window is polled fastest, the rest of the
                # session at the market cadence, and only outside market hours
                # does the slow snapshot interval apply. Time already spent in
                # the cycle is subtracted so the interval is the real period.
                now_ist = datetime.now(IST)
                minute_of_day = now_ist.hour * 60 + now_ist.minute
                if MARKET_TIME_ONLY and not market_is_open(now_ist):
                    interval = POLL_INTERVAL_SECONDS
                elif 9 * 60 + 15 <= minute_of_day <= 9 * 60 + 45:
                    interval = OPENING_POLL_SECONDS
                else:
                    interval = MARKET_POLL_SECONDS
                consecutive_failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # A failed cycle must never end the loop: the health endpoint
                # would keep reporting OK while the service silently stopped.
                consecutive_failures += 1
                interval = min(POLL_INTERVAL_SECONDS, OPENING_POLL_SECONDS * consecutive_failures)
                status["feed"] = "degraded"
                logger.exception(
                    "Market cycle failed (%s); retrying in %ss (consecutive failures: %d).",
                    type(error).__name__, interval, consecutive_failures,
                )
            elapsed = time.monotonic() - cycle_started
            await asyncio.sleep(max(1.0, interval - elapsed))

    def _supervise(task_name: str):
        def _done(task: asyncio.Task) -> None:
            if task.cancelled():
                return
            error = task.exception()
            if error is not None:
                status["feed"] = "degraded"
                logger.critical(
                    "Background task %s stopped unexpectedly (%s). "
                    "The service is no longer fully operational; restart it.",
                    task_name, type(error).__name__, exc_info=error,
                )
        return _done

    poll_task = asyncio.create_task(market_loop())
    poll_task.add_done_callback(_supervise("market_loop"))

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
            try:
                await asyncio.sleep(max(60, NEWS_POLL_INTERVAL_SECONDS))
            except asyncio.CancelledError:
                raise

    news_task = asyncio.create_task(news_loop())
    news_task.add_done_callback(_supervise("news_loop"))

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
        polling_lock.release()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Live alert service stopped by operator.")


if __name__ == "__main__":
    main()
