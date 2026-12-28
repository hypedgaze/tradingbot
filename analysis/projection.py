"""Forward scope for a signal: how far the index and the option premium can travel.

Every number here is derived from values the broker actually returned — ATR from
completed candles, the session range, and the exchange-supplied option Greeks.
Nothing is calibrated against historical win rates, so these are mechanical
projections of a move, not forecasts of profit and not a probability of success.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# A signal is normally worked over the next handful of candles rather than the
# whole session; the band is scaled to that horizon.
DEFAULT_HORIZON_CANDLES = 4
# Conventional scaling of a per-candle range to an N-candle range.
_ROOT_TIME_SCALING = 0.5
TRADING_MINUTES_PER_DAY = 375.0


@dataclass(frozen=True)
class PremiumProjection:
    option_type: str
    strike: float
    entry_premium: float
    delta: float | None
    gamma: float | None
    theta: float | None
    premium_at_target: float | None
    premium_at_stop: float | None
    premium_change_percent: float | None
    theta_cost: float | None
    basis: str


@dataclass(frozen=True)
class MoveScope:
    direction: str
    spot: float
    atr: float | None
    horizon_candles: int
    expected_move: float | None
    expected_move_percent: float | None
    projected_level: float | None
    conservative_level: float | None
    stretch_level: float | None
    invalidation_level: float | None
    range_high: float | None
    range_low: float | None
    room_to_range: float | None
    premium: PremiumProjection | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)


def expected_move(atr: float | None, horizon_candles: int = DEFAULT_HORIZON_CANDLES) -> float | None:
    """Scale a single-candle ATR to an N-candle expected range."""
    if atr is None or atr <= 0 or horizon_candles <= 0:
        return None
    return atr * (horizon_candles ** _ROOT_TIME_SCALING)


def project_option_premium(
    *,
    option_type: str,
    strike: float,
    entry_premium: float | None,
    delta: float | None,
    gamma: float | None,
    theta: float | None,
    move_to_target: float,
    move_to_stop: float,
    horizon_minutes: float,
) -> PremiumProjection | None:
    """Project a premium with the exchange's own Greeks.

    Uses the standard second-order expansion
    ``dP = delta*dS + 0.5*gamma*dS^2 + theta*dt``.
    The expansion degrades for very large moves, so it is reported as an
    approximation over the stated horizon and never below zero.
    """
    if entry_premium is None or entry_premium <= 0:
        return None
    if delta is None:
        return None

    signed_delta = float(delta)
    theta_cost = None
    if theta is not None and horizon_minutes > 0:
        theta_cost = abs(float(theta)) * (horizon_minutes / TRADING_MINUTES_PER_DAY)

    def value_after(move: float) -> float:
        change = signed_delta * move
        if gamma is not None:
            change += 0.5 * float(gamma) * (move ** 2)
        if theta_cost is not None:
            change -= theta_cost
        return max(0.0, entry_premium + change)

    at_target = value_after(move_to_target)
    at_stop = value_after(move_to_stop)
    change_percent = ((at_target - entry_premium) / entry_premium) * 100

    return PremiumProjection(
        option_type=option_type,
        strike=strike,
        entry_premium=entry_premium,
        delta=signed_delta,
        gamma=float(gamma) if gamma is not None else None,
        theta=float(theta) if theta is not None else None,
        premium_at_target=at_target,
        premium_at_stop=at_stop,
        premium_change_percent=change_percent,
        theta_cost=theta_cost,
        basis="delta/gamma/theta expansion on exchange-supplied Greeks",
    )


def select_actionable_leg(chain, direction: str):
    """Return the at-the-money leg that expresses the direction.

    BULLISH is expressed with the ATM call, BEARISH with the ATM put.
    """
    if chain is None or not getattr(chain, "rows", None):
        return None, None
    spot = float(chain.underlying_ltp)
    priced = [
        row for row in chain.rows
        if (row.call and row.call.ltp) or (row.put and row.put.ltp)
    ]
    if not priced:
        return None, None
    row = min(priced, key=lambda item: abs(float(item.strike) - spot))
    if direction == "BULLISH":
        return row.strike, row.call
    if direction == "BEARISH":
        return row.strike, row.put
    return None, None


def build_scope(
    *,
    direction: str,
    spot: float,
    atr: float | None,
    horizon_candles: int = DEFAULT_HORIZON_CANDLES,
    candle_minutes: float = 5.0,
    range_high: float | None = None,
    range_low: float | None = None,
    chain=None,
) -> MoveScope:
    """Build the full forward scope for a directional signal."""
    notes: list[str] = []
    move = expected_move(atr, horizon_candles)

    if direction not in {"BULLISH", "BEARISH"}:
        return MoveScope(
            direction=direction, spot=spot, atr=atr, horizon_candles=horizon_candles,
            expected_move=None, expected_move_percent=None, projected_level=None,
            conservative_level=None, stretch_level=None, invalidation_level=None,
            range_high=range_high, range_low=range_low, room_to_range=None,
            notes=("No directional signal: no scope is projected.",),
        )
    if move is None:
        notes.append("ATR unavailable: distance targets cannot be projected.")
        return MoveScope(
            direction=direction, spot=spot, atr=atr, horizon_candles=horizon_candles,
            expected_move=None, expected_move_percent=None, projected_level=None,
            conservative_level=None, stretch_level=None, invalidation_level=None,
            range_high=range_high, range_low=range_low, room_to_range=None,
            notes=tuple(notes),
        )

    sign = 1.0 if direction == "BULLISH" else -1.0
    projected_level = spot + sign * move
    conservative_level = spot + sign * move * 0.5
    stretch_level = spot + sign * move * 1.5
    invalidation_level = spot - sign * max(atr or 0.0, spot * 0.0015)

    room_to_range = None
    if direction == "BULLISH" and range_high is not None:
        room_to_range = range_high - spot
        if room_to_range <= 0:
            notes.append("Price is already above the reference range high.")
    elif direction == "BEARISH" and range_low is not None:
        room_to_range = spot - range_low
        if room_to_range <= 0:
            notes.append("Price is already below the reference range low.")

    premium = None
    strike, leg = select_actionable_leg(chain, direction)
    if leg is not None and strike is not None:
        premium = project_option_premium(
            option_type="CE" if direction == "BULLISH" else "PE",
            strike=float(strike),
            entry_premium=leg.ltp,
            delta=leg.delta,
            gamma=leg.gamma,
            theta=leg.theta,
            move_to_target=sign * move,
            move_to_stop=invalidation_level - spot,
            horizon_minutes=horizon_candles * candle_minutes,
        )
        if premium is None:
            notes.append("Option Greeks incomplete: premium travel not projected.")
    elif chain is not None:
        notes.append("No priced at-the-money leg: premium travel not projected.")

    return MoveScope(
        direction=direction,
        spot=spot,
        atr=atr,
        horizon_candles=horizon_candles,
        expected_move=move,
        expected_move_percent=(move / spot * 100) if spot else None,
        projected_level=projected_level,
        conservative_level=conservative_level,
        stretch_level=stretch_level,
        invalidation_level=invalidation_level,
        range_high=range_high,
        range_low=range_low,
        room_to_range=room_to_range,
        premium=premium,
        notes=tuple(notes),
    )


def format_scope(scope: MoveScope) -> str:
    """Render the scope for a Telegram alert."""
    if scope.expected_move is None:
        return "Scope: unavailable (" + (scope.notes[0] if scope.notes else "insufficient data") + ")"

    arrow = "climb" if scope.direction == "BULLISH" else "fall"
    lines = [
        f"SCOPE — how far it may {arrow} (next ~{scope.horizon_candles} candles)",
        f"Expected move: ±{scope.expected_move:,.0f} pts ({scope.expected_move_percent:.2f}%) from ₹{scope.spot:,.2f}",
        f"First objective: ₹{scope.conservative_level:,.2f}",
        f"Projected: ₹{scope.projected_level:,.2f}",
        f"Stretch: ₹{scope.stretch_level:,.2f}",
        f"Invalidation: ₹{scope.invalidation_level:,.2f}",
    ]
    if scope.room_to_range is not None:
        reference = "range high" if scope.direction == "BULLISH" else "range low"
        lines.append(f"Room to {reference}: {scope.room_to_range:,.0f} pts")

    premium = scope.premium
    if premium is not None:
        lines.append(
            f"{premium.option_type} {premium.strike:,.0f} premium: ₹{premium.entry_premium:,.2f} "
            f"→ ₹{premium.premium_at_target:,.2f} ({premium.premium_change_percent:+.1f}%) at the projected level"
        )
        lines.append(
            f"If invalidated: ₹{premium.premium_at_stop:,.2f}"
            + (f" · theta cost over horizon ≈ ₹{premium.theta_cost:,.2f}" if premium.theta_cost else "")
        )
        lines.append("Premium path from exchange Greeks; an approximation, not a quote.")
    for note in scope.notes:
        lines.append(f"Note: {note}")
    return "\n".join(lines)
