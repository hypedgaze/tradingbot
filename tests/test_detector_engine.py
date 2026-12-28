import tempfile
import unittest
from pathlib import Path

from analysis.detector_engine import build_default_registry
from database.live_store import LiveStore


CANDLES = [
    {
        "open": 100 + i * 0.2,
        "high": 101 + i * 0.2,
        "low": 99 + i * 0.2,
        "close": 100.5 + i * 0.25,
        "volume": 1000 + (i % 11) * 100,
    }
    for i in range(120)
]


class DetectorEngineTests(unittest.TestCase):
    def test_default_registry_contains_more_than_100_detectors(self):
        registry = build_default_registry()
        self.assertGreater(len(registry.detectors), 100)

    def test_registry_returns_deterministic_detections(self):
        registry = build_default_registry()
        first = registry.run(CANDLES)
        second = registry.run(CANDLES)
        self.assertEqual(len(first), len(second))
        self.assertEqual(
            tuple((item.detector_id, item.direction, item.strength) for item in first),
            tuple((item.detector_id, item.direction, item.strength) for item in second),
        )

    def test_live_store_persists_detector_features(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = LiveStore(Path(temp_dir) / "detectors.db")
            detections = build_default_registry().run(CANDLES)
            saved = store.save_detections("NIFTY", "15m", 1766908800000, detections)
            self.assertGreater(saved, 0)
            store.close()


if __name__ == "__main__":
    unittest.main()
