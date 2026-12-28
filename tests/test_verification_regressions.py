"""Regression tests for defects found during the full-system verification audit.

Every test here reproduces a defect that was demonstrated against the real
system before the corresponding fix was written.
"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from database.live_store import LiveStore
from market.contracts import Candle, Instrument, OptionChain, OptionChainRow, OptionLeg
from market.opening_session import calculate_opening_state, classify_opening_stage
from intelligence.market_engine import analyse_ema, calculate_market_score
from risk.filters import qualifying_bias
from broker.sahi_adapter import SahiProvider

IST = ZoneInfo("Asia/Kolkata")
INSTRUMENT = Instrument("NIFTY", "Nifty 50", "10854", "NSE", "INDEX")


def _candles(prices, volumes=None, timeframe="1m", start=None, step_minutes=1):
    start = start or datetime(2026, 12, 28, 3, 45, tzinfo=timezone.utc)
    volumes = volumes or [100000] * len(prices)
    rows = []
    for i, (price, volume) in enumerate(zip(prices, volumes)):
        open_price = prices[i - 1] if i else price
        timestamp = start + timedelta(minutes=i * step_minutes)
        rows.append(Candle(
            instrument=INSTRUMENT,
            source_timestamp=timestamp,
            collected_at=timestamp,
            timeframe=timeframe,
            open=open_price,
            high=max(open_price, price) * 1.001,
            low=min(open_price, price) * 0.999,
            close=price,
            volume=volume,
            is_complete=True,
            source="test",
        ))
    return rows


class OpeningStageDirectionTests(unittest.TestCase):
    """Defect: ENTRY_TRIGGER was unreachable for bearish moves."""

    @staticmethod
    def _state(**overrides):
        base = {
            "previous_close": 20000.0,
            "opening_gap_percent": 0.5,
            "opening_range_high": 20100.0,
            "opening_range_low": 19900.0,
            "current_price": 20100.0,
            "intrabar_return_percent": 0.5,
            "velocity_per_minute": 0.5,
            "acceleration": 0.2,
            "volume_ratio": 2.5,
            "candle_direction": "BULLISH",
            "atr_percent": 0.25,
        }
        base.update(overrides)
        return type("S", (), base)()

    def test_bearish_momentum_expansion_reaches_entry_trigger(self):
        bullish = classify_opening_stage(self._state())
        bearish = classify_opening_stage(self._state(
            intrabar_return_percent=-0.5, velocity_per_minute=-0.5, acceleration=-0.2,
            candle_direction="BEARISH",
        ))
        self.assertEqual(bullish[0], "ENTRY_TRIGGER")
        self.assertEqual(bullish[1], "BULLISH")
        # Mirror-image bearish move must reach the same stage and confidence.
        self.assertEqual(bearish[0], "ENTRY_TRIGGER")
        self.assertEqual(bearish[1], "BEARISH")
        self.assertEqual(bullish[3], bearish[3])


class OpeningSessionSessionBoundaryTests(unittest.TestCase):
    """Defect: momentum was computed across the previous session's candles."""

    def test_momentum_ignores_previous_session_candles(self):
        previous_session = _candles(
            [19000.0] * 40,
            start=datetime(2026, 12, 24, 9, 50, tzinfo=timezone.utc),
        )
        today = _candles(
            [20000.0, 20000.5],
            start=datetime(2026, 12, 28, 3, 45, tzinfo=timezone.utc),
        )
        now = datetime(2026, 12, 28, 3, 47, tzinfo=timezone.utc)
        state = calculate_opening_state(previous_session + today, [], 19990.0, now)
        # With only two candles in today's session the move is +0.0025%, not +5%.
        self.assertLess(abs(state.intrabar_return_percent), 0.05)
        self.assertEqual(classify_opening_stage(state)[0], "NO_TRADE")

    def test_volume_ratio_uses_same_session_baseline(self):
        previous_session = _candles(
            [19000.0] * 40,
            volumes=[10] * 40,
            start=datetime(2026, 12, 24, 9, 50, tzinfo=timezone.utc),
        )
        today = _candles(
            [20000.0] * 4,
            volumes=[100000] * 4,
            start=datetime(2026, 12, 28, 3, 45, tzinfo=timezone.utc),
        )
        now = datetime(2026, 12, 28, 3, 49, tzinfo=timezone.utc)
        state = calculate_opening_state(previous_session + today, [], 20000.0, now)
        # Today's flat volume must not look like a 10000x expansion.
        self.assertLess(state.volume_ratio, 2.0)


