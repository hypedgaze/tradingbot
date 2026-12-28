"""How long a move may persist, and how long a position should be held.

Everything here is measured from what the market has already done — realised
velocity, realised run lengths, the option's own theta, and the session clock.
None of it forecasts the future. A run-length statistic says how long moves
*have* lasted recently; it is not a promise about this one. Treat every output
as an exit discipline, not a prediction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
# Index options are not held through the close by this service's guidance.
SQUARE_OFF = time(15, 15)
# The midday lull: direction follows through less reliably here.
LULL_START = time(11, 45)
LULL_END = time(13, 15)

TRADING_MINUTES_PER_DAY = 375.0


@dataclass(frozen=True)
class HoldingPlan:
    direction: str
    # Minutes until the projected level is reached at the realised pace.
    minutes_to_first_objective: float | None
    minutes_to_projected: float | None
    # How long comparable moves have persisted recently.
    observed_run_minutes_median: float | None
    observed_run_minutes_max: float | None
    momentum_half_life_minutes: float | None
    # Where theta stops being worth paying.
    theta_breakeven_minutes: float | None
    # The recommended window and its hard stop.
    hold_minutes_low: float | None
    hold_minutes_high: float | None
    hard_exit_ist: str | None
    binding_constraint: str
    reaches_first_objective: bool | None
    trend_maturity_percent: float | None
    in_midday_lull: bool
    minutes_to_close: float
    notes: tuple[str, ...] = field(default_factory=tuple)


def minutes_until(target: time, now: datetime) -> float:
    """Trading minutes from `now` until `target` IST today; 0 once passed."""
    ist_now = now.astimezone(IST)
    boundary = ist_now.replace(
        hour=target.hour, minute=target.minute, second=0, microsecond=0
    )
    return max(0.0, (boundary - ist_now).total_seconds() / 60.0)


def in_midday_lull(now: datetime) -> bool:
    current = now.astimezone(IST).time()
    return LULL_START <= current <= LULL_END


def directional_run_lengths(closes, minutes_per_candle: float = 1.0) -> list[float]:
    """Lengths, in minutes, of consecutive same-direction closes."""
    runs: list[float] = []
    current = 0
    previous_sign = 0
    for index in range(1, len(closes)):
        change = closes[index] - closes[index - 1]
        sign = 1 if change > 0 else (-1 if change < 0 else 0)
        if sign == 0:
            continue
        if sign == previous_sign:
            current += 1
        else:
            if current:
                runs.append(current * minutes_per_candle)
            current = 1
            previous_sign = sign
    if current:
        runs.append(current * minutes_per_candle)
    return runs


def momentum_half_life(velocity: float, acceleration: float) -> float | None:
    """Minutes until the current pace halves, if it is decaying.

    Only meaningful when the move is losing pace: acceleration opposing the
    direction of travel. A move that is still building has no half-life here.
    """
    if velocity == 0:
        return None
    decaying = (velocity > 0 and acceleration < 0) or (velocity < 0 and acceleration > 0)
    if not decaying:
        return None
    decay_per_minute = abs(acceleration)
    if decay_per_minute <= 0:
        return None
    return max(0.5, (abs(velocity) / 2.0) / decay_per_minute)


def theta_breakeven_minutes(
    expected_premium_gain: float | None, theta_per_day: float | None
) -> float | None:
    """Minutes before time decay consumes the projected premium gain."""
    if not expected_premium_gain or expected_premium_gain <= 0:
        return None
    if theta_per_day is None or theta_per_day == 0:
        return None
    theta_per_minute = abs(theta_per_day) / TRADING_MINUTES_PER_DAY
    if theta_per_minute <= 0:
        return None
    return expected_premium_gain / theta_per_minute


def _minutes_to_cover(distance: float | None, points_per_minute: float | None) -> float | None:
    if distance is None or points_per_minute is None:
        return None
    if distance <= 0:
        return 0.0
    if points_per_minute <= 0:
        return None
    return distance / points_per_minute


def build_holding_plan(
    *,
    direction: str,
    spot: float,
    velocity_percent_per_minute: float,
    acceleration: float,
    scope,
    session_closes=None,
    minutes_per_candle: float = 1.0,
    theta_per_day: float | None = None,
    today_range: float | None = None,
    average_daily_range: float | None = None,
    now: datetime | None = None,
) -> HoldingPlan:
    """Combine pace, realised persistence, theta and the clock into a window."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    notes: list[str] = []
    minutes_to_close = minutes_until(SESSION_CLOSE, now)
    minutes_to_square_off = minutes_until(SQUARE_OFF, now)
    lull = in_midday_lull(now)

    if direction not in {"BULLISH", "BEARISH"}:
        return HoldingPlan(
            direction=direction, minutes_to_first_objective=None, minutes_to_projected=None,
            observed_run_minutes_median=None, observed_run_minutes_max=None,
            momentum_half_life_minutes=None, theta_breakeven_minutes=None,
            hold_minutes_low=None, hold_minutes_high=None, hard_exit_ist=None,
            binding_constraint="no directional signal",
            reaches_first_objective=None, trend_maturity_percent=None,
            in_midday_lull=lull, minutes_to_close=minutes_to_close,
            notes=("No directional signal: no holding window is proposed.",),
        )

    # Pace in points per minute, from the realised percent-per-minute velocity.
    points_per_minute = abs(velocity_percent_per_minute) / 100.0 * spot if spot else 0.0

    first_objective = getattr(scope, "conservative_level", None)
    projected = getattr(scope, "projected_level", None)
    minutes_to_first = _minutes_to_cover(
        abs(first_objective - spot) if first_objective is not None else None, points_per_minute
    )
    minutes_to_projected = _minutes_to_cover(
        abs(projected - spot) if projected is not None else None, points_per_minute
    )
    if points_per_minute <= 0:
        notes.append("Pace is flat: time-to-target cannot be estimated from velocity.")

    # How long comparable moves have actually persisted in recent data.
    runs = directional_run_lengths(list(session_closes or []), minutes_per_candle)
    run_median = median(runs) if runs else None
    run_max = max(runs) if runs else None
    if not runs:
        notes.append("Not enough session history to measure realised run length.")

    half_life = momentum_half_life(velocity_percent_per_minute, acceleration)

    premium_gain = None
    premium = getattr(scope, "premium", None)
    if premium is not None and premium.premium_at_target is not None:
        premium_gain = premium.premium_at_target - premium.entry_premium
    theta_minutes = theta_breakeven_minutes(
        premium_gain, theta_per_day if theta_per_day is not None
        else (premium.theta if premium is not None else None)
    )

    # Trend maturity: how much of a normal day's range is already spent.
    maturity = None
    if today_range and average_daily_range and average_daily_range > 0:
        maturity = min(200.0, today_range / average_daily_range * 100.0)
        if maturity >= 85:
            notes.append(
                f"{maturity:.0f}% of a normal day's range is already used: "
                "limited room left for extension."
            )

    # The window: reach the first objective at the low end, the projected level
    # at the high end, then clipped by every binding constraint.
    candidates: list[tuple[float, str]] = []
    if minutes_to_projected is not None:
        candidates.append((minutes_to_projected, "time to projected level at the current pace"))
    if run_median is not None:
        candidates.append((run_median, "median realised run length"))
    if half_life is not None:
        candidates.append((half_life, "momentum half-life (pace is decaying)"))
    if theta_minutes is not None:
        candidates.append((theta_minutes, "theta breakeven on the option premium"))
    candidates.append((minutes_to_square_off, "session square-off at 15:15 IST"))

    hold_high, binding = min(candidates, key=lambda item: item[0])
    hold_low = minutes_to_first if minutes_to_first is not None else hold_high / 2.0
    hold_low = max(1.0, min(hold_low, hold_high))

    # If the binding constraint bites before the first objective is reached,
    # the window is not a plan, it is a warning: the move is not expected to
    # pay before the thing that ends it arrives. Saying "hold 3 minutes" when
    # the first objective is 7 minutes away is advice to exit with nothing.
    reaches_first_objective = None
    if minutes_to_first is not None:
        reaches_first_objective = hold_high >= minutes_to_first
        if not reaches_first_objective:
            notes.append(
                f"The first objective is {minutes_to_first:.0f} min away at the current "
                f"pace, but {binding} bites at {hold_high:.0f} min. The move is not "
                "expected to reach its first objective before then: treat this as a "
                "reason to skip or size down, not as a holding window."
            )

    if lull:
        notes.append(
            "Midday lull (11:45-13:15 IST): follow-through is historically weaker here."
        )
    if minutes_to_square_off <= 0:
        notes.append("Past 15:15 IST: this service does not propose new holding windows.")

    exit_at = now.astimezone(IST) + timedelta(minutes=hold_high)
    square_off_at = now.astimezone(IST).replace(
        hour=SQUARE_OFF.hour, minute=SQUARE_OFF.minute, second=0, microsecond=0
    )
    exit_at = min(exit_at, square_off_at) if square_off_at > now.astimezone(IST) else exit_at

    return HoldingPlan(
        direction=direction,
        minutes_to_first_objective=minutes_to_first,
        minutes_to_projected=minutes_to_projected,
        observed_run_minutes_median=run_median,
        observed_run_minutes_max=run_max,
        momentum_half_life_minutes=half_life,
        theta_breakeven_minutes=theta_minutes,
        hold_minutes_low=hold_low,
        hold_minutes_high=hold_high,
        hard_exit_ist=exit_at.strftime("%H:%M IST"),
        binding_constraint=binding,
        reaches_first_objective=reaches_first_objective,
        trend_maturity_percent=maturity,
        in_midday_lull=lull,
        minutes_to_close=minutes_to_close,
        notes=tuple(notes),
    )


