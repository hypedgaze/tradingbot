"""Evidence-based promotion gate for automated informational signal monitoring."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PromotionDecision:
    promoted: bool
    reasons: tuple[str, ...]


def evaluate_promotion(
    backtest_metrics,
    paper_metrics: dict | None = None,
    calibration_brier: float | None = None,
    *,
    min_backtest_trades: int = 100,
    min_win_rate: float = 0.52,
    min_profit_factor: float = 1.25,
    min_expectancy: float = 0.10,
    min_paper_trades: int = 30,
    min_paper_win_rate: float = 0.50,
    max_brier_score: float = 0.24,
) -> PromotionDecision:
    reasons = []
    trades = int(getattr(backtest_metrics, "trades", 0))
    win_rate = float(getattr(backtest_metrics, "win_rate", 0))
    profit_factor = float(getattr(backtest_metrics, "profit_factor", 0))
    expectancy = float(getattr(backtest_metrics, "expectancy", 0))

    if trades < min_backtest_trades:
        reasons.append(f"Backtest trades {trades} below {min_backtest_trades}")
    if win_rate < min_win_rate:
        reasons.append(f"Backtest win rate {win_rate:.1%} below {min_win_rate:.1%}")
    if profit_factor < min_profit_factor:
        reasons.append(f"Profit factor {profit_factor:.2f} below {min_profit_factor:.2f}")
    if expectancy <= min_expectancy:
        reasons.append(f"Expectancy {expectancy:.3f} does not exceed {min_expectancy:.3f}")

    paper = paper_metrics or {}
    paper_trades = int(paper.get("trades", 0))
    paper_win_rate = float(paper.get("win_rate", 0))
    if paper_trades < min_paper_trades:
        reasons.append(f"Paper trades {paper_trades} below {min_paper_trades}")
    if paper_win_rate < min_paper_win_rate:
        reasons.append(f"Paper win rate {paper_win_rate:.1%} below {min_paper_win_rate:.1%}")

    if calibration_brier is not None:
        if calibration_brier > max_brier_score:
            reasons.append(f"Brier score {calibration_brier:.3f} above {max_brier_score:.3f}")

    return PromotionDecision(promoted=not reasons, reasons=tuple(reasons))
