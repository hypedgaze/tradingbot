"""Optional Redis cache for news and alert deduplication."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class RedisAdapter:
    def __init__(self, redis_url: str | None) -> None:
        self.client = None
        if not redis_url:
            return
        try:
            import redis
            self.client = redis.Redis.from_url(redis_url, decode_responses=True)
            self.client.ping()
        except Exception as error:
            logger.warning("Redis unavailable (%s).", type(error).__name__)
            self.client = None

    def claim_once(self, namespace: str, key: str, ttl_seconds: int = 86400) -> bool:
        if self.client is None:
            return True
        try:
            return bool(self.client.set(f"{namespace}:{key}", "1", nx=True, ex=ttl_seconds))
        except Exception as error:
            logger.warning("Redis claim failed (%s).", type(error).__name__)
            return True
