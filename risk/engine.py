"""Independent risk validation and paper-trade planning."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TradePlan:
    direction: str
    entry_low: float
    entry_high: float
    stop_loss: float
    target_1: float
    target_2: float
    risk_per_unit: float
    reward_per_unit: float
    risk_reward: float
    quantity: int
    max_risk_value: float
    valid: bool
    reasons: tuple[str, ...]


def build_trade_plan(
    direction: str,
    spot: float,
    atr: float | None,
    spread_ratio: float,
    account_risk: float,
    risk_percent: float = 0.0025,
    lot_size: int = 1,
) -> TradePlan:
    reasons = []
    if direction not in {"BULLISH", "BEARISH"}:
        reasons.append("No directional setup")
    if spot <= 0:
        reasons.append("Invalid spot price")
    if atr is None or atr <= 0:
        reasons.append("ATR unavailable")
    if spread_ratio < 0 or spread_ratio > 0.02:
        reasons.append("Spread/liquidity constraint not acceptable")

    if reasons:
        return TradePlan(direction, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, False, tuple(reasons))

    stop_distance = max(atr * 1.25, spot * 0.002)
    if direction == "BULLISH":
        entry_low, entry_high = spot - atr * 0.15, spot + atr * 0.15
        stop_loss = entry_low - stop_distance
        target_1 = entry_high + stop_distance * 2.0
        target_2 = entry_high + stop_distance * 2.5
    else:
        entry_low, entry_high = spot - atr * 0.15, spot + atr * 0.15
        stop_loss = entry_high + stop_distance
        target_1 = entry_low - stop_distance * 2.0
        target_2 = entry_low - stop_distance * 2.5

    risk_per_unit = abs(((entry_low + entry_high) / 2) - stop_loss)
    reward_per_unit = abs(target_1 - ((entry_low + entry_high) / 2))
    risk_reward = reward_per_unit / risk_per_unit if risk_per_unit else 0
    max_risk_value = account_risk * risk_percent
    quantity = int(max_risk_value / (risk_per_unit * lot_size)) * lot_size if risk_per_unit else 0

    if risk_reward < 1.5:
        reasons.append("Risk/reward below 1.5")
    if quantity <= 0:
        reasons.append("Insufficient account risk capacity")
    valid = not reasons
    return TradePlan(
        direction,
        entry_low,
        entry_high,
        stop_loss,
        target_1,
        target_2,
        risk_per_unit,
        reward_per_unit,
        risk_reward,
        quantity,
        max_risk_value,
        valid,
        tuple(reasons),
    )
