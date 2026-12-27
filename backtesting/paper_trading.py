"""Read-only paper-trade lifecycle and outcome accounting."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PaperPosition:
    direction: str
    entry_price: float
    stop_loss: float
    target_1: float
    target_2: float
    quantity: int
    opened_at_ms: int


@dataclass(frozen=True)
class PaperOutcome:
    exit_price: float
    closed_at_ms: int
    pnl: float
    r_multiple: float
    status: str


class PaperTrader:
    def __init__(self, brokerage_per_side: float = 20.0, statutory_and_slippage_bps: float = 5.0):
        self.brokerage_per_side = brokerage_per_side
        self.slippage_bps = statutory_and_slippage_bps

    def open(self, plan, spot: float, timestamp_ms: int) -> PaperPosition:
        if not plan.valid:
            raise ValueError("Cannot open paper position from an invalid risk plan")
        entry = (plan.entry_low + plan.entry_high) / 2
        return PaperPosition(
            direction=plan.direction,
            entry_price=entry,
            stop_loss=plan.stop_loss,
            target_1=plan.target_1,
            target_2=plan.target_2,
            quantity=max(1, plan.quantity),
            opened_at_ms=timestamp_ms,
        )

    def update(self, position: PaperPosition, high: float, low: float, close: float, timestamp_ms: int) -> PaperOutcome | None:
        if position.direction == "BULLISH":
            if low <= position.stop_loss:
                exit_price = position.stop_loss
                status = "STOP_LOSS"
            elif high >= position.target_2:
                exit_price = position.target_2
                status = "TARGET_2"
            elif high >= position.target_1:
                exit_price = position.target_1
                status = "TARGET_1"
            else:
                return None
        else:
            if high >= position.stop_loss:
                exit_price = position.stop_loss
                status = "STOP_LOSS"
            elif low <= position.target_2:
                exit_price = position.target_2
                status = "TARGET_2"
            elif low <= position.target_1:
                exit_price = position.target_1
                status = "TARGET_1"
            else:
                return None

        slippage_cost = position.entry_price * self.slippage_bps / 10000 * position.quantity
        gross = (exit_price - position.entry_price) * position.quantity
        if position.direction == "BEARISH":
            gross = -gross
        pnl = gross - slippage_cost - (2 * self.brokerage_per_side)
        initial_risk = abs(position.entry_price - position.stop_loss) * position.quantity
        r_multiple = pnl / initial_risk if initial_risk else 0
        return PaperOutcome(exit_price, timestamp_ms, pnl, r_multiple, status)
