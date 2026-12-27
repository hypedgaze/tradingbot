"""Provider-neutral market-data interface."""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Protocol

from market.contracts import Candle, Instrument, OptionChain, QuoteTick


class MarketDataProvider(Protocol):
    provider_name: str

    def get_instruments(self) -> tuple[Instrument, ...]: ...

    def get_quote(self, instrument: Instrument) -> QuoteTick | None: ...

    def get_candles(
        self,
        instrument: Instrument,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        include_partial: bool = False,
        include_oi: bool = False,
    ) -> tuple[Candle, ...]: ...

    def get_option_expiries(self, instrument: Instrument) -> tuple[str, ...]: ...

    def get_option_chain(self, instrument: Instrument, expiry: str) -> OptionChain | None: ...

    def subscribe_quotes(
        self,
        instruments: tuple[Instrument, ...],
        on_quote: Callable[[QuoteTick], None],
    ) -> object: ...
