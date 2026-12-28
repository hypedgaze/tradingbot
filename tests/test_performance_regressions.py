"""Regressions for defects found by profiling a live scan.

Each test pins a fix whose absence was measured, not guessed.
"""

import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from database.live_store import LiveStore
from market.contracts import Candle, Instrument

IST = ZoneInfo("Asia/Kolkata")
INSTRUMENT = Instrument("NIFTY", "NIFTY", "10854", "NSE", "INDEX")


def make_candles(count, base_epoch, timeframe="1m"):
    now = datetime.now(timezone.utc)
    return [
        Candle(
            INSTRUMENT,
            datetime.fromtimestamp(base_epoch + index * 60, timezone.utc),
            now, timeframe, 100.0, 101.0, 99.0, 100.5, 1000, None, True, "test",
        )
        for index in range(count)
    ]


class BulkCandleWriteTests(unittest.TestCase):
    """Defect: a scan opened, committed and closed a connection per candle.

    Measured at 44,194 ms for 200 candles one at a time against 164 ms in a
    single transaction, and it dominated a 31-second scan.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = LiveStore(Path(self.temp.name) / "bulk.db")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_every_candle_is_written(self):
        written = self.store.save_candles(make_candles(50, 1_700_000_000))
        self.assertEqual(written, 50)

    def test_duplicates_are_still_ignored(self):
        candles = make_candles(10, 1_700_000_000)
        self.assertEqual(self.store.save_candles(candles), 10)
        self.assertEqual(self.store.save_candles(candles), 0)

    def test_a_partial_overlap_writes_only_the_new_candles(self):
        self.store.save_candles(make_candles(10, 1_700_000_000))
        overlapping = make_candles(15, 1_700_000_000)
        self.assertEqual(self.store.save_candles(overlapping), 5)

    def test_an_empty_batch_writes_nothing_without_touching_the_database(self):
        self.assertEqual(self.store.save_candles([]), 0)

    def test_a_generator_is_accepted(self):
        written = self.store.save_candles(
            candle for candle in make_candles(5, 1_700_000_000)
        )
        self.assertEqual(written, 5)

    def test_bulk_writing_is_far_faster_than_one_at_a_time(self):
        one_at_a_time_start = time.perf_counter()
        for candle in make_candles(40, 1_700_000_000):
            self.store.save_candle(candle)
        singles = time.perf_counter() - one_at_a_time_start

        bulk_start = time.perf_counter()
        self.store.save_candles(make_candles(40, 1_800_000_000))
        bulk = time.perf_counter() - bulk_start

        # The measured gap was ~270x; 5x leaves ample room for a slow machine
        # while still failing if the per-candle transaction ever comes back.
        self.assertLess(bulk * 5, singles, f"bulk {bulk:.4f}s vs singles {singles:.4f}s")


class ConnectionPragmaTests(unittest.TestCase):
    """Defect: PRAGMA synchronous was set once at init, but it is per-connection."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = LiveStore(Path(self.temp.name) / "pragma.db")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_synchronous_is_normal_on_a_fresh_connection(self):
        self.store.close()  # drop any cached connection
        with self.store._connect() as connection:
            self.assertEqual(connection.execute("PRAGMA synchronous").fetchone()[0], 1)

    def test_foreign_keys_stay_enforced(self):
        with self.store._connect() as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_the_database_still_uses_write_ahead_logging(self):
        with self.store._connect() as connection:
            self.assertEqual(
                connection.execute("PRAGMA journal_mode").fetchone()[0], "wal"
            )


