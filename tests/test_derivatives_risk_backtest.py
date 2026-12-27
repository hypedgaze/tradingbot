import unittest
from datetime import datetime, timezone

from market.contracts import Instrument, OptionChain, OptionChainRow, OptionLeg
from market.derivatives_intelligence import analyze_derivatives
from risk.engine import build_trade_plan
from backtesting.engine import run_backtest


class DerivativesRiskBacktestTests(unittest.TestCase):
    def setUp(self):
        self.instrument = Instrument("NIFTY", "Nifty 50", "10854", "NSE", "INDEX")

    def test_derivatives_assessment_calculates_pcr_and_walls(self):
        chain = OptionChain(
            underlying=self.instrument,
            expiry="2026-12-31",
            source_timestamp=datetime.now(timezone.utc),
            collected_at=datetime.now(timezone.utc),
            underlying_ltp=25050,
            rows=(
                OptionChainRow(25000, OptionLeg("CE", 180, 100, 20, 12), OptionLeg("PE", 120, 130, 30, 13)),
                OptionChainRow(25100, OptionLeg("CE", 100, 150, 25, 13), OptionLeg("PE", 150, 100, 20, 14)),
            ),
        )
        result = analyze_derivatives(chain)
        self.assertEqual(result.call_oi, 250)
        self.assertEqual(result.put_oi, 230)
        self.assertEqual(result.call_wall, 25100)
        self.assertEqual(result.put_wall, 25000)
        self.assertAlmostEqual(result.pcr, 230 / 250)

    def test_risk_plan_rejects_missing_atr_and_accepts_valid_setup(self):
        invalid = build_trade_plan("BULLISH", 25000, None, 0.001, 100000)
        valid = build_trade_plan("BULLISH", 25000, 100, 0.001, 100000)
        self.assertFalse(invalid.valid)
        self.assertTrue(valid.valid)
        self.assertGreater(valid.risk_reward, 1.5)

    def test_backtest_engine_reports_metrics_and_trades(self):
        candles = [
            {"timestamp_ms": i, "open": 100, "high": 106, "low": 99, "close": 105}
            for i in range(1, 5)
        ]

        def setup(candle, history):
            if candle["timestamp_ms"] == 1:
                return {"direction": "BULLISH", "entry": 100, "stop": 99, "target": 105}
            return None

        trades, metrics = run_backtest(candles, setup)
        self.assertEqual(len(trades), 1)
        self.assertGreaterEqual(metrics.win_rate, 0)
        self.assertLess(metrics.expectancy, 0)
        self.assertEqual(trades[0].exit, 99)


if __name__ == "__main__":
    unittest.main()
