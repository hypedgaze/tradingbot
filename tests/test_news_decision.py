import unittest
from datetime import datetime, timezone

from intelligence.news_contracts import NewsArticle, NewsEvent
from intelligence.news_ingestion import article_hash
from intelligence.decision_engine import decide


class NewsDecisionTests(unittest.TestCase):
    def test_article_hash_is_deterministic(self):
        published = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
        article = NewsArticle("RBI", "Policy review", "Rate decision", "https://example.com", published, published)
        self.assertEqual(article_hash(article), article_hash(article))
        self.assertEqual(len(article_hash(article)), 64)

    def test_decision_engine_returns_no_trade_for_stale_data(self):
        decision = decide(
            higher_timeframe_direction="BULLISH",
            detections=[],
            derivatives={"pcr": 1.3, "call_oi_change": 10, "put_oi_change": 20},
            news_events=[],
            risk_valid=True,
            data_fresh=False,
        )
        self.assertEqual(decision.direction, "NO_TRADE")
        self.assertIn("Data freshness failed", decision.reasons)

    def test_decision_engine_combines_supporting_evidence(self):
        event = NewsEvent(
            "monetary_policy", "RBI", None, ("BANKNIFTY",), "BULLISH", "HIGH",
            datetime.now(timezone.utc), "Policy supportive", 0.9,
        )
        decision = decide(
            higher_timeframe_direction="BULLISH",
            detections=[],
            derivatives={"pcr": 1.3, "call_oi_change": 10, "put_oi_change": 20},
            news_events=[event],
            risk_valid=True,
            data_fresh=True,
        )
        self.assertIn(decision.direction, {"BULLISH", "NO_TRADE"})


if __name__ == "__main__":
    unittest.main()
