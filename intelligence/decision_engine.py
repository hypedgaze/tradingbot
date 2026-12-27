"""Unified confluence, risk and no-trade decision engine."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketDecision:
    direction: str
    setup: str
    score: float
    confidence: float
    supporting_factors: tuple[str, ...]
    conflicting_factors: tuple[str, ...]
    reasons: tuple[str, ...]


def decide(
    *,
    higher_timeframe_direction: str,
    detections: list,
    derivatives: dict | None,
    news_events: list | None,
    risk_valid: bool,
    data_fresh: bool,
) -> MarketDecision:
    supporting = []
    conflicting = []
    bullish = 0.0
    bearish = 0.0

    if higher_timeframe_direction == "BULLISH":
        bullish += 2
        supporting.append("Higher timeframe bullish")
    elif higher_timeframe_direction == "BEARISH":
        bearish += 2
        supporting.append("Higher timeframe bearish")

    for detection in detections:
        weight = float(detection.confidence) * float(detection.strength)
        if detection.direction == "BULLISH":
            bullish += weight
            if weight >= 0.35:
                supporting.append(detection.detector_id)
        elif detection.direction == "BEARISH":
            bearish += weight
            if weight >= 0.35:
                supporting.append(detection.detector_id)
        elif weight >= 0.35:
            conflicting.append(detection.detector_id)

    if derivatives:
        pcr = derivatives.get("pcr")
        if pcr is not None:
            if pcr >= 1.2:
                bullish += 0.75
                supporting.append("PCR above 1.2")
            elif pcr <= 0.8:
                bearish += 0.75
                supporting.append("PCR below 0.8")
        call_change = derivatives.get("call_oi_change", 0) or 0
        put_change = derivatives.get("put_oi_change", 0) or 0
        if put_change > 0:
            bullish += 0.5
        if call_change > 0:
            bearish += 0.5

    for event in news_events or []:
        if event.sentiment == "BULLISH" and event.impact_level == "HIGH":
            bullish += event.confidence
            supporting.append("High-impact bullish news")
        elif event.sentiment == "BEARISH" and event.impact_level == "HIGH":
            bearish += event.confidence
            supporting.append("High-impact bearish news")
        elif event.impact_level == "HIGH":
            conflicting.append("High-impact conflicting news")

    score = bullish - bearish
    if score >= 3 and bullish >= bearish * 1.5:
        direction = "BULLISH"
    elif score <= -3 and bearish >= bullish * 1.5:
        direction = "BEARISH"
    else:
        direction = "NO_TRADE"

    reasons = []
    if not data_fresh:
        reasons.append("Data freshness failed")
        direction = "NO_TRADE"
    if not risk_valid:
        reasons.append("Independent risk validation failed")
        direction = "NO_TRADE"

    total = max(bullish + bearish, 1e-9)
    confidence = abs(bullish - bearish) / total
    setup = "MULTI_FACTOR_CONFLUENCE" if direction != "NO_TRADE" else "NO_TRADE"
    return MarketDecision(
        direction,
        setup,
        score,
        confidence,
        tuple(supporting),
        tuple(conflicting),
        tuple(reasons),
    )
