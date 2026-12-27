import unittest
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

    def test_strategy_alert_flag_is_off_by_default(self):
        self.assertFalse(live_alerts.STRATEGY_ALERTS_ENABLED)

    def test_market_hours_rejects_weekend_and_holiday(self):
        ist = ZoneInfo("Asia/Kolkata")
        self.assertTrue(market_is_open(datetime(2026, 12, 28, 10, 0, tzinfo=ist)))
        self.assertFalse(market_is_open(datetime(2026, 12, 26, 10, 0, tzinfo=ist)))


if __name__ == "__main__":
    unittest.main()
