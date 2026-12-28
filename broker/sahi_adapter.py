"""Maps the Sahi SDK to provider-neutral market-data contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from threading import Lock
from typing import Callable

from market.contracts import (
    Candle,
    Instrument,
    OptionChain,
    OptionChainRow,
    OptionLeg,
    QuoteTick,
    utcnow,
)


def _epoch_ms_to_utc(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1000, timezone.utc)


def _provider_timestamp(raw: dict) -> datetime:
    value = raw.get("last_trade_time") or raw.get("timestamp")
    if isinstance(value, (int, float)):
        numeric = float(value)
        if numeric > 10_000_000_000:
            numeric /= 1000
        return datetime.fromtimestamp(numeric, timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.astimezone(timezone.utc)
        except ValueError:
            pass
    return utcnow()


def _canonical_symbol(company_name: str) -> str:
    name = " ".join((company_name or "").strip().upper().split())
    if name in {"NIFTY BANK", "NIFTY BANK INDEX", "BANK NIFTY"}:
        return "BANKNIFTY"
    if name in {"NIFTY 50", "NIFTY50", "NIFTY"}:
        return "NIFTY"
    return name.replace(" ", "_")


class SahiProvider:
    provider_name = "sahi"

    def __init__(self, api):
        self.api = api
        # The instrument master holds >115,000 rows. Rebuilding the normalized
        # tuple on every call cost ~0.3 s and was previously repeated once per
        # live tick, which starved the tick loop. Normalize once and reuse.
        self._instruments: tuple[Instrument, ...] | None = None
        self._by_symbol: dict[str, Instrument] = {}
        self._by_provider_id: dict[str, Instrument] = {}
        self._instrument_lock = Lock()
        self._expiries: dict[str, tuple[object, tuple[str, ...]]] = {}
        self._expiry_lock = Lock()

    def _normalize_instruments(self) -> tuple[Instrument, ...]:
        instruments = []
        for row in self.api.get_instruments():
            company_name = row.get("company_name") or row.get("name") or ""
            provider_id = str(row.get("id") or "")
            if not provider_id:
                continue
            instruments.append(Instrument(
                canonical_symbol=_canonical_symbol(company_name),
                provider_symbol=str(row.get("symbol") or company_name),
                provider_instrument_id=provider_id,
                exchange=str(row.get("exchange") or "NSE"),
                instrument_type="INDEX" if "NIFTY" in company_name.upper() else "EQUITY",
            ))
        return tuple(instruments)

    def get_instruments(self, *, refresh: bool = False) -> tuple[Instrument, ...]:
        with self._instrument_lock:
            if refresh or self._instruments is None:
                instruments = self._normalize_instruments()
                by_symbol: dict[str, Instrument] = {}
                by_provider_id: dict[str, Instrument] = {}
                for instrument in instruments:
                    by_symbol.setdefault(instrument.canonical_symbol, instrument)
                    by_provider_id.setdefault(instrument.provider_instrument_id, instrument)
                self._instruments = instruments
                self._by_symbol = by_symbol
                self._by_provider_id = by_provider_id
            return self._instruments

    def find_instrument(self, canonical_symbol: str) -> Instrument | None:
        self.get_instruments()
        return self._by_symbol.get(canonical_symbol)

    def find_by_provider_id(self, provider_instrument_id) -> Instrument | None:
        self.get_instruments()
        return self._by_provider_id.get(str(provider_instrument_id))

    def get_quote(self, instrument: Instrument) -> QuoteTick | None:
        response = self.api.get_quotes(int(instrument.provider_instrument_id))
        raw = (response.get("data") or {}).get(instrument.provider_instrument_id)
        if not raw:
            return None
        source_timestamp = _provider_timestamp(raw)
        ltp = raw.get("last_trade_price")
        bid = raw.get("bid_price") or raw.get("best_bid_price")
        ask = raw.get("ask_price") or raw.get("best_ask_price")
        return QuoteTick(
            instrument=instrument,
            source_timestamp=source_timestamp,
            collected_at=utcnow(),
            ltp=ltp / 100 if ltp is not None else None,
            bid=bid / 100 if bid is not None else None,
            ask=ask / 100 if ask is not None else None,
            volume=int(raw.get("volume") or raw.get("volume_today") or 0),
            open_interest=int(raw["open_interest"]) if raw.get("open_interest") is not None else None,
            source="sahi",
        )

    def get_candles(
        self,
        instrument: Instrument,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        include_partial: bool = False,
        include_oi: bool = False,
    ) -> tuple[Candle, ...]:
        if hasattr(self.api, "get_candles"):
            response = self.api.get_candles(
                int(instrument.provider_instrument_id),
                timeframe,
                int(start.timestamp() * 1000),
                int(end.timestamp() * 1000),
                include_partial=include_partial,
                oi=include_oi,
            )
            rows = response.get("candles") or []
        else:
            rows = self.api.get_candle_history(
                int(instrument.provider_instrument_id),
                timeframe,
                int(start.timestamp() * 1000),
                int(end.timestamp() * 1000),
            )

        candles = []
        usable_rows = [row for row in rows if len(row) >= 6]
        # Sahi appends the still-forming candle last when include_partial is set.
        # Only that row is incomplete; the earlier rows are closed candles.
        last_index = len(usable_rows) - 1
        for index, row in enumerate(usable_rows):
            timestamp_ms, open_raw, high_raw, low_raw, close_raw, volume = row[:6]
            collected_at = utcnow()
            candles.append(Candle(
                instrument=instrument,
                source_timestamp=_epoch_ms_to_utc(int(timestamp_ms)),
                collected_at=collected_at,
                timeframe=timeframe,
                open=float(open_raw) / 100,
                high=float(high_raw) / 100,
                low=float(low_raw) / 100,
                close=float(close_raw) / 100,
                volume=int(volume),
                open_interest=int(row[6]) if include_oi and len(row) > 6 else None,
                is_complete=not (include_partial and index == last_index),
                source="sahi",
            ))
        return tuple(candles)

    def get_option_expiries(
        self, instrument: Instrument, *, refresh: bool = False
    ) -> tuple[str, ...]:
        """Expiry dates for an instrument, cached for the trading day.

        The expiry list changes at most once a day, but it was fetched on
        every poll. Against the broker's rate limit that is a quarter of each
        scan's requests spent re-reading a constant, and a 429 costs a full
        second of retry backoff.
        """
        key = str(instrument.provider_instrument_id)
        today = datetime.now(timezone.utc).date()
        if not refresh:
            with self._expiry_lock:
                cached = self._expiries.get(key)
            if cached and cached[0] == today:
                return cached[1]
        response = self.api.get_option_expiries(int(instrument.provider_instrument_id))
        expiries = tuple(str(expiry) for expiry in (response.get("expiries") or []))
        if expiries:
            with self._expiry_lock:
                self._expiries[key] = (today, expiries)
        return expiries

    def get_option_chain(self, instrument: Instrument, expiry: str) -> OptionChain | None:
        chain = self.api.get_option_chain(int(instrument.provider_instrument_id), expiry)
        underlying_raw = chain.get("last_price")
        if underlying_raw is None:
            return None

        rows = []
        for strike_row in chain.get("strikes") or []:
            strike_raw = strike_row.get("strike")
            if strike_raw is None:
                continue

            def leg(raw, option_type: str) -> OptionLeg | None:
                if not raw:
                    return None
                greeks = raw.get("greeks") or {}
                ltp = raw.get("last_trade_price")
                return OptionLeg(
                    option_type=option_type,
                    ltp=float(ltp) / 100 if ltp is not None else None,
                    open_interest=int(raw.get("open_interest") or 0),
                    volume=int(raw.get("volume_today") or 0),
                    implied_volatility=raw.get("implied_volatility"),
                    delta=greeks.get("delta"),
                    gamma=greeks.get("gamma"),
                    theta=greeks.get("theta"),
                    vega=greeks.get("vega"),
                )

            rows.append(OptionChainRow(
                strike=float(strike_raw) / 100,
                call=leg(strike_row.get("ce"), "CE"),
                put=leg(strike_row.get("pe"), "PE"),
            ))

        now = utcnow()
        return OptionChain(
            underlying=instrument,
            expiry=str(chain.get("expiry") or expiry),
            source_timestamp=now,
            collected_at=now,
            underlying_ltp=float(underlying_raw) / 100,
            rows=tuple(rows),
            source="sahi",
        )

    def subscribe_quotes(
        self,
        instruments: tuple[Instrument, ...],
        on_quote: Callable[[QuoteTick], None],
    ) -> object:
        from sahiapi import SahiFeed

        feed = SahiFeed(self.api)

        def receive(data: dict, meta: dict) -> None:
            instrument_id = meta.get("instrument_id")
            instrument = next(
                (
                    item for item in instruments
                    if item.provider_instrument_id == str(instrument_id)
                ),
                None,
            )
            if instrument is None:
                return
            if meta.get("type") != "quote_tick":
                return
            ltp = data.get("last_trade_price")
            if ltp is None:
                return
            on_quote(QuoteTick(
                instrument=instrument,
                source_timestamp=utcnow(),
                collected_at=utcnow(),
                ltp=float(ltp) / 100,
                volume=int(data["volume"] or 0) if data.get("volume") is not None else None,
                open_interest=int(data["open_interest"]) if data.get("open_interest") is not None else None,
                source="sahi_websocket",
            ))

        feed.subscribe_quote([int(item.provider_instrument_id) for item in instruments], receive)
        return feed
