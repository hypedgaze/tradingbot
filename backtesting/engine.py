"""Event-driven backtest core for deterministic or ML-generated setup callbacks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass(frozen=True)
class BacktestTrade:
    timestamp_ms: int
    direction: str
    entry: float
    stop: float
    target: float
    exit: float
    pnl: float
    r_multiple: float


@dataclass(frozen=True)
class BacktestMetrics:
    trades: int
    win_rate: float
    profit_factor: float
    expectancy: float
    average_r: float
    max_drawdown: float


def run_backtest(
    candles: Iterable[dict],
    setup_callback: Callable[[dict, list[dict]], dict | None],
    slippage_bps: float = 5.0,
) -> tuple[tuple[BacktestTrade, ...], BacktestMetrics]:
    history = []
    trades = []
    for candle in candles:
        setup = setup_callback(candle, history)
        if setup:
            direction = setup["direction"]
            entry = float(setup["entry"])
            stop = float(setup["stop"])
            target = float(setup["target"])
            high = float(candle["high"])
            low = float(candle["low"])
            if direction == "BULLISH":
                if low <= stop:
                    exit_price = stop
                elif high >= target:
                    exit_price = target
                else:
                    history.append(candle)
                    continue
                gross = exit_price - entry
            else:
                if high >= stop:
                    exit_price = stop
                elif low <= target:
                    exit_price = target
                else:
                    history.append(candle)
                    continue
                gross = entry - exit_price
            slippage = entry * slippage_bps / 10000
            pnl = gross - slippage
            risk = abs(entry - stop)
            r_multiple = pnl / risk if risk else 0
            trades.append(BacktestTrade(
                int(candle["timestamp_ms"]), direction, entry, stop, target,
                exit_price, pnl, r_multiple,
            ))
        history.append(candle)

    pnls = [trade.pnl for trade in trades]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl <= 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    win_rate = len(wins) / len(trades) if trades else 0
    profit_factor = gross_profit / gross_loss if gross_loss else (gross_profit if gross_profit else 0)
    expectancy = sum(pnls) / len(pnls) if pnls else 0
    average_r = sum(trade.r_multiple for trade in trades) / len(trades) if trades else 0

    equity = 0.0
    peak = 0.0
    max_drawdown = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, peak - equity)
    return tuple(trades), BacktestMetrics(
        len(trades), win_rate, profit_factor, expectancy, average_r, max_drawdown,
    )
