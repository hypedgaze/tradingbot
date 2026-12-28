"""Opening-session and intrabar early-warning calculations.

The opening is measured in seconds, not in completed candles. Waiting for a
completed one-minute candle costs the whole first minute of the session, and
waiting for three of them — which is what acceleration needed — costs until
09:18. Everything here therefore works from the candle that is still forming,
using the elapsed time inside it, and falls back to settled candles only when a
forming one is not available.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# NSE continuous trading session.
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)

# Below this many same-session candles there is no trustworthy candle-count
# volume baseline; a rate-based baseline is used instead when one is supplied.
MIN_VOLUME_BASELINE_CANDLES = 5

# A stage is not issued on a sliver of data: a few seconds of prints is noise.
MIN_SESSION_SECONDS_FOR_STAGE = 20.0

# A volume rate taken over the first seconds of a candle is dominated by the
# opening print and swings wildly; below this the settled rate is used instead.
MIN_FORMING_SECONDS_FOR_VOLUME_RATE = 15.0

# A stage must reflect an actual price move. Relative volume on its own, with
# the price unchanged, is activity without direction.
MIN_DIRECTIONAL_MOVE_PERCENT = 0.03


@dataclass(frozen=True)
class OpeningSessionState:
    previous_close: float | None
    opening_gap_percent: float | None
    opening_range_high: float | None
    opening_range_low: float | None
    current_price: float
    intrabar_return_percent: float
    velocity_per_minute: float
    acceleration: float
    volume_ratio: float
    candle_direction: str
    atr_percent: float | None
    session_candles: int = 0
    cross_session_fallback: bool = False
    seconds_into_session: float = 0.0
    using_forming_candle: bool = False
    has_data: bool = True
    volume_basis: str = "none"


def _timestamp_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def session_open_utc(now: datetime) -> datetime:
    """The 09:15 IST open of the session that `now` belongs to, in UTC."""
    ist_now = now.astimezone(IST)
    return ist_now.replace(
        hour=SESSION_OPEN.hour, minute=SESSION_OPEN.minute, second=0, microsecond=0
    ).astimezone(timezone.utc)


def seconds_into_session(now: datetime) -> float:
    """Seconds elapsed since the open; negative before it."""
    return (now - session_open_utc(now)).total_seconds()


def _empty_state(previous_close: float | None, now: datetime) -> OpeningSessionState:
    return OpeningSessionState(
        previous_close=previous_close,
        opening_gap_percent=None,
        opening_range_high=None,
        opening_range_low=None,
        current_price=float(previous_close or 0.0),
        intrabar_return_percent=0.0,
        velocity_per_minute=0.0,
        acceleration=0.0,
        volume_ratio=1.0,
        candle_direction="NEUTRAL",
        atr_percent=None,
        session_candles=0,
        cross_session_fallback=True,
        seconds_into_session=max(0.0, seconds_into_session(now)),
        using_forming_candle=False,
        has_data=False,
        volume_basis="none",
    )


def _elapsed_minutes(candle, now: datetime, timeframe_minutes: float) -> float:
    """Minutes of trading already inside a candle, clamped to its length."""
    elapsed = (now - candle.source_timestamp).total_seconds() / 60.0
    return max(1e-6, min(elapsed, timeframe_minutes))


def calculate_opening_state(
    candles: list,
    live_ticks: list,
    previous_close: float | None,
    now: datetime | None = None,
    *,
    baseline_volume_per_minute: float | None = None,
    timeframe_minutes: float = 1.0,
    momentum_window_minutes: float = 2.0,
) -> OpeningSessionState:
    """Measure the opening impulse, usable from the first seconds of the session.

    `baseline_volume_per_minute` lets the caller supply a same-time-of-day volume
    rate from prior sessions, so relative volume is meaningful before enough of
    today has traded to form its own baseline.
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not candles:
        return _empty_state(previous_close, now)

    today = now.astimezone(IST).date()
    ordered = sorted(candles, key=lambda candle: candle.source_timestamp)
    todays = [
        candle for candle in ordered
        if candle.source_timestamp.astimezone(IST).date() == today
    ]
    session = todays or ordered
    cross_session = not todays

    settled = [candle for candle in session if candle.is_complete]
    forming = session[-1] if not session[-1].is_complete else None
    if forming is None and not settled:
        return _empty_state(previous_close, now)

    # The live edge: the forming candle when there is one, else the last close.
    edge = forming or settled[-1]
    current_price = float(edge.close)
    if live_ticks:
        latest_tick = live_ticks[-1]
        if getattr(latest_tick, "ltp", None) is not None:
            current_price = float(latest_tick.ltp)

    recent = session[-15:] if len(session) >= 15 else session
    opening_range_high = max((float(candle.high) for candle in recent), default=None)
    opening_range_low = min((float(candle.low) for candle in recent), default=None)

    gap_percent = None
    if previous_close:
        gap_percent = ((current_price - previous_close) / previous_close) * 100

    elapsed_session_minutes = max(0.0, seconds_into_session(now)) / 60.0

    # --- velocity, in percent per minute -------------------------------
    # Measured over a rolling window of fixed duration rather than from the
    # current candle's open. Measuring from the open resets the reading every
    # minute, so a steady trend flickers in and out of every threshold.
    series = [
        (candle.source_timestamp, float(candle.open)) for candle in session
    ] + [(now, current_price)]
    series.sort(key=lambda item: item[0])

    def price_at(target: datetime) -> tuple[float, datetime]:
        chosen_time, chosen_price = series[0][0], series[0][1]
        for timestamp, price in series:
            if timestamp <= target:
                chosen_time, chosen_price = timestamp, price
            else:
                break
        return chosen_price, chosen_time

    def velocity_over(window_minutes: float, end_time: datetime, end_price: float) -> float:
        start_price, start_time = price_at(end_time - timedelta(minutes=window_minutes))
        span = (end_time - start_time).total_seconds() / 60.0
        if span <= 0 or not start_price:
            return 0.0
        return (((end_price - start_price) / start_price) * 100) / span

    window = max(0.25, min(momentum_window_minutes, max(0.25, elapsed_session_minutes)))
    reference_price, reference_time = price_at(now - timedelta(minutes=window))
    measured_minutes = max(1e-6, (now - reference_time).total_seconds() / 60.0)
    intrabar_return = (
        ((current_price - reference_price) / reference_price) * 100
        if reference_price else 0.0
    )
    velocity = intrabar_return / measured_minutes
    using_forming = forming is not None

    # Acceleration: the recent half of the window against the earlier half.
    half = window / 2.0
    recent_velocity = velocity_over(half, now, current_price)
    earlier_end = now - timedelta(minutes=half)
    earlier_price, _ = price_at(earlier_end)
    earlier_velocity = velocity_over(half, earlier_end, earlier_price)
    acceleration = recent_velocity - earlier_velocity

    # --- relative volume, by rate so a part-formed candle is comparable --
    volume_basis = "none"
    volume_ratio = 1.0
    current_rate = None
    if forming is not None:
        elapsed = _elapsed_minutes(forming, now, timeframe_minutes)
        if elapsed * 60.0 >= MIN_FORMING_SECONDS_FOR_VOLUME_RATE:
            current_rate = float(forming.volume) / elapsed
        elif settled:
            current_rate = float(settled[-1].volume) / timeframe_minutes
    else:
        current_rate = float(edge.volume) / timeframe_minutes if timeframe_minutes else 0.0

    settled_baseline = [float(candle.volume) / timeframe_minutes for candle in settled[-30:]]
    if current_rate is not None:
        if len(settled_baseline) >= MIN_VOLUME_BASELINE_CANDLES:
            average_rate = sum(settled_baseline) / len(settled_baseline)
            if average_rate > 0:
                volume_ratio = current_rate / average_rate
                volume_basis = "session"
        elif baseline_volume_per_minute and baseline_volume_per_minute > 0:
            volume_ratio = current_rate / baseline_volume_per_minute
            volume_basis = "prior_sessions"

    candle_direction = "BULLISH" if current_price >= float(edge.open) else "BEARISH"

    # --- ATR over settled candles only; a part-formed range understates --
    atr_source = settled if len(settled) >= 2 else session
    atr_values = []
    for i in range(max(1, len(atr_source) - 14), len(atr_source)):
        current = atr_source[i]
        previous = atr_source[i - 1]
        atr_values.append(max(
            float(current.high) - float(current.low),
            abs(float(current.high) - float(previous.close)),
            abs(float(current.low) - float(previous.close)),
        ))
    atr = sum(atr_values) / len(atr_values) if atr_values else None
    atr_percent = (atr / current_price * 100) if atr and current_price else None

    return OpeningSessionState(
        previous_close=previous_close,
        opening_gap_percent=gap_percent,
        opening_range_high=opening_range_high,
        opening_range_low=opening_range_low,
        current_price=current_price,
        intrabar_return_percent=intrabar_return,
        velocity_per_minute=velocity,
        acceleration=acceleration,
        volume_ratio=volume_ratio,
        candle_direction=candle_direction,
        atr_percent=atr_percent,
        session_candles=len(session),
        cross_session_fallback=cross_session,
        seconds_into_session=max(0.0, seconds_into_session(now)),
        using_forming_candle=using_forming,
        has_data=True,
        volume_basis=volume_basis,
    )


