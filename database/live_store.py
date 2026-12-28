"""SQLite persistence for live reports, option snapshots, users and alert delivery."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from market.contracts import Candle, QuoteTick


logger = logging.getLogger("fno.store")


class LiveStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._connections_lock = threading.Lock()
        self._initialize()

    def _open(self) -> sqlite3.Connection:
        # Each thread uses only its own connection; close() is the one call
        # that crosses threads, and the default guard rejects it as a
        # ProgrammingError, which silently leaked every connection.
        connection = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        # synchronous is a per-connection setting, unlike journal_mode, which
        # the database file remembers. Setting it only in _initialize left every
        # later connection on the FULL default, fsyncing on each commit.
        connection.execute("PRAGMA synchronous = NORMAL")
        with self._connections_lock:
            self._connections.append(connection)
        return connection

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Yield this thread's connection, committing on success.

        Opening and closing a connection per operation cost about 95 ms in
        close alone, because closing the last connection checkpoints the WAL.
        One connection per thread keeps the existing commit-per-operation
        semantics while removing that cost. No store method opens a connection
        inside another's block, so reuse cannot collapse a nested transaction.
        """
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = self._open()
            self._local.connection = connection
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    def close(self) -> None:
        """Close every connection this store has opened, on any thread.

        Windows will not delete a database file while a handle is open, so
        tests and shutdown paths need all of them released, not just the
        caller's.
        """
        with self._connections_lock:
            connections = list(self._connections)
            self._connections.clear()
        for connection in connections:
            try:
                connection.close()
            except sqlite3.Error as error:
                logger.warning("Could not close a database connection: %s", error)
        self._local = threading.local()

    def __enter__(self) -> "LiveStore":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS option_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at INTEGER NOT NULL,
                    index_name TEXT NOT NULL,
                    expiry TEXT NOT NULL,
                    underlying REAL,
                    strike REAL NOT NULL,
                    option_type TEXT NOT NULL,
                    oi INTEGER,
                    volume INTEGER,
                    ltp REAL,
                    iv REAL
                );
                CREATE INDEX IF NOT EXISTS idx_option_history
                ON option_snapshots(index_name, expiry, captured_at, strike, option_type);

                CREATE TABLE IF NOT EXISTS market_candles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_symbol TEXT NOT NULL,
                    provider_symbol TEXT NOT NULL,
                    provider_instrument_id TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    source_timestamp INTEGER NOT NULL,
                    collected_at INTEGER NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume INTEGER,
                    open_interest INTEGER,
                    is_complete INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    UNIQUE(provider_instrument_id, timeframe, source_timestamp)
                );
                CREATE INDEX IF NOT EXISTS idx_market_candles
                ON market_candles(canonical_symbol, timeframe, source_timestamp);

                CREATE TABLE IF NOT EXISTS market_ticks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_symbol TEXT NOT NULL,
                    provider_symbol TEXT NOT NULL,
                    provider_instrument_id TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    source_timestamp INTEGER NOT NULL,
                    collected_at INTEGER NOT NULL,
                    ltp REAL,
                    bid REAL,
                    ask REAL,
                    volume INTEGER,
                    open_interest INTEGER,
                    source TEXT NOT NULL,
                    UNIQUE(provider_instrument_id, source_timestamp)
                );
                CREATE INDEX IF NOT EXISTS idx_market_ticks
                ON market_ticks(canonical_symbol, source_timestamp);

                CREATE TABLE IF NOT EXISTS market_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    index_name TEXT NOT NULL,
                    candle_timestamp INTEGER NOT NULL,
                    captured_at INTEGER NOT NULL,
                    report_json TEXT NOT NULL,
                    UNIQUE(index_name, candle_timestamp)
                );
                CREATE INDEX IF NOT EXISTS idx_market_reports
                ON market_reports(index_name, candle_timestamp, captured_at);

                CREATE TABLE IF NOT EXISTS groq_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL,
                    completion_tokens INTEGER NOT NULL,
                    total_tokens INTEGER NOT NULL,
                    estimated_cost REAL
                );
                CREATE INDEX IF NOT EXISTS idx_groq_usage_time
                ON groq_usage(captured_at);

                CREATE TABLE IF NOT EXISTS service_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_name TEXT NOT NULL,
                    instrument TEXT,
                    event_ms INTEGER NOT NULL,
                    detail_json TEXT,
                    UNIQUE(event_name, instrument, event_ms)
                );
                CREATE INDEX IF NOT EXISTS idx_service_events
                ON service_events(event_name, instrument, event_ms);

                CREATE TABLE IF NOT EXISTS latency_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    instrument TEXT NOT NULL,
                    signal_key TEXT NOT NULL,
                    exchange_event_ms INTEGER,
                    data_received_ms INTEGER,
                    candle_completion_ms INTEGER,
                    analysis_start_ms INTEGER,
                    analysis_complete_ms INTEGER,
                    signal_generation_ms INTEGER,
                    telegram_submission_ms INTEGER,
                    telegram_response_ms INTEGER,
                    data_latency_ms INTEGER,
                    analysis_latency_ms INTEGER,
                    signal_latency_ms INTEGER,
                    telegram_latency_ms INTEGER,
                    total_latency_ms INTEGER,
                    created_at INTEGER NOT NULL,
                    UNIQUE(instrument, signal_key)
                );
                CREATE INDEX IF NOT EXISTS idx_latency_records
                ON latency_records(instrument, created_at);

                CREATE TABLE IF NOT EXISTS opening_session_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    instrument TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    previous_close REAL,
                    opening_gap_percent REAL,
                    opening_range_high REAL,
                    opening_range_low REAL,
                    current_price REAL,
                    intrabar_return_percent REAL,
                    velocity_per_minute REAL,
                    acceleration REAL,
                    volume_ratio REAL,
                    atr_percent REAL,
                    stage TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    created_at INTEGER NOT NULL,
                    UNIQUE(instrument, session_date, created_at)
                );

                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS news_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_timestamp INTEGER NOT NULL,
                    collected_at INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    source_url TEXT,
                    event_hash TEXT NOT NULL UNIQUE,
                    event_type TEXT,
                    affected_assets TEXT NOT NULL,
                    sentiment TEXT,
                    impact_level TEXT,
                    summary TEXT,
                    confidence REAL,
                    raw_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_news_events_time
                ON news_events(event_timestamp, impact_level);

                CREATE TABLE IF NOT EXISTS technical_features (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    source_timestamp INTEGER NOT NULL,
                    detector_id TEXT NOT NULL,
                    detector_version TEXT NOT NULL,
                    category TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    strength REAL NOT NULL,
                    confidence REAL NOT NULL,
                    evidence_json TEXT NOT NULL,
                    UNIQUE(canonical_symbol, timeframe, source_timestamp, detector_id, detector_version)
                );
                CREATE INDEX IF NOT EXISTS idx_technical_features
                ON technical_features(canonical_symbol, timeframe, source_timestamp);

                CREATE TABLE IF NOT EXISTS market_signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    source_timestamp INTEGER NOT NULL,
                    captured_at INTEGER NOT NULL,
                    signal_type TEXT NOT NULL,
                    direction TEXT,
                    setup TEXT,
                    score REAL NOT NULL,
                    calibrated_probability REAL,
                    payload_json TEXT NOT NULL,
                    UNIQUE(canonical_symbol, timeframe, source_timestamp, setup)
                );

                CREATE TABLE IF NOT EXISTS paper_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    target_1 REAL NOT NULL,
                    target_2 REAL NOT NULL,
                    quantity INTEGER NOT NULL,
                    opened_at INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    signal_id INTEGER REFERENCES market_signals(id),
                    UNIQUE(canonical_symbol, opened_at)
                );

                CREATE TABLE IF NOT EXISTS option_chain_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_symbol TEXT NOT NULL,
                    expiry TEXT NOT NULL,
                    source_timestamp INTEGER NOT NULL,
                    collected_at INTEGER NOT NULL,
                    underlying_ltp REAL NOT NULL,
                    chain_json TEXT NOT NULL,
                    UNIQUE(canonical_symbol, expiry, source_timestamp)
                );

                CREATE TABLE IF NOT EXISTS trade_outcomes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id INTEGER REFERENCES market_signals(id),
                    paper_trade INTEGER NOT NULL DEFAULT 1,
                    entry_price REAL,
                    exit_price REAL,
                    stop_loss REAL,
                    target REAL,
                    opened_at INTEGER,
                    closed_at INTEGER,
                    pnl REAL,
                    r_multiple REAL,
                    outcome_status TEXT,
                    costs_json TEXT
                );

                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_key TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    sent_at INTEGER,
                    status TEXT NOT NULL,
                    payload_json TEXT,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS alert_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_key TEXT NOT NULL UNIQUE,
                    index_name TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    signal_generation_ms INTEGER,
                    last_error TEXT
                );
                CREATE TABLE IF NOT EXISTS alert_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_id INTEGER NOT NULL REFERENCES alert_outbox(id),
                    chat_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    UNIQUE(alert_id, chat_id)
                );
                CREATE TABLE IF NOT EXISTS telegram_users (
                    chat_id TEXT PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','REJECTED')),
                    registered_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                """
            )
            connection.execute(
                """INSERT INTO schema_meta(key, value, updated_at)
                   VALUES ('schema_version', '2', ?)
                   ON CONFLICT(key) DO UPDATE SET
                   value=excluded.value, updated_at=excluded.updated_at""",
                (int(time.time()),),
            )
            outbox_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(alert_outbox)")
            }
            if "signal_generation_ms" not in outbox_columns:
                connection.execute(
                    "ALTER TABLE alert_outbox ADD COLUMN signal_generation_ms INTEGER"
                )
            delivery_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(alert_deliveries)")
            }
            if "next_attempt_at" not in delivery_columns:
                connection.execute(
                    "ALTER TABLE alert_deliveries ADD COLUMN next_attempt_at INTEGER NOT NULL DEFAULT 0"
                )
            user_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(telegram_users)")
            }
            if "request_notified_at" not in user_columns:
                connection.execute(
                    "ALTER TABLE telegram_users ADD COLUMN request_notified_at INTEGER NOT NULL DEFAULT 0"
                )

    def save_news_event(self, event_hash: str, event: dict[str, Any]) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO news_events
                   (event_timestamp,collected_at,source,source_url,event_hash,event_type,
                    affected_assets,sentiment,impact_level,summary,confidence,raw_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    int(event["event_timestamp_ms"]),
                    int(event.get("collected_at_ms") or time.time() * 1000),
                    event["source"],
                    event.get("source_url"),
                    event_hash,
                    event.get("event_type"),
                    json.dumps(event.get("affected_assets", []), separators=(",", ":")),
                    event.get("sentiment"),
                    event.get("impact_level"),
                    event.get("summary"),
                    event.get("confidence"),
                    json.dumps(event.get("raw", {}), separators=(",", ":")),
                ),
            )
            return cursor.rowcount == 1

    def record_groq_usage(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        estimated_cost: float | None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO groq_usage
                   (captured_at,model,prompt_tokens,completion_tokens,total_tokens,estimated_cost)
                   VALUES (?,?,?,?,?,?)""",
                (
                    int(time.time()),
                    model,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    estimated_cost,
                ),
            )

    def groq_usage_summary(self) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS requests,
                          COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,
                          COALESCE(SUM(completion_tokens),0) AS completion_tokens,
                          COALESCE(SUM(total_tokens),0) AS total_tokens,
                          COALESCE(SUM(estimated_cost),0) AS estimated_cost
                   FROM groq_usage"""
            ).fetchone()
        return dict(row)

    def latest_news_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT event_timestamp,source,source_url,event_hash,event_type,
                          affected_assets,sentiment,impact_level,summary,confidence,raw_json
                   FROM news_events ORDER BY event_timestamp DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            try:
                event["affected_assets"] = json.loads(event["affected_assets"])
            except (json.JSONDecodeError, TypeError):
                event["affected_assets"] = []
            try:
                event["raw"] = json.loads(event["raw_json"])
            except (json.JSONDecodeError, TypeError):
                event["raw"] = {}
            events.append(event)
        return events

    def record_service_event(
        self,
        event_name: str,
        instrument: str | None,
        event_ms: int,
        detail: dict[str, Any] | None = None,
    ) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO service_events
                   (event_name,instrument,event_ms,detail_json)
                   VALUES (?,?,?,?)""",
                (
                    event_name,
                    instrument,
                    event_ms,
                    json.dumps(detail or {}, separators=(",", ":")),
                ),
            )
            return cursor.rowcount == 1

    def latest_service_events(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT event_name,instrument,event_ms,detail_json
                   FROM service_events ORDER BY event_ms DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            try:
                event["detail"] = json.loads(event["detail_json"])
            except (json.JSONDecodeError, TypeError):
                event["detail"] = {}
            events.append(event)
        return events

    def latest_latency_records(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT instrument,signal_key,exchange_event_ms,data_received_ms,
                          candle_completion_ms,analysis_start_ms,analysis_complete_ms,
                          signal_generation_ms,telegram_submission_ms,telegram_response_ms,
                          data_latency_ms,analysis_latency_ms,signal_latency_ms,
                          telegram_latency_ms,total_latency_ms
                   FROM latency_records ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_opening_records(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT instrument,session_date,current_price,opening_gap_percent,
                          opening_range_high,opening_range_low,intrabar_return_percent,
                          velocity_per_minute,acceleration,volume_ratio,atr_percent,
                          stage,direction,reason,confidence,created_at
                   FROM opening_session_records ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_latency(self, record: dict[str, Any]) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO latency_records
                   (instrument,signal_key,exchange_event_ms,data_received_ms,candle_completion_ms,
                    analysis_start_ms,analysis_complete_ms,signal_generation_ms,
                    telegram_submission_ms,telegram_response_ms,data_latency_ms,
                    analysis_latency_ms,signal_latency_ms,telegram_latency_ms,total_latency_ms,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record["instrument"], record["signal_key"],
                    record.get("exchange_event_ms"), record.get("data_received_ms"),
                    record.get("candle_completion_ms"), record.get("analysis_start_ms"),
                    record.get("analysis_complete_ms"), record.get("signal_generation_ms"),
                    record.get("telegram_submission_ms"), record.get("telegram_response_ms"),
                    record.get("data_latency_ms"), record.get("analysis_latency_ms"),
                    record.get("signal_latency_ms"), record.get("telegram_latency_ms"),
                    record.get("total_latency_ms"), int(time.time() * 1000),
                ),
            )
            return cursor.rowcount == 1

    def record_opening_session(self, record: dict[str, Any]) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO opening_session_records
                   (instrument,session_date,previous_close,opening_gap_percent,
                    opening_range_high,opening_range_low,current_price,
                    intrabar_return_percent,velocity_per_minute,acceleration,
                    volume_ratio,atr_percent,stage,direction,reason,confidence,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record["instrument"], record["session_date"], record.get("previous_close"),
                    record.get("opening_gap_percent"), record.get("opening_range_high"),
                    record.get("opening_range_low"), record["current_price"],
                    record["intrabar_return_percent"], record["velocity_per_minute"],
                    record["acceleration"], record["volume_ratio"], record.get("atr_percent"),
                    record["stage"], record["direction"], record["reason"],
                    record["confidence"], int(time.time() * 1000),
                ),
            )
            return cursor.rowcount == 1

    def save_report(self, report: dict[str, Any]) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO market_reports
                   (index_name, candle_timestamp, captured_at, report_json)
                   VALUES (?, ?, ?, ?)""",
                (
                    report["index_name"],
                    report["candle_timestamp"],
                    int(time.time()),
                    json.dumps(report, separators=(",", ":")),
                ),
            )
            return cursor.rowcount == 1

    def latest_report(self, index_name: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT report_json FROM market_reports WHERE index_name=? ORDER BY candle_timestamp DESC LIMIT 1",
                (index_name,),
            ).fetchone()
        return json.loads(row["report_json"]) if row else None

    def get_latest_reports(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT report_json FROM market_reports ORDER BY captured_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [json.loads(row["report_json"]) for row in rows]

    def create_alert(
        self,
        alert_key: str,
        index_name: str,
        message: str,
        signal_generation_ms: int | None = None,
    ) -> int | None:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO alert_outbox
                   (alert_key, index_name, created_at, message, signal_generation_ms)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    alert_key,
                    index_name,
                    int(time.time()),
                    message,
                    signal_generation_ms or int(time.time() * 1000),
                ),
            )
            if cursor.rowcount != 1:
                return None
            return int(cursor.lastrowid)

    def pending_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT id, alert_key, index_name, message, attempts
                   FROM alert_outbox WHERE status = 'pending'
                   ORDER BY id LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def prepare_alert_deliveries(self, alert_id: int, recipients: list[str]) -> None:
        with self._connect() as connection:
            connection.executemany(
                "INSERT OR IGNORE INTO alert_deliveries(alert_id,chat_id) VALUES (?,?)",
                [(alert_id, chat_id) for chat_id in recipients],
            )

    def pending_deliveries(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT d.id AS delivery_id,d.alert_id,d.chat_id,a.message,a.signal_generation_ms,
                          a.alert_key,a.index_name
                   FROM alert_deliveries d JOIN alert_outbox a ON a.id=d.alert_id
                         WHERE d.status='pending' AND d.next_attempt_at <= ?
                         ORDER BY d.id LIMIT ?""",
                     (int(time.time()), limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_delivery_sent(self, delivery_id: int) -> None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT alert_id FROM alert_deliveries WHERE id=?", (delivery_id,)
            ).fetchone()
            connection.execute(
                "UPDATE alert_deliveries SET status='sent',attempts=attempts+1,next_attempt_at=0,last_error=NULL WHERE id=?",
                (delivery_id,),
            )
            if row:
                pending = connection.execute(
                    "SELECT 1 FROM alert_deliveries WHERE alert_id=? AND status!='sent' LIMIT 1",
                    (row["alert_id"],),
                ).fetchone()
                if pending is None:
                    connection.execute(
                        "UPDATE alert_outbox SET status='sent' WHERE id=?",
                        (row["alert_id"],),
                    )

    def record_alert_history(
        self,
        alert_key: str,
        chat_id: str,
        status: str,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO alert_history
                   (alert_key,chat_id,sent_at,status,payload_json,error)
                   VALUES (?,?,?,?,?,?)""",
                (
                    alert_key,
                    chat_id,
                    int(time.time()) if status == "sent" else None,
                    status,
                    json.dumps(payload or {}, separators=(",", ":")),
                    error,
                ),
            )

    def mark_delivery_failed(self, delivery_id: int, error_type: str) -> None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT attempts FROM alert_deliveries WHERE id=?", (delivery_id,)
            ).fetchone()
            attempts = int(row["attempts"]) + 1 if row else 1
            retry_after = min(300, 5 * (2 ** min(attempts - 1, 6)))
            connection.execute(
                "UPDATE alert_deliveries SET attempts=?,next_attempt_at=?,last_error=? WHERE id=?",
                (attempts, int(time.time()) + retry_after, error_type[:120], delivery_id),
            )

    def mark_alert_sent(self, alert_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE alert_outbox SET status='sent', attempts=attempts+1, last_error=NULL WHERE id=?",
                (alert_id,),
            )

    def mark_alert_failed(self, alert_id: int, error_type: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE alert_outbox SET attempts=attempts+1, last_error=?
                   WHERE id=?""",
                (error_type[:120], alert_id),
            )

    def save_option_snapshot(
        self,
        index_name: str,
        expiry: str,
        underlying: float,
        strikes: list[dict[str, Any]],
        captured_at: int | None = None,
    ) -> dict[tuple[float, str], int]:
        """Persist a chain and return OI deltas against the most recent prior snapshot."""
        timestamp = captured_at or int(time.time())
        rows: list[tuple[Any, ...]] = []
        with self._connect() as connection:
            previous_time = connection.execute(
                """SELECT MAX(captured_at) FROM option_snapshots
                   WHERE index_name=? AND expiry=? AND captured_at < ?""",
                (index_name, expiry, timestamp),
            ).fetchone()[0]
            previous: dict[tuple[float, str], int] = {}
            if previous_time is not None:
                previous_rows = connection.execute(
                    """SELECT strike, option_type, oi FROM option_snapshots
                       WHERE index_name=? AND expiry=? AND captured_at=?""",
                    (index_name, expiry, previous_time),
                ).fetchall()
                previous = {
                    (float(row["strike"]), row["option_type"]): int(row["oi"] or 0)
                    for row in previous_rows
                }

            for strike_row in strikes:
                raw_strike = strike_row.get("strike")
                if raw_strike is None:
                    continue
                strike = float(raw_strike) / 100
                for option_type, key in (("CE", "ce"), ("PE", "pe")):
                    leg = strike_row.get(key)
                    if not leg:
                        continue
                    ltp_raw = leg.get("last_trade_price")
                    rows.append((
                        timestamp,
                        index_name,
                        expiry,
                        underlying,
                        strike,
                        option_type,
                        int(leg.get("open_interest") or 0),
                        int(leg.get("volume_today") or 0),
                        float(ltp_raw) / 100 if ltp_raw is not None else None,
                        leg.get("implied_volatility"),
                    ))

            if rows:
                connection.executemany(
                    """INSERT INTO option_snapshots
                       (captured_at,index_name,expiry,underlying,strike,option_type,oi,volume,ltp,iv)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    rows,
                )
        current = {
            (float(row[4]), row[5]): int(row[6] or 0)
            for row in rows
        }
        return {
            key: value - previous[key]
            for key, value in current.items()
            if key in previous
        }

    def register_user(
        self,
        chat_id: str,
        username: str | None,
        first_name: str | None,
        approved: bool = False,
    ) -> str:
        now = int(time.time())
        status = "APPROVED" if approved else "PENDING"
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO telegram_users
                   (chat_id,username,first_name,status,registered_at,updated_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(chat_id) DO UPDATE SET
                   username=excluded.username, first_name=excluded.first_name,
                   status=CASE WHEN telegram_users.status='APPROVED' THEN 'APPROVED'
                               ELSE excluded.status END,
                   updated_at=excluded.updated_at""",
                (chat_id, username, first_name, status, now, now),
            )
            row = connection.execute(
                "SELECT status FROM telegram_users WHERE chat_id=?", (chat_id,)
            ).fetchone()
        return str(row["status"])

    def get_user(self, chat_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT chat_id,username,first_name,status,registered_at,updated_at,
                          request_notified_at
                   FROM telegram_users WHERE chat_id=?""",
                (chat_id,),
            ).fetchone()
        return dict(row) if row else None

    def claim_access_request_notification(self, chat_id: str, cooldown_seconds: int = 3600) -> bool:
        """Return True when the administrator should be told about this request.

        A pending user who makes contact again should be re-announced, otherwise
        a notification the administrator missed or deleted leaves the request
        reachable only by typing the user id by hand. The cooldown stops a user
        who repeatedly messages the bot from flooding the administrator.
        """
        now = int(time.time())
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE telegram_users SET request_notified_at=?
                   WHERE chat_id=? AND status='PENDING'
                     AND request_notified_at <= ?""",
                (now, chat_id, now - max(0, cooldown_seconds)),
            )
            return cursor.rowcount == 1

    def user_status(self, chat_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM telegram_users WHERE chat_id=?", (chat_id,)
            ).fetchone()
        return str(row["status"]) if row else None

    def list_users(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if status:
                rows = connection.execute(
                    "SELECT chat_id,username,first_name,status,registered_at FROM telegram_users WHERE status=? ORDER BY registered_at",
                    (status,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT chat_id,username,first_name,status,registered_at FROM telegram_users ORDER BY registered_at"
                ).fetchall()
        return [dict(row) for row in rows]

    def resolve_pending_access(self, chat_id: str, status: str) -> bool:
        if status not in {"APPROVED", "REJECTED"}:
            raise ValueError("Resolution status must be APPROVED or REJECTED")
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE telegram_users SET status=?, updated_at=?
                   WHERE chat_id=? AND status='PENDING'""",
                (status, int(time.time()), chat_id),
            )
            return cursor.rowcount == 1

    def set_user_status(self, chat_id: str, status: str) -> bool:
        if status not in {"APPROVED", "REJECTED", "PENDING"}:
            raise ValueError("Unsupported user status")
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE telegram_users SET status=?, updated_at=? WHERE chat_id=?",
                (status, int(time.time()), chat_id),
            )
            return cursor.rowcount > 0

    def save_candle(self, candle: Candle) -> bool:
        instrument = candle.instrument
        source_timestamp = int(candle.source_timestamp.timestamp() * 1000)
        collected_at = int(candle.collected_at.timestamp() * 1000)
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO market_candles
                   (canonical_symbol,provider_symbol,provider_instrument_id,exchange,timeframe,
                    source_timestamp,collected_at,open,high,low,close,volume,open_interest,
                    is_complete,source)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    instrument.canonical_symbol,
                    instrument.provider_symbol,
                    instrument.provider_instrument_id,
                    instrument.exchange,
                    candle.timeframe,
                    source_timestamp,
                    collected_at,
                    candle.open,
                    candle.high,
                    candle.low,
                    candle.close,
                    candle.volume,
                    candle.open_interest,
                    1 if candle.is_complete else 0,
                    candle.source,
                ),
            )
            return cursor.rowcount == 1

    def save_candles(self, candles: Iterable[Candle]) -> int:
        """Persist many candles in one transaction.

        Saving candles one at a time opened, committed and closed a connection
        per candle, which cost about 230 ms each and dominated a scan. The
        insert semantics are unchanged: duplicates are still ignored, and the
        return value is the number of rows actually written.
        """
        rows = []
        for candle in candles:
            instrument = candle.instrument
            rows.append((
                instrument.canonical_symbol,
                instrument.provider_symbol,
                instrument.provider_instrument_id,
                instrument.exchange,
                candle.timeframe,
                int(candle.source_timestamp.timestamp() * 1000),
                int(candle.collected_at.timestamp() * 1000),
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
                candle.open_interest,
                1 if candle.is_complete else 0,
                candle.source,
            ))
        if not rows:
            return 0
        with self._connect() as connection:
            cursor = connection.executemany(
                """INSERT OR IGNORE INTO market_candles
                   (canonical_symbol,provider_symbol,provider_instrument_id,exchange,timeframe,
                    source_timestamp,collected_at,open,high,low,close,volume,open_interest,
                    is_complete,source)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
            return cursor.rowcount

    def save_detections(
        self,
        canonical_symbol: str,
        timeframe: str,
        source_timestamp_ms: int,
        detections: Iterable[Any],
    ) -> int:
        rows = []
        for detection in detections:
            evidence = getattr(detection, "evidence", {})
            rows.append((
                canonical_symbol,
                timeframe,
                source_timestamp_ms,
                detection.detector_id,
                detection.detector_version,
                detection.category,
                detection.direction,
                float(detection.strength),
                float(detection.confidence),
                json.dumps(evidence, separators=(",", ":")),
            ))
        if not rows:
            return 0
        with self._connect() as connection:
            cursor = connection.executemany(
                """INSERT OR IGNORE INTO technical_features
                   (canonical_symbol,timeframe,source_timestamp,detector_id,detector_version,
                    category,direction,strength,confidence,evidence_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                rows,
            )
            return cursor.rowcount

    def save_signal(self, signal: dict[str, Any]) -> int | None:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO market_signals
                   (canonical_symbol,timeframe,source_timestamp,captured_at,signal_type,direction,
                    setup,score,calibrated_probability,payload_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    signal["canonical_symbol"],
                    signal["timeframe"],
                    int(signal["source_timestamp_ms"]),
                    int(signal.get("captured_at_ms") or time.time() * 1000),
                    signal["signal_type"],
                    signal.get("direction"),
                    signal["setup"],
                    float(signal["score"]),
                    signal.get("calibrated_probability"),
                    json.dumps(signal.get("payload", {}), separators=(",", ":")),
                ),
            )
            if cursor.rowcount != 1:
                return None
            return int(cursor.lastrowid)

    def save_option_chain(self, chain: Any) -> bool:
        with self._connect() as connection:
            rows = []
            for row in chain.rows:
                legs = {}
                if row.call:
                    legs["CE"] = row.call.__dict__
                if row.put:
                    legs["PE"] = row.put.__dict__
                rows.append({"strike": row.strike, "legs": legs})
            cursor = connection.execute(
                """INSERT OR IGNORE INTO option_chain_snapshots
                   (canonical_symbol,expiry,source_timestamp,collected_at,underlying_ltp,chain_json)
                   VALUES (?,?,?,?,?,?)""",
                (
                    chain.underlying.canonical_symbol,
                    chain.expiry,
                    int(chain.source_timestamp.timestamp() * 1000),
                    int(chain.collected_at.timestamp() * 1000),
                    chain.underlying_ltp,
                    json.dumps({"rows": rows}, separators=(",", ":")),
                ),
            )
            return cursor.rowcount == 1

    def open_paper_position(self, position: dict[str, Any]) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO paper_positions
                   (canonical_symbol,direction,entry_price,stop_loss,target_1,target_2,
                    quantity,opened_at,status,signal_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    position["canonical_symbol"],
                    position["direction"],
                    float(position["entry_price"]),
                    float(position["stop_loss"]),
                    float(position["target_1"]),
                    float(position["target_2"]),
                    int(position["quantity"]),
                    int(position["opened_at"]),
                    "OPEN",
                    position.get("signal_id"),
                ),
            )
            return int(cursor.lastrowid) if cursor.rowcount == 1 else 0

    def open_paper_positions(self, canonical_symbol: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if canonical_symbol:
                rows = connection.execute(
                    "SELECT * FROM paper_positions WHERE status='OPEN' AND canonical_symbol=?",
                    (canonical_symbol,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM paper_positions WHERE status='OPEN'"
                ).fetchall()
        return [dict(row) for row in rows]

    def close_paper_position(self, position_id: int, status: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE paper_positions SET status=? WHERE id=? AND status='OPEN'",
                (status, position_id),
            )
            return cursor.rowcount == 1

    def save_trade_outcome(self, outcome: dict[str, Any]) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT INTO trade_outcomes
                   (signal_id,paper_trade,entry_price,exit_price,stop_loss,target,opened_at,
                    closed_at,pnl,r_multiple,outcome_status,costs_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    outcome.get("signal_id"),
                    1 if outcome.get("paper_trade", True) else 0,
                    outcome.get("entry_price"),
                    outcome.get("exit_price"),
                    outcome.get("stop_loss"),
                    outcome.get("target"),
                    outcome.get("opened_at"),
                    outcome.get("closed_at"),
                    outcome.get("pnl"),
                    outcome.get("r_multiple"),
                    outcome.get("outcome_status"),
                    json.dumps(outcome.get("costs", {}), separators=(",", ":")),
                ),
            )
            return int(cursor.lastrowid)

    def save_quote_tick(self, tick: QuoteTick) -> bool:
        instrument = tick.instrument
        source_timestamp = int(tick.source_timestamp.timestamp() * 1000)
        collected_at = int(tick.collected_at.timestamp() * 1000)
        with self._connect() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO market_ticks
                   (canonical_symbol,provider_symbol,provider_instrument_id,exchange,
                    source_timestamp,collected_at,ltp,bid,ask,volume,open_interest,source)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    instrument.canonical_symbol,
                    instrument.provider_symbol,
                    instrument.provider_instrument_id,
                    instrument.exchange,
                    source_timestamp,
                    collected_at,
                    tick.ltp,
                    tick.bid,
                    tick.ask,
                    tick.volume,
                    tick.open_interest,
                    tick.source,
                ),
            )
            return cursor.rowcount == 1
