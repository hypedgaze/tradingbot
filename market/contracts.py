"""Provider-neutral market-data contracts.

All monetary prices are rupees. All timestamps are timezone-aware UTC datetimes.
Source timestamps come from the broker/feed; collected_at is local ingestion time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Mapping


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Instrument:
    canonical_symbol: str
    provider_symbol: str
    provider_instrument_id: str
    exchange: str
    instrument_type: Literal["INDEX", "EQUITY", "FUTURE", "OPTION"]
    expiry: str | None = None
    strike: float | None = None
    option_type: Literal["CE", "PE"] | None = None


@dataclass(frozen=True)
class Candle:
    instrument: Instrument
    source_timestamp: datetime
    collected_at: datetime
    timeframe: str
    open: float
    high: float
    low: float
    close: float
    volume: int
    open_interest: int | None = None
    is_complete: bool = True
    source: str = "unknown"


@dataclass(frozen=True)
class QuoteTick:
    instrument: Instrument
    source_timestamp: datetime
    collected_at: datetime
    ltp: float | None = None
    bid: float | None = None
    ask: float | None = None
    volume: int | None = None
    open_interest: int | None = None
    source: str = "unknown"


@dataclass(frozen=True)
class OptionLeg:
    option_type: Literal["CE", "PE"]
    ltp: float | None = None
    open_interest: int | None = None
    volume: int | None = None
    implied_volatility: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None


@dataclass(frozen=True)
class OptionChainRow:
    strike: float
    call: OptionLeg | None = None
    put: OptionLeg | None = None


@dataclass(frozen=True)
class OptionChain:
    underlying: Instrument
    expiry: str
    source_timestamp: datetime
    collected_at: datetime
    underlying_ltp: float
    rows: tuple[OptionChainRow, ...]
    source: str = "unknown"


@dataclass(frozen=True)
class MarketSnapshot:
    instrument: Instrument
    source_timestamp: datetime
    collected_at: datetime
    quote: QuoteTick | None = None
    candle: Candle | None = None
    option_chain: OptionChain | None = None
    data_quality: Mapping[str, object] = field(default_factory=dict)
