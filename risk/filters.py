"""Conservative gating for informational directional assessments."""

from __future__ import annotations


def qualifying_bias(report: dict) -> str:
    """Return a bias only when technical and options data are both usable."""
    if not report.get("data_fresh") or not report.get("oi_available"):
        return "NEUTRAL / MIXED"
    if report.get("pcr") is None:
        return "NEUTRAL / MIXED"

    score = report.get("score", 0)
    rsi = report.get("rsi")
    ema9 = report.get("ema9")
    ema21 = report.get("ema21")
    price = report.get("price")
    if any(value is None for value in (rsi, ema9, ema21, price)):
        return "NEUTRAL / MIXED"

    if score >= 3 and ema9 > ema21 and price > ema21 and rsi > 45:
        return "BULLISH"
    if score <= -3 and ema9 < ema21 and price < ema21 and rsi < 55:
        return "BEARISH"
    return "NEUTRAL / MIXED"
