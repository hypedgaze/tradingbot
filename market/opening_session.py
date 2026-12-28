"""Opening-session and intrabar early-warning calculations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Below this many same-session candles there is no trustworthy volume baseline.
MIN_VOLUME_BASELINE_CANDLES = 5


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


def _timestamp_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def calculate_opening_state(
    candles: list,
    live_ticks: list,
    previous_close: float | None,
    now: datetime | None = None,
) -> OpeningSessionState:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    completed = [candle for candle in candles if candle.is_complete]
    if not completed:
        raise ValueError("No completed candles available")

    today = now.astimezone(IST).date()
    opening_candles = []
    for candle in completed:
        ist_time = candle.source_timestamp.astimezone(IST)
        if ist_time.date() == today:
            opening_candles.append(candle)

    # Momentum, acceleration, volume and ATR must be measured inside the current
    # session. Reading across the previous close turns the overnight gap into a
    # fake intrabar move and makes the first minutes of every session look
    # explosive. Fall back to the supplied candles only when today has none.
    session = opening_candles or completed
    cross_session = not opening_candles

    recent = session[-15:] if len(session) >= 15 else session
    current_price = float(session[-1].close)
    if live_ticks:
        latest_tick = live_ticks[-1]
        if getattr(latest_tick, "ltp", None) is not None:
            current_price = float(latest_tick.ltp)

    opening_range_high = max((float(candle.high) for candle in recent), default=None)
    opening_range_low = min((float(candle.low) for candle in recent), default=None)

    gap_percent = None
    if previous_close:
        gap_percent = ((current_price - previous_close) / previous_close) * 100

    intrabar_return = 0.0
    velocity = 0.0
    acceleration = 0.0
    if len(session) >= 2:
        prior = float(session[-2].close)
        if prior:
            intrabar_return = ((current_price - prior) / prior) * 100
        if len(session) >= 3:
            first_price = float(session[-3].close)
            previous_velocity = ((prior - first_price) / first_price) * 100
            velocity = intrabar_return
            acceleration = velocity - previous_velocity

    # Compare this candle's volume against earlier candles of the same session.
    # Until enough of the session has traded there is no honest baseline, so the
    # ratio stays neutral instead of reporting a spurious expansion.
    baseline_volumes = [int(candle.volume) for candle in session[-31:-1]]
    latest_volume = int(session[-1].volume)
    if len(baseline_volumes) >= MIN_VOLUME_BASELINE_CANDLES:
        average_volume = sum(baseline_volumes) / len(baseline_volumes)
        volume_ratio = latest_volume / average_volume if average_volume else 0.0
    else:
        volume_ratio = 1.0

    candle_direction = "BULLISH" if current_price >= float(session[-1].open) else "BEARISH"

    atr_values = []
    for i in range(max(1, len(session) - 14), len(session)):
        current = session[i]
        previous = session[i - 1]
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
    )


def classify_opening_stage(state: OpeningSessionState) -> tuple[str, str, str, float]:
    """Return stage, direction, event reason and bounded confidence.

    Acceleration is signed. Thresholds are applied to its magnitude and the sign
    is used only to label the direction, so a downside expansion reaches the same
    stage as the mirror-image upside expansion.
    """
    direction = "BULLISH" if state.intrabar_return_percent >= 0 else "BEARISH"
    acceleration = abs(state.acceleration)
    aligned = (
        state.acceleration >= 0 and state.intrabar_return_percent >= 0
    ) or (
        state.acceleration <= 0 and state.intrabar_return_percent <= 0
    )

    if state.volume_ratio >= 1.8 and acceleration >= 0.08 and aligned:
        return "ENTRY_TRIGGER", direction, "Rapid acceleration with relative-volume expansion", 0.75

    if state.volume_ratio >= 1.5 or acceleration >= 0.05:
        return "CONFIRMATION", direction, "Momentum or volume confirms directional movement", 0.62

    if abs(state.intrabar_return_percent) >= 0.05 or acceleration >= 0.025:
        return "EARLY_WARNING", direction, "Emerging intrabar momentum", 0.45

    return "NO_TRADE", "NEUTRAL", "Opening movement lacks confirmed momentum or volume", 0.20
