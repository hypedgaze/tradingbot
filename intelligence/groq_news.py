"""Groq inference adapter for structured financial-news event extraction."""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import timezone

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
    def __init__(self, api_key: str | None = None, model: str | None = None):
        self.api_key = api_key or os.getenv("GROQ_API_KEY")
        self.model = model or os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

    def extract(self, article: NewsArticle) -> NewsEvent | None:
        if not self.api_key:
            return None
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps({
                    "title": article.title,
                    "summary": article.summary,
                    "source": article.source,
                    "published_at": article.published_at.isoformat(),
                })},
            ],
        }
        request = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read())
        content = result["choices"][0]["message"]["content"]
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return None

        allowed_event_types = {"monetary_policy", "economic_release", "corporate_disclosure", "geopolitical", "sector_event", "central_bank", "earnings", "other"}
        allowed_sentiment = {"BULLISH", "BEARISH", "MIXED", "NEUTRAL"}
        allowed_impact = {"LOW", "MEDIUM", "HIGH"}
        event_type = str(parsed.get("event_type", "other")).lower()
        sentiment = str(parsed.get("sentiment", "NEUTRAL")).upper()
        impact_level = str(parsed.get("impact_level", "LOW")).upper()
        if event_type not in allowed_event_types:
            event_type = "other"
        if sentiment not in allowed_sentiment:
            sentiment = "NEUTRAL"
        if impact_level not in allowed_impact:
            impact_level = "LOW"
        try:
            confidence = min(1.0, max(0.0, float(parsed.get("confidence", 0))))
        except (TypeError, ValueError):
            confidence = 0.0
        assets = tuple(
            str(asset).strip().upper()
            for asset in parsed.get("affected_assets", [])
            if str(asset).strip()
        )
        return NewsEvent(
            event_type=event_type,
            source=article.source,
            source_url=article.url,
            affected_assets=assets or ("INDIA",),
            sentiment=sentiment,
            impact_level=impact_level,
            event_timestamp=article.published_at.astimezone(timezone.utc),
            summary=str(parsed.get("summary") or article.title).strip(),
            confidence=confidence,
            evidence={
                "is_new": bool(parsed.get("is_new", True)),
                "market_already_expected": bool(parsed.get("market_already_expected", False)),
                "reasoning": str(parsed.get("reasoning", "")),
            },
        )
