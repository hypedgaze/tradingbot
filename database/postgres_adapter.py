"""Optional best-effort PostgreSQL mirror for normalized market intelligence data."""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


class PostgresMirror:
    def __init__(self, database_url: str | None) -> None:
        self.database_url = database_url
        self.available = False
        if not database_url:
            return
        try:
            import psycopg
            connection = psycopg.connect(database_url)
            connection.close()
            self.available = True
        except Exception as error:
            logger.warning("PostgreSQL mirror unavailable (%s).", type(error).__name__)

    def write_json(self, table_name: str, key: str, payload: dict[str, Any]) -> bool:
        if not self.database_url or not self.available:
            return False
        allowed = {"market_reports", "news_events", "market_signals", "trade_outcomes", "alert_history"}
        if table_name not in allowed:
            return False
        try:
            import psycopg
            with psycopg.connect(self.database_url) as connection:
                connection.execute(
                    f"""CREATE TABLE IF NOT EXISTS {table_name}
                       (key TEXT PRIMARY KEY, payload_json JSONB NOT NULL, updated_at TIMESTAMPTZ DEFAULT NOW())"""
                )
                connection.execute(
                    f"""INSERT INTO {table_name}(key,payload_json,updated_at)
                       VALUES (%s,%s,NOW())
                       ON CONFLICT(key) DO UPDATE SET payload_json=EXCLUDED.payload_json, updated_at=NOW()""",
                    (key, json.dumps(payload)),
                )
            return True
        except Exception as error:
            logger.warning("PostgreSQL write failed (%s).", type(error).__name__)
            return False
