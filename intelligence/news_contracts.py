"""Provider-neutral financial news and event contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class NewsArticle:
    source: str
    title: str
    summary: str
    url: str | None
    published_at: datetime
    collected_at: datetime
    source_type: str = "news"


@dataclass(frozen=True)
class NewsEvent:
    event_type: str
    source: str
    source_url: str | None
    affected_assets: tuple[str, ...]
    sentiment: str
    impact_level: str
    event_timestamp: datetime
    summary: str
    confidence: float
    evidence: dict = field(default_factory=dict)