def classify_opening_stage(state: OpeningSessionState) -> tuple[str, str, str, float]:
    """Return stage, direction, event reason and bounded confidence.

    Acceleration is signed. Thresholds are applied to its magnitude and the sign
    is used only to label the direction, so a downside expansion reaches the same
    stage as the mirror-image upside expansion.
    """
    if not getattr(state, "has_data", True):
        return "NO_TRADE", "NEUTRAL", "No market data for this session yet", 0.0

    elapsed = getattr(state, "seconds_into_session", MIN_SESSION_SECONDS_FOR_STAGE)
    if elapsed < MIN_SESSION_SECONDS_FOR_STAGE:
        return (
            "NO_TRADE", "NEUTRAL",
            f"Only {elapsed:.0f}s into the session: too little traded data",
            0.0,
        )

    direction = "BULLISH" if state.intrabar_return_percent >= 0 else "BEARISH"
    acceleration = abs(state.acceleration)
    aligned = (
        state.acceleration >= 0 and state.intrabar_return_percent >= 0
    ) or (
        state.acceleration <= 0 and state.intrabar_return_percent <= 0
    )

    # Every stage below requires the price to have actually moved. Relative
    # volume alone once produced a directional CONFIRMATION on a flat tape.
    moved = abs(state.intrabar_return_percent) >= MIN_DIRECTIONAL_MOVE_PERCENT

    if moved and state.volume_ratio >= 1.8 and acceleration >= 0.08 and aligned:
        return "ENTRY_TRIGGER", direction, "Rapid acceleration with relative-volume expansion", 0.75

    if moved and (state.volume_ratio >= 1.5 or acceleration >= 0.05):
        return "CONFIRMATION", direction, "Momentum or volume confirms directional movement", 0.62

    if abs(state.intrabar_return_percent) >= 0.05 or acceleration >= 0.025:
        return "EARLY_WARNING", direction, "Emerging intrabar momentum", 0.45

    return "NO_TRADE", "NEUTRAL", "Opening movement lacks confirmed momentum or volume", 0.20
