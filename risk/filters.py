"""Conservative gating for informational directional assessments."""

from __future__ import annotations

# RSI must clear the neutral band before a direction is accepted.
BULLISH_RSI_CONFIRMATION = 55.0
BEARISH_RSI_CONFIRMATION = 45.0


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

    # The score alone is not sufficient. Two trend points plus a skewed PCR can
    # reach +3 while momentum is flat, which turned a sideways market into a
    # directional call. Momentum must confirm the direction independently: RSI
    # has to leave the neutral band, in agreement with the trend structure.
    if score >= 3 and ema9 > ema21 and price > ema21 and rsi >= BULLISH_RSI_CONFIRMATION:
        return "BULLISH"
    if score <= -3 and ema9 < ema21 and price < ema21 and rsi <= BEARISH_RSI_CONFIRMATION:
        return "BEARISH"
    return "NEUTRAL / MIXED"
