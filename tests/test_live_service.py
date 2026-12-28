import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from database.live_store import LiveStore
from live_alerts import LiveService, market_is_open


class LiveServiceTests(unittest.TestCase):
    def test_live_quote_can_queue_a_gated_bias_transition(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "test.db")
            service = LiveService(store, {"feed": "connected"})
            service.instrument_names = {10854: "NIFTY"}
            service.latest_reports["NIFTY"] = {
                "index_name": "NIFTY",
                "candle_timestamp": 123456,
                "candle_time_ist": "2026-12-28T09:15+05:30",
                "price": 102.0,
                "ema9": 101.0,
                "ema21": 100.0,
                "rsi": 60.0,
                "pcr": 1.1,
                "call_wall": 25100.0,
                "put_wall": 24900.0,
                "score": 3,
                "bias": "NEUTRAL / MIXED",
                "data_fresh": True,
                "oi_available": True,
            }
            service.last_tick_bias["NIFTY"] = "NEUTRAL / MIXED"
            quote = {"instrument_id": 10854, "last_trade_price": 10300}
            metadata = {"type": "quote_tick", "instrument_id": 10854}

            with patch("live_alerts.MARKET_TIME_ONLY", False):
                service.process_tick(quote, metadata)

            alert = store.pending_alerts()[0]
            self.assertIn("NIFTY BULLISH", alert["message"])
            self.assertIn("live quote tick", alert["message"])
            store.close()

    def test_nse_market_session_window_and_weekend(self):
        ist = ZoneInfo("Asia/Kolkata")
        self.assertTrue(market_is_open(datetime(2026, 12, 28, 10, 0, tzinfo=ist)))
        self.assertFalse(market_is_open(datetime(2026, 12, 28, 8, 0, tzinfo=ist)))
        self.assertFalse(market_is_open(datetime(2026, 12, 26, 10, 0, tzinfo=ist)))


if __name__ == "__main__":
    unittest.main()
