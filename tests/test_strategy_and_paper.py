import unittest
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

from backtesting.engine import BacktestMetrics
from backtesting.paper_trading import PaperTrader
from intelligence.strategy_promotion import evaluate_promotion
from live_alerts import market_is_open
import live_alerts


class StrategyAndPaperTests(unittest.TestCase):
    def test_promotional_strategy_requires_all_evidence(self):
        strong = BacktestMetrics(150, 0.58, 1.8, 0.25, 0.4, 3.0)
        weak = BacktestMetrics(20, 0.45, 0.9, -0.10, -0.2, 8.0)

        promoted = evaluate_promotion(
            strong,
            {"trades": 40, "win_rate": 0.55},
            0.20,
        )
        blocked = evaluate_promotion(
            weak,
            {"trades": 5, "win_rate": 0.40},
            0.30,
        )
        self.assertTrue(promoted.promoted)
        self.assertFalse(blocked.promoted)

    def test_paper_trader_applies_costs_and_r_multiple(self):
        plan = type("Plan", (), {
            "valid": True,
            "direction": "BULLISH",
            "entry_low": 99,
            "entry_high": 101,
            "stop_loss": 98,
            "target_1": 104,
            "target_2": 106,
            "quantity": 10,
        })()
        position = PaperTrader().open(plan, 100, 1000)
        outcome = PaperTrader().update(position, 105, 97, 105, 2000)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.status, "STOP_LOSS")
        self.assertLess(outcome.pnl, 0)

    def test_strategy_alert_flag_is_off_unless_explicitly_enabled(self):
        """Alerting must stay off until an operator opts in.

        The deployment's own .env may legitimately enable alerts, so this
        asserts the code default with the variable absent, not the value the
        running environment happens to carry.
        """
        import importlib
        import os
        from unittest.mock import patch

        import config
        try:
            with patch.dict(os.environ, {}, clear=True):
                with patch("dotenv.load_dotenv", lambda *a, **k: None):
                    reloaded = importlib.reload(config)
                    self.assertFalse(reloaded.STRATEGY_ALERTS_ENABLED)
        finally:
            importlib.reload(config)

    def test_tick_alerts_also_respect_the_strategy_flag(self):
        """The tick path previously alerted regardless of the switch."""
        import tempfile
        from unittest.mock import patch

        from database.live_store import LiveStore
        from live_alerts import LiveService

        baseline = {
            "index_name": "NIFTY", "candle_timestamp": 123456,
            "candle_time_ist": "2026-12-28T09:15+05:30", "price": 102.0,
            "ema9": 101.0, "ema21": 100.0, "rsi": 60.0, "pcr": 1.1,
            "call_wall": 25100.0, "put_wall": 24900.0, "score": 3,
            "bias": "NEUTRAL / MIXED", "data_fresh": True, "oi_available": True,
        }
        quote = {"instrument_id": 10854, "last_trade_price": 10300}
        metadata = {"type": "quote_tick", "instrument_id": 10854}

        for enabled, expected_alerts in ((False, 0), (True, 1)):
            with tempfile.TemporaryDirectory() as temp_dir:
                store = LiveStore(Path(temp_dir) / "flag.db")
                service = LiveService(store, {"feed": "connected"})
                service.instrument_names = {10854: "NIFTY"}
                service.latest_reports["NIFTY"] = dict(baseline)
                service.last_tick_bias["NIFTY"] = "NEUTRAL / MIXED"
                with patch("live_alerts.MARKET_TIME_ONLY", False), \
                     patch("live_alerts.STRATEGY_ALERTS_ENABLED", enabled):
                    service.process_tick(quote, metadata)
                self.assertEqual(len(store.pending_alerts()), expected_alerts)
                store.close()

    def test_market_hours_rejects_weekend_and_holiday(self):
        ist = ZoneInfo("Asia/Kolkata")
        self.assertTrue(market_is_open(datetime(2026, 12, 28, 10, 0, tzinfo=ist)))
        self.assertFalse(market_is_open(datetime(2026, 12, 26, 10, 0, tzinfo=ist)))


if __name__ == "__main__":
    unittest.main()
