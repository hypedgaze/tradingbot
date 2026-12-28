import os
import unittest

from database.firebase_adapter import FirebaseMirror
from intelligence.groq_client import GroqClient, GroqNewsExtraction
from intelligence.groq_news import GroqNewsExtractor
from intelligence.news_contracts import NewsArticle
from datetime import datetime, timezone


class FakeFirestore:
    def __init__(self):
        self.records = {}

    def collection(self, name):
        return FakeCollection(self.records, name)


class FakeCollection:
    def __init__(self, records, name):
        self.records = records
        self.name = name

    def document(self, document_id):
        return FakeDocument(self.records, self.name, document_id)


class FakeDocument:
    def __init__(self, records, collection, document_id):
        self.records = records
        self.collection = collection
        self.document_id = document_id

    def set(self, payload, merge=False):
        self.records[(self.collection, self.document_id)] = payload


class GroqFirebaseTests(unittest.TestCase):
    def test_groq_schema_normalizes_values(self):
        extraction = GroqNewsExtraction.model_validate({
            "event_type": "earnings",
            "affected_assets": [" nifty ", "NIFTY", "banknifty"],
            "sentiment": "bullish",
            "impact_level": "high",
            "summary": "Company announced supportive results.",
            "confidence": 1.8,
            "is_new": True,
            "market_already_expected": False,
        })
        self.assertEqual(extraction.sentiment, "BULLISH")
        self.assertEqual(extraction.impact_level, "HIGH")
        self.assertEqual(extraction.confidence, 1.0)
        self.assertEqual(extraction.affected_assets, ["NIFTY", "BANKNIFTY"])

    def test_groq_missing_key_is_non_fatal_fallback(self):
        client = GroqClient(api_key="")
        self.assertFalse(client.configured)
        self.assertIsNone(client.complete_structured("test", {}, GroqNewsExtraction))

    def test_firebase_disabled_is_noop(self):
        mirror = FirebaseMirror(enabled=False, project_id=None, credentials_json=None, credentials_path=None)
        self.assertFalse(mirror.write("telegram_users", "123", {"status": "PENDING"}))

    def test_firebase_fake_firestorers_application_data(self):
        mirror = FirebaseMirror(enabled=True, project_id="test-project", credentials_json=None, credentials_path=None)
        fake = FakeFirestore()
        mirror.db = fake
        self.assertTrue(mirror.write("telegram_users", "123", {"status": "PENDING"}))
        self.assertEqual(fake.records[("telegram_users", "123")]["status"], "PENDING")

    @unittest.skipUnless(bool(os.getenv("GROQ_API_KEY") or __import__("config").GROQ_API_KEY), "GROQ_API_KEY is not configured")
    def test_real_groq_structured_connectivity(self):
        from config import GROQ_API_KEY, GROQ_MODEL
        client = GroqClient(api_key=GROQ_API_KEY, model=GROQ_MODEL, max_retries=2)
        article = NewsArticle(
            source="integration-test",
            title="Central bank maintains policy rates",
            summary="The central bank announced no change to policy rates.",
            url=None,
            published_at=datetime.now(timezone.utc),
            collected_at=datetime.now(timezone.utc),
        )
        event = GroqNewsExtractor(client=client).extract(article)
        self.assertIsNotNone(event)
        self.assertIn(event.sentiment, {"BULLISH", "BEARISH", "MIXED", "NEUTRAL"})


if __name__ == "__main__":
    unittest.main()
