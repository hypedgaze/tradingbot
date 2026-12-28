import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from broker.sahi_adapter import SahiProvider
from database.live_store import LiveStore
from market.contracts import Candle, Instrument, QuoteTick, utcnow


class MockSahiApi:
    def get_instruments(self):
        return [{"id": 10854, "company_name": "Nifty 50", "symbol": "NIFTY", "exchange": "NSE"}]

    def get_candle_history(self, instrument_id, timeframe, start_ms, end_ms):
        timestamp = int(datetime(2026, 12, 28, 9, 15, tzinfo=timezone.utc).timestamp() * 1000)
        return [[timestamp, 2500000, 2510000, 2495000, 2505000, 1000]]

    def get_quotes(self, instrument_id):
        return {"data": {str(instrument_id): {"last_trade_price": 2505400, "bid_price": 2505300, "ask_price": 2505500, "volume_today": 12345}}}

    def get_option_expiries(self, instrument_id):
        return {"expiries": ["2026-12-31"]}

    def get_option_chain(self, instrument_id, expiry):
        return {
            "expiry": expiry,
            "last_price": 2505400,
            "strikes": [{
                "strike": 2500000,
                "ce": {"last_trade_price": 18000, "open_interest": 100, "volume_today": 20, "implied_volatility": 12.5, "greeks": {"delta": 0.6}},
                "pe": {"last_trade_price": 12000, "open_interest": 130, "volume_today": 30, "implied_volatility": 13.2, "greeks": {"delta": -0.4}},
            }],
        }


class MarketContractTests(unittest.TestCase):
    def setUp(self):
        self.instrument = Instrument(
            canonical_symbol="NIFTY",
            provider_symbol="Nifty 50",
            provider_instrument_id="10854",
            exchange="NSE",
            instrument_type="INDEX",
        )

    def test_exact_index_names_are_not_confused_with_nifty_etfs(self):
        provider = SahiProvider(MockSahiApi())
        instruments = provider.get_instruments()
        self.assertEqual(instruments[0].canonical_symbol, "NIFTY")

    def test_sahi_quote_is_normalized_to_rupees(self):
        provider = SahiProvider(MockSahiApi())
        tick = provider.get_quote(self.instrument)
        self.assertEqual(tick.ltp, 25054.0)
        self.assertEqual(tick.bid, 25053.0)
        self.assertEqual(tick.ask, 25055.0)

    def test_sahi_candle_is_normalized_to_rupees_and_utc(self):
        provider = SahiProvider(MockSahiApi())
        now = datetime.now(timezone.utc)
        candles = provider.get_candles(self.instrument, "15m", now - timedelta(days=1), now)
        self.assertEqual(len(candles), 1)
        self.assertEqual(candles[0].open, 25000.0)
        self.assertEqual(candles[0].close, 25050.0)
        self.assertEqual(candles[0].source_timestamp.tzinfo, timezone.utc)

    def test_sahi_option_chain_normalizes_legs_and_greeks(self):
        provider = SahiProvider(MockSahiApi())
        chain = provider.get_option_chain(self.instrument, "2026-12-31")
        self.assertIsNotNone(chain)
        self.assertEqual(chain.underlying_ltp, 25054.0)
        self.assertEqual(chain.rows[0].strike, 25000.0)
        self.assertEqual(chain.rows[0].call.ltp, 180.0)
        self.assertEqual(chain.rows[0].call.delta, 0.6)
        self.assertEqual(chain.rows[0].put.delta, -0.4)

    def test_live_store_persists_candle_and_tick(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "test.db")
            now = utcnow()
            candle = Candle(
                instrument=self.instrument,
                source_timestamp=now,
                collected_at=now,
                timeframe="15m",
                open=25000,
                high=25100,
                low=24900,
                close=25050,
                volume=1000,
            )
            tick = QuoteTick(
                instrument=self.instrument,
                source_timestamp=now,
                collected_at=now,
                ltp=25050,
                bid=25049,
                ask=25051,
                volume=1000,
                source="test",
            )
            self.assertTrue(store.save_candle(candle))
            self.assertFalse(store.save_candle(candle))
            self.assertTrue(store.save_quote_tick(tick))
            store.close()


if __name__ == "__main__":
    unittest.main()
