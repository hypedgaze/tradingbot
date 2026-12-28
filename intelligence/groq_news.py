"""Groq inference adapter for structured financial-news event extraction."""

from __future__ import annotations

from datetime import timezone

from intelligence.groq_client import GroqClient, GroqNewsExtraction
from intelligence.news_contracts import NewsArticle, NewsEvent


SYSTEM_PROMPT = """You are a financial-news extraction service.
Return only valid JSON. Do not provide investment advice.
Schema:
{
  "event_type": "monetary_policy|economic_release|corporate_disclosure|geopolitical|sector_event|central_bank|earnings|other",
  "affected_assets": ["NIFTY", "BANKNIFTY", "INDIA", "SECTOR_NAME", "SYMBOL"],
  "sentiment": "BULLISH|BEARISH|MIXED|NEUTRAL",
  "impact_level": "LOW|MEDIUM|HIGH",
  "summary": "concise factual summary",
  "confidence": 0.0,
  "is_new": true,
  "market_already_expected": false,
  "reasoning": "brief factual context"
}
Use 0.0 to 1.0 for confidence. Classify the text only; do not infer guaranteed market outcomes."""


class GroqNewsExtractor:
    def __init__(self, api_key: str | None = None, model: str | None = None, client: GroqClient | None = None):
        self.client = client or GroqClient(api_key=api_key, model=model)

    def extract(self, article: NewsArticle) -> NewsEvent | None:
        parsed = self.client.complete_structured(
            SYSTEM_PROMPT,
            {
                "title": article.title,
                "summary": article.summary,
                "source": article.source,
                "published_at": article.published_at.isoformat(),
            },
            GroqNewsExtraction,
        )
        if not isinstance(parsed, GroqNewsExtraction):
            return None

        allowed_event_types = {"monetary_policy", "economic_release", "corporate_disclosure", "geopolitical", "sector_event", "central_bank", "earnings", "other"}
        event_type = parsed.event_type.strip().lower()
        if event_type not in allowed_event_types:
            event_type = "other"

        return NewsEvent(
            event_type=event_type,
            source=article.source,
            source_url=article.url,
            affected_assets=tuple(parsed.affected_assets or ["INDIA"]),
            sentiment=parsed.sentiment,
            impact_level=parsed.impact_level,
            event_timestamp=article.published_at.astimezone(timezone.utc),
            summary=parsed.summary or article.title,
            confidence=parsed.confidence,
            evidence={
                "is_new": parsed.is_new,
                "market_already_expected": parsed.market_already_expected,
                "reasoning": parsed.reasoning,
            },
        )
