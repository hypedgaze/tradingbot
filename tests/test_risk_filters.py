import unittest

from risk.filters import qualifying_bias


class RiskFilterTests(unittest.TestCase):
    def report(self, **overrides):
        report = {
            "data_fresh": True,
            "oi_available": True,
            "pcr": 1.0,
            "score": 3,
            "rsi": 60.0,
            "ema9": 101.0,
            "ema21": 100.0,
            "price": 102.0,
        }
        report.update(overrides)
        return report

    def test_bullish_requires_fresh_complete_confluence(self):
        self.assertEqual(qualifying_bias(self.report()), "BULLISH")
        self.assertEqual(qualifying_bias(self.report(data_fresh=False)), "NEUTRAL / MIXED")
        self.assertEqual(qualifying_bias(self.report(oi_available=False)), "NEUTRAL / MIXED")
        self.assertEqual(qualifying_bias(self.report(pcr=None)), "NEUTRAL / MIXED")

    def test_bearish_confirmation_and_mixed_data(self):
        bearish = self.report(score=-3, rsi=40, ema9=99, ema21=100, price=98)
        self.assertEqual(qualifying_bias(bearish), "BEARISH")
        self.assertEqual(qualifying_bias(self.report(ema9=None)), "NEUTRAL / MIXED")


if __name__ == "__main__":
    unittest.main()
