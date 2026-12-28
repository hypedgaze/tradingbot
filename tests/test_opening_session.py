import unittest
from datetime import datetime, timezone

from market.contracts import Candle, Instrument
from market.opening_session import calculate_opening_state, classify_opening_stage


class OpeningSessionTests(unittest.TestCase):
    def setUp(self):
        self.instrument = Instrument(
            canonical_symbol="NIFTY",
            provider_symbol="Nifty 50",
            provider_instrument_id="10854",
            exchange="NSE",
            instrument_type="INDEX",
        )

    def test_opening_state_records_gap_volume_and_momentum(self):
        now = datetime(2026, 12, 28, 4, 0, tzinfo=timezone.utc)
        candles = []
        for i in range(31):
            timestamp = datetime(2026, 12, 28, 3, 45 + i // 60, i % 60, tzinfo=timezone.utc)
            candles.append(Candle(
                instrument=self.instrument,
                source_timestamp=timestamp,
                collected_at=timestamp,
                timeframe="1m",
                open=25000 + i,
                high=25010 + i,
                low=24990 + i,
                close=25005 + i,
                volume=1000 if i < 30 else 2200,
            ))

        state = calculate_opening_state(candles, [], 24950, now)
        self.assertGreater(state.opening_gap_percent, 0)
        self.assertGreater(state.volume_ratio, 1)
        self.assertIsNotNone(state.opening_range_high)

    def test_opening_stage_is_not_actionable_on_weak_movement(self):
        state = type("OpeningState", (), {
            "opening_gap_percent": 0.01,
            "opening_range_high": 25010,
            "opening_range_low": 24990,
            "current_price": 25002,
            "intrabar_return_percent": 0.01,
            "velocity_per_minute": 0.01,
            "acceleration": 0.01,
            "volume_ratio": 1.0,
            "atr_percent": 0.1,
        })()
        stage, direction, reason, confidence = classify_opening_stage(state)
        self.assertEqual(stage, "NO_TRADE")
        self.assertEqual(direction, "NEUTRAL")
        self.assertLess(confidence, 0.5)


if __name__ == "__main__":
    unittest.main()