class SidewaysMarketTests(unittest.TestCase):
    """Defect: a flat market with skewed PCR produced a directional bias."""

    @staticmethod
    def _chain(spot, call_oi, put_oi, step=50, count=11):
        rows = []
        atm = round(spot / step) * step
        for k in range(-(count // 2), count // 2 + 1):
            strike = float(atm + k * step)
            rows.append(OptionChainRow(
                strike=strike,
                call=OptionLeg("CE", ltp=50.0, open_interest=int(call_oi * (1 + 0.1 * abs(k))),
                               volume=1000, implied_volatility=12.0, delta=0.5),
                put=OptionLeg("PE", ltp=50.0, open_interest=int(put_oi * (1 + 0.1 * abs(k))),
                              volume=1000, implied_volatility=13.0, delta=-0.5),
            ))
        now = datetime.now(timezone.utc)
        return OptionChain(INSTRUMENT, "2026-12-29", now, now, float(spot), tuple(rows), "test")

    def test_flat_market_with_bullish_pcr_is_not_directional(self):
        from market.derivatives_intelligence import analyze_derivatives
        prices = [20000 + (12 if i % 2 else -12) + i * 0.9 for i in range(70)]
        base = int(datetime(2026, 12, 28, 3, 45, tzinfo=timezone.utc).timestamp() * 1000)
        raw = []
        for i, price in enumerate(prices):
            open_price = prices[i - 1] if i else price
            raw.append([
                base - (len(prices) - 1 - i) * 900000,
                open_price * 100,
                max(open_price, price) * 100.07,
                min(open_price, price) * 99.93,
                price * 100,
                100000,
            ])
        technical = analyse_ema(raw)
        derivatives = analyze_derivatives(self._chain(prices[-1], 100000, 140000))
        oi = {
            "expiry": derivatives.expiry, "call_oi": derivatives.call_oi,
            "put_oi": derivatives.put_oi, "pcr": derivatives.pcr,
            "call_wall": {"strike": derivatives.call_wall, "oi": 0},
            "put_wall": {"strike": derivatives.put_wall, "oi": 0},
        }
        score, _ = calculate_market_score(technical, oi)
        report = {
            "price": technical["price"], "ema9": technical["ema9"], "ema21": technical["ema21"],
            "rsi": technical["rsi"], "pcr": derivatives.pcr, "score": int(score),
            "data_fresh": True, "oi_available": True,
        }
        self.assertGreater(technical["rsi"], 45)
        self.assertLess(technical["rsi"], 55)
        # RSI is explicitly in the neutral zone: no directional call is allowed.
        self.assertEqual(qualifying_bias(report), "NEUTRAL / MIXED")


class AdapterCompletenessTests(unittest.TestCase):
    """Defect: include_partial marked every returned candle incomplete."""

    class _Api:
        def get_candles(self, instrument_id, size, from_ms, to_ms, include_partial=False, oi=False):
            rows = [
                [1798000000000, 2500000, 2501000, 2499000, 2500500, 100],
                [1798000300000, 2500500, 2502000, 2500000, 2501500, 120],
            ]
            if include_partial:
                rows.append([1798000600000, 2501500, 2503000, 2501000, 2502500, 60])
            return {"candles": rows}

    def test_only_the_forming_candle_is_marked_incomplete(self):
        provider = SahiProvider(self._Api())
        start = datetime(2026, 12, 28, 3, 45, tzinfo=timezone.utc)
        end = start + timedelta(minutes=15)
        candles = provider.get_candles(INSTRUMENT, "5m", start, end, include_partial=True)
        self.assertEqual(len(candles), 3)
        self.assertTrue(all(candle.is_complete for candle in candles[:-1]))
        self.assertFalse(candles[-1].is_complete)

    def test_completed_request_marks_every_candle_complete(self):
        provider = SahiProvider(self._Api())
        start = datetime(2026, 12, 28, 3, 45, tzinfo=timezone.utc)
        candles = provider.get_candles(INSTRUMENT, "5m", start, start + timedelta(minutes=15))
        self.assertTrue(all(candle.is_complete for candle in candles))


class InstrumentCacheTests(unittest.TestCase):
    """Defect: every call rebuilt 115k Instrument objects (0.3s per tick)."""

    class _CountingApi:
        def __init__(self):
            self.calls = 0

        def get_instruments(self, refresh=False, timeout=None):
            self.calls += 1
            return [
                {"id": 10854, "company_name": "Nifty 50", "symbol": "NIFTY", "exchange": "NSE"},
                {"id": 10829, "company_name": "Nifty Bank", "symbol": "BANKNIFTY", "exchange": "NSE"},
            ]

    def test_instrument_master_is_normalized_once(self):
        api = self._CountingApi()
        provider = SahiProvider(api)
        first = provider.get_instruments()
        for _ in range(50):
            provider.get_instruments()
        self.assertEqual(api.calls, 1)
        # Identical objects are reused rather than rebuilt.
        self.assertIs(provider.get_instruments(), first)

    def test_find_instrument_is_indexed(self):
        provider = SahiProvider(self._CountingApi())
        self.assertEqual(provider.find_instrument("NIFTY").provider_instrument_id, "10854")
        self.assertEqual(provider.find_instrument("BANKNIFTY").provider_instrument_id, "10829")
        self.assertIsNone(provider.find_instrument("NOT_A_SYMBOL"))


if __name__ == "__main__":
    unittest.main()


class PollingLockTests(unittest.TestCase):
    """Defect: nothing stopped two processes polling Telegram (HTTP 409)."""

    def test_second_holder_is_refused_and_release_frees_the_lock(self):
        from live_alerts import PollingLock
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "telegram-polling.lock"
            first = PollingLock(path)
            second = PollingLock(path)
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            first.release()
            self.assertTrue(second.acquire())
            second.release()

    def test_a_stale_lock_from_a_dead_process_is_reclaimed(self):
        from live_alerts import PollingLock
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "telegram-polling.lock"
            # PID 0 is never a live user process on any supported platform.
            path.write_text("0", encoding="utf-8")
            lock = PollingLock(path)
            self.assertTrue(lock.acquire())
            lock.release()


class TimeframeTests(unittest.TestCase):
    """Defect: latency was measured from the candle's open, not its close."""

    def test_candle_completion_is_one_interval_after_the_open(self):
        from live_alerts import timeframe_to_minutes
        self.assertEqual(timeframe_to_minutes("15m"), 15)
        self.assertEqual(timeframe_to_minutes("5m"), 5)
        self.assertEqual(timeframe_to_minutes("1m"), 1)
        self.assertEqual(timeframe_to_minutes("unknown"), 15)


class DeliveryAttributionTests(unittest.TestCase):
    """Defect: history and latency rows identified the outbox row, not the signal."""

    def test_history_and_latency_identify_the_signal(self):
        import asyncio
        from telegram_bot import deliver_pending_alerts

        class _Bot:
            async def send_message(self, chat_id, text):
                return True

        class _App:
            bot = _Bot()

        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "attr.db")
            store.register_user("4242", None, "Tester", approved=True)
            alert_id = store.create_alert("NIFTY:1798400000000:BULLISH", "NIFTY", "body")
            self.assertIsNotNone(alert_id)
            asyncio.run(deliver_pending_alerts(_App(), store, None))

            import sqlite3
            connection = sqlite3.connect(store.db_path)
            connection.row_factory = sqlite3.Row
            history = [dict(row) for row in connection.execute(
                "SELECT alert_key, chat_id, status FROM alert_history")]
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0]["alert_key"], "NIFTY:1798400000000:BULLISH")
            connection.close()
            self.assertEqual(history[0]["status"], "sent")

            latency = store.latest_latency_records(5)
            self.assertTrue(latency)
            self.assertEqual(latency[0]["instrument"], "NIFTY")
            store.close()


