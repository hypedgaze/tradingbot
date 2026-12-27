"""Official/RSS news ingestion with duplicate detection and source metadata."""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.request import Request, urlopen

from intelligence.news_contracts import NewsArticle


def _event_timestamp(node: dict) -> datetime:
    value = node.get("pubDate") or node.get("published") or node.get("updated")
    if value:
        try:
            parsed = parsedate_to_datetime(str(value))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            pass
    return datetime.now(timezone.utc)


def fetch_rss_feed(url: str, source: str, timeout: float = 15) -> tuple[NewsArticle, ...]:
    request = Request(url, headers={"User-Agent": "FNO-Intelligence/1.0"})
    with urlopen(request, timeout=timeout) as response:
        root = ET.fromstring(response.read())
    articles = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        summary = (item.findtext("description") or item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or "").strip()
        article_url = (item.findtext("link") or None)
        pub_text = item.findtext("pubDate")
        node = {"pubDate": pub_text}
        published = _event_timestamp(node)
        if not title:
            continue
        articles.append(NewsArticle(
            source=source,
            title=title,
            summary=summary,
            url=article_url,
            published_at=published,
            collected_at=datetime.now(timezone.utc),
        ))

    if not articles:
        namespace = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("atom:entry", namespace):
            title = (entry.findtext("atom:title", default="", namespaces=namespace) or "").strip()
            summary = (entry.findtext("atom:summary", default="", namespaces=namespace) or "").strip()
            link_node = entry.find("atom:link", namespace)
            article_url = link_node.get("href") if link_node is not None else None
            pub_text = entry.findtext("atom:updated", default="", namespaces=namespace)
            published = _event_timestamp({"updated": pub_text})
            if title:
                articles.append(NewsArticle(source, title, summary, article_url, published, datetime.now(timezone.utc)))
    return tuple(articles)


def article_hash(article: NewsArticle) -> str:
    identity = f"{article.source}|{article.title}|{article.url or ''}|{article.published_at.isoformat()}"
    return hashlib.sha256(identity.encode()).hexdigest()