def _fmt(minutes: float | None) -> str:
    if minutes is None:
        return "unavailable"
    if minutes < 60:
        return f"{minutes:.0f} min"
    return f"{minutes / 60:.1f} h"


def format_holding_plan(plan: HoldingPlan) -> str:
    """Render the holding guidance for a Telegram alert."""
    if plan.hold_minutes_high is None:
        return "HOLD: " + (plan.notes[0] if plan.notes else "no guidance available")

    lines = [
        "HOW LONG TO HOLD",
        (
            f"Suggested window: {_fmt(plan.hold_minutes_high)}"
            if abs(plan.hold_minutes_high - plan.hold_minutes_low) < 1.0
            else f"Suggested window: {_fmt(plan.hold_minutes_low)} – {_fmt(plan.hold_minutes_high)}"
        ),
        f"Hard exit by: {plan.hard_exit_ist}",
        f"Limited by: {plan.binding_constraint}",
    ]
    if plan.reaches_first_objective is False:
        lines.append("⚠ Does not reach its first objective before that limit.")
    if plan.minutes_to_first_objective is not None:
        lines.append(
            f"At the current pace: {_fmt(plan.minutes_to_first_objective)} to the first "
            f"objective, {_fmt(plan.minutes_to_projected)} to the projected level"
        )
    if plan.observed_run_minutes_median is not None:
        lines.append(
            f"Moves like this have lasted {_fmt(plan.observed_run_minutes_median)} "
            f"(median, longest {_fmt(plan.observed_run_minutes_max)}) in today's tape"
        )
    if plan.momentum_half_life_minutes is not None:
        lines.append(
            f"⚠ Pace is decaying: roughly {_fmt(plan.momentum_half_life_minutes)} until it halves"
        )
    if plan.theta_breakeven_minutes is not None:
        lines.append(
            f"Theta eats the projected gain after about {_fmt(plan.theta_breakeven_minutes)}"
        )
    if plan.trend_maturity_percent is not None:
        lines.append(f"Day's range used: {plan.trend_maturity_percent:.0f}%")
    for note in plan.notes:
        lines.append(f"Note: {note}")
    lines.append(
        "Persistence is measured from today's realised moves, not predicted."
    )
    return "\n".join(lines)