class TelegramConflictHandlingTests(unittest.TestCase):
    """Defect: every HTTP 409 logged a full traceback and retried silently."""

    def test_conflict_tracebacks_collapse_into_one_actionable_warning(self):
        import logging
        from telegram.error import Conflict
        from live_alerts import CONFLICT_MESSAGE, ConflictLogFilter

        record = logging.LogRecord(
            name="telegram.ext.Updater", level=logging.ERROR, pathname=__file__,
            lineno=1, msg="Exception happened while polling for updates.",
            args=(), exc_info=(Conflict, Conflict("terminated by other getUpdates"), None),
        )
        self.assertTrue(ConflictLogFilter().filter(record))
        self.assertEqual(record.msg, CONFLICT_MESSAGE)
        self.assertIsNone(record.exc_info)
        self.assertEqual(record.levelname, "WARNING")

    def test_unrelated_errors_are_left_untouched(self):
        import logging
        from live_alerts import ConflictLogFilter

        original = "Exception happened while polling for updates."
        record = logging.LogRecord(
            name="telegram.ext.Updater", level=logging.ERROR, pathname=__file__,
            lineno=1, msg=original, args=(),
            exc_info=(ValueError, ValueError("something else"), None),
        )
        self.assertTrue(ConflictLogFilter().filter(record))
        self.assertEqual(record.msg, original)
        self.assertEqual(record.levelname, "ERROR")

    def test_a_competing_poller_is_detected_before_polling_starts(self):
        import asyncio
        from telegram.error import Conflict
        from live_alerts import _another_poller_holds_the_token

        class _Bot:
            def __init__(self, error=None):
                self.error = error

            async def get_updates(self, limit=None, timeout=None):
                if self.error:
                    raise self.error
                return []

        class _App:
            def __init__(self, error=None):
                self.bot = _Bot(error)

        self.assertTrue(asyncio.run(_another_poller_holds_the_token(_App(Conflict("busy")))))
        self.assertFalse(asyncio.run(_another_poller_holds_the_token(_App())))
        # A transient network fault must not disable polling.
        self.assertFalse(asyncio.run(_another_poller_holds_the_token(_App(OSError("net")))))


class PollResilienceTests(unittest.TestCase):
    """Defect: a raising poll cycle killed the loop while /health stayed OK."""

    def test_poll_survives_a_provider_that_raises(self):
        from live_alerts import LiveService

        class _Boom:
            def find_instrument(self, symbol):
                raise RuntimeError("provider exploded")

        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "boom.db")
            status = {"feed": "connected"}
            service = LiveService(store, status)
            service.api = object()
            service.provider = _Boom()
            service.poll()  # must not raise
            self.assertEqual(status["feed"], "degraded")
            store.close()

    def test_scan_index_reports_none_without_a_connection(self):
        from live_alerts import LiveService

        with tempfile.TemporaryDirectory() as temp_dir:
            service = LiveService(LiveStore(Path(temp_dir) / "none.db"), {"feed": "x"})
            self.assertIsNone(service.scan_index("NIFTY", "Nifty 50"))
            service.store.close()