class ConnectionReuseTests(unittest.TestCase):
    """Defect: closing a connection per operation cost ~95 ms in WAL checkpoints."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = LiveStore(Path(self.temp.name) / "reuse.db")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_a_thread_reuses_one_connection(self):
        with self.store._connect() as first:
            pass
        with self.store._connect() as second:
            pass
        self.assertIs(first, second)

    def test_a_failed_operation_rolls_back_and_leaves_the_connection_usable(self):
        with self.assertRaises(sqlite3.OperationalError):
            with self.store._connect() as connection:
                connection.execute("SELECT * FROM a_table_that_does_not_exist")
        self.assertEqual(self.store.save_candles(make_candles(3, 1_700_000_000)), 3)

    def test_close_releases_connections_opened_on_other_threads(self):
        import threading

        opened = []

        def work():
            with self.store._connect() as connection:
                opened.append(connection)

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        self.assertEqual(len(opened), 1)

        # Closing from this thread must succeed: the default same-thread guard
        # rejected it as a ProgrammingError, silently leaking every connection.
        self.store.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            opened[0].execute("SELECT 1")

    def test_the_store_works_as_a_context_manager(self):
        with LiveStore(Path(self.temp.name) / "ctx.db") as store:
            self.assertEqual(store.save_candles(make_candles(2, 1_700_000_000)), 2)

    def test_concurrent_writers_do_not_lose_rows(self):
        import threading

        errors = []

        def writer(offset):
            try:
                self.store.save_candles(make_candles(20, 1_600_000_000 + offset * 10_000))
            except Exception as error:  # pragma: no cover
                errors.append(error)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        with self.store._connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM market_candles").fetchone()[0]
        self.assertEqual(total, 120)


class ExpiryCacheTests(unittest.TestCase):
    """Defect: the expiry list was re-fetched every poll against a rate limit."""

    def provider(self):
        from broker.sahi_adapter import SahiProvider

        calls = {"n": 0}

        class _Api:
            def get_option_expiries(self, instrument_id):
                calls["n"] += 1
                return {"expiries": ["2026-12-29", "2027-01-05"]}

        provider = SahiProvider.__new__(SahiProvider)
        provider.api = _Api()
        from threading import Lock

        provider._expiries = {}
        provider._expiry_lock = Lock()
        return provider, calls

    def test_the_expiry_list_is_fetched_once_per_day(self):
        provider, calls = self.provider()
        first = provider.get_option_expiries(INSTRUMENT)
        second = provider.get_option_expiries(INSTRUMENT)
        self.assertEqual(first, second)
        self.assertEqual(calls["n"], 1)

    def test_refresh_forces_a_new_fetch(self):
        provider, calls = self.provider()
        provider.get_option_expiries(INSTRUMENT)
        provider.get_option_expiries(INSTRUMENT, refresh=True)
        self.assertEqual(calls["n"], 2)

    def test_a_stale_day_is_refetched(self):
        provider, calls = self.provider()
        provider.get_option_expiries(INSTRUMENT)
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date()
        provider._expiries[str(INSTRUMENT.provider_instrument_id)] = (
            yesterday, ("2026-01-01",)
        )
        provider.get_option_expiries(INSTRUMENT)
        self.assertEqual(calls["n"], 2)

    def test_an_empty_response_is_not_cached(self):
        from broker.sahi_adapter import SahiProvider
        from threading import Lock

        calls = {"n": 0}

        class _Api:
            def get_option_expiries(self, instrument_id):
                calls["n"] += 1
                return {"expiries": []}

        provider = SahiProvider.__new__(SahiProvider)
        provider.api = _Api()
        provider._expiries = {}
        provider._expiry_lock = Lock()

        self.assertEqual(provider.get_option_expiries(INSTRUMENT), ())
        self.assertEqual(provider.get_option_expiries(INSTRUMENT), ())
        self.assertEqual(calls["n"], 2, "an empty list must not be cached as truth")


class ScanFailurePropagationTests(unittest.TestCase):
    """Defect: concurrent scans swallowed failures, so /health reported healthy."""

    def test_a_failing_scan_still_marks_the_feed_degraded(self):
        from live_alerts import LiveService

        class _Boom:
            def find_instrument(self, symbol):
                raise RuntimeError("provider exploded")

        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "degrade.db")
            status = {"feed": "connected"}
            service = LiveService(store, status)
            service.api = object()
            service.provider = _Boom()
            service.poll()
            self.assertEqual(status["feed"], "degraded")
            store.close()

    def test_scan_all_returns_one_future_per_index(self):
        from live_alerts import LiveService
        from intelligence.market_engine import INDICES

        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "futures.db")
            service = LiveService(store, {"feed": "connected"})
            service.api = None  # scan_index returns None without a connection
            futures = service.scan_all()
            self.assertEqual(set(futures), set(INDICES))
            for future in futures.values():
                self.assertIsNone(future.result())
            store.close()

    def test_a_scan_failure_is_raised_when_the_future_is_resolved(self):
        from live_alerts import LiveService

        class _Boom:
            def find_instrument(self, symbol):
                raise RuntimeError("provider exploded")

        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "raise.db")
            service = LiveService(store, {"feed": "connected"})
            service.api = object()
            service.provider = _Boom()
            futures = service.scan_all()
            with self.assertRaises(RuntimeError):
                next(iter(futures.values())).result()
            store.close()


class OpeningBaselineTests(unittest.TestCase):
    """The prior-session volume baseline the rewritten opening calculation needs."""

    def candles_for(self, days, volume, timeframe_minutes=15):
        from market.contracts import Candle

        out = []
        now = datetime.now(timezone.utc)
        for day in days:
            for slot in range(3):
                stamp = datetime(
                    day.year, day.month, day.day, 9, 15 + slot * timeframe_minutes,
                    tzinfo=IST,
                ).astimezone(timezone.utc)
                out.append(Candle(
                    INSTRUMENT, stamp, now, "15m",
                    100.0, 101.0, 99.0, 100.5,
                    volume if slot == 0 else volume * 3, None, True, "test",
                ))
        return out

    def test_the_baseline_is_the_median_opening_rate_of_prior_sessions(self):
        from live_alerts import opening_volume_baseline

        today = datetime(2026, 12, 29).date()
        days = [datetime(2026, 12, d).date() for d in (24, 26, 28)]
        candles = self.candles_for(days, volume=1500)
        # 1500 over a 15-minute candle is 100 per minute.
        self.assertAlmostEqual(opening_volume_baseline(candles, today, 15), 100.0)

    def test_todays_candles_are_excluded_from_the_baseline(self):
        from live_alerts import opening_volume_baseline

        today = datetime(2026, 12, 29).date()
        candles = self.candles_for([today], volume=1500)
        self.assertIsNone(opening_volume_baseline(candles, today, 15))

    def test_no_prior_sessions_gives_no_baseline(self):
        from live_alerts import opening_volume_baseline

        self.assertIsNone(opening_volume_baseline([], datetime(2026, 12, 29).date(), 15))


class ResampleTests(unittest.TestCase):
    """The higher-timeframe view used for multi-timeframe agreement."""

    def rows(self, count):
        return [
            [index * 60000, 100.0 + index, 110.0 + index, 90.0 + index, 105.0 + index, 10]
            for index in range(count)
        ]

    def test_candles_fold_into_larger_ones(self):
        from live_alerts import resample_candles

        folded = resample_candles(self.rows(8), 4)
        self.assertEqual(len(folded), 2)
        self.assertEqual(folded[0][0], 0)              # first open time
        self.assertEqual(folded[0][1], 100.0)          # first open
        self.assertEqual(folded[0][4], 108.0)          # last close
        self.assertEqual(folded[0][2], 113.0)          # highest high
        self.assertEqual(folded[0][3], 90.0)           # lowest low
        self.assertEqual(folded[0][5], 40)             # summed volume

    def test_a_partial_trailing_bucket_is_dropped(self):
        from live_alerts import resample_candles

        self.assertEqual(len(resample_candles(self.rows(10), 4)), 2)

    def test_a_factor_of_one_changes_nothing(self):
        from live_alerts import resample_candles

        rows = self.rows(3)
        self.assertEqual(resample_candles(rows, 1), rows)

    def test_too_few_candles_fold_into_nothing(self):
        from live_alerts import resample_candles

        self.assertEqual(resample_candles(self.rows(3), 4), [])


if __name__ == "__main__":
    unittest.main()
