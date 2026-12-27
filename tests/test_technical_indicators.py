import unittest
from datetime import datetime, timezone

from analysis.technical_indicators import (
    calculate_session_vwap,
    determine_market_bias,
)


class TechnicalIndicatorTests(unittest.TestCase):
    def test_session_vwap_returns_none_when_volume_is_zero(self):
        timestamp_ms = int(
            datetime(2026, 12, 28, 4, 0, tzinfo=timezone.utc).timestamp()
            * 1000
        )
        candles = [(timestamp_ms, 10000, 10100, 9900, 10050, 0)]

        self.assertIsNone(calculate_session_vwap(candles))

    def test_missing_vwap_does_not_confirm_market_bias(self):
        bias = determine_market_bias(
            latest_price=101,
            ema20=100,
            ema50=99,
            rsi=60,
            vwap=None,
        )

        self.assertEqual(bias, "NEUTRAL / MIXED")

    def test_market_bias_requires_all_confirmations(self):
        bullish = determine_market_bias(101, 100, 99, 60, 100)
        bearish = determine_market_bias(98, 99, 100, 40, 99)
        mixed = determine_market_bias(101, 100, 99, 60, 102)

        self.assertEqual(bullish, "BULLISH")
        self.assertEqual(bearish, "BEARISH")
        self.assertEqual(mixed, "NEUTRAL / MIXED")


if __name__ == "__main__":
    unittest.main()
