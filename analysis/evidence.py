"""The reasoning ledger behind an alert.

A human watching a screen can hold three or four things in mind at once. This
module assembles every observation the service has already computed — across
timeframes, across the detector registry, across the option chain — into one
explicit ledger of what agrees, what disagrees, and what is simply missing,
then derives conviction from that ledger rather than from a fixed constant.

The point is auditability. Every entry names its source and its observation, so
an alert can be read backwards: this is what was seen, this is why it was
weighted, this is what would have stopped it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Weights are deliberately flat and few. A heavier scheme would imply a
# calibration this service has not performed.
WEIGHT_STRONG = 2.0
WEIGHT_NORMAL = 1.0
WEIGHT_WEAK = 0.5

# Conviction is bounded well short of certainty: the inputs are mechanical.
MIN_CONVICTION = 0.20
MAX_CONVICTION = 0.85

BULLISH = "BULLISH"
BEARISH = "BEARISH"
NEUTRAL = "NEUTRAL"


@dataclass(frozen=True)
class Observation:
    source: str
    observation: str
    stance: str  # BULLISH / BEARISH / NEUTRAL
    weight: float


@dataclass(frozen=True)
class EvidenceBundle:
    direction: str
    supporting: tuple[Observation, ...]
    opposing: tuple[Observation, ...]
    neutral: tuple[Observation, ...]
    missing: tuple[str, ...]
    support_weight: float
    oppose_weight: float
    agreement_ratio: float
    conviction: float
    veto: str | None
    headline: str

    @property
    def total_observations(self) -> int:
        return len(self.supporting) + len(self.opposing) + len(self.neutral)

    def as_dict(self) -> dict:
        return {
            "direction": self.direction,
            "conviction": round(self.conviction, 3),
            "agreement_ratio": round(self.agreement_ratio, 3),
            "support_weight": round(self.support_weight, 2),
            "oppose_weight": round(self.oppose_weight, 2),
            "veto": self.veto,
            "headline": self.headline,
            "supporting": [
                {"source": o.source, "observation": o.observation} for o in self.supporting
            ],
            "opposing": [
                {"source": o.source, "observation": o.observation} for o in self.opposing
            ],
            "neutral": [
                {"source": o.source, "observation": o.observation} for o in self.neutral
            ],
            "missing": list(self.missing),
        }


def _stance_from_sign(value: float | None, bullish_above: float, bearish_below: float) -> str:
    if value is None:
        return NEUTRAL
    if value > bullish_above:
        return BULLISH
    if value < bearish_below:
        return BEARISH
    return NEUTRAL


def detector_consensus(detections) -> tuple[int, int, int]:
    """Count bullish, bearish and neutral verdicts across the detector registry."""
    bullish = bearish = neutral = 0
    for item in detections or []:
        if isinstance(item, dict):
            signal = str(item.get("direction") or item.get("signal") or "").upper()
            fired = item.get("fired", item.get("triggered", True))
        else:
            signal = str(
                getattr(item, "direction", None) or getattr(item, "signal", "") or ""
            ).upper()
            fired = getattr(item, "fired", True)
        if not fired:
            continue
        if "BULL" in signal:
            bullish += 1
        elif "BEAR" in signal:
            bearish += 1
        else:
            neutral += 1
    return bullish, bearish, neutral


def build_evidence(
    *,
    direction: str,
    price: float,
    ema9: float | None,
    ema21: float | None,
    rsi: float | None,
    score: int | None,
    pcr: float | None,
    call_oi_change: float | None,
    put_oi_change: float | None,
    call_wall: float | None,
    put_wall: float | None,
    opening_stage: str | None,
    opening_direction: str | None,
    opening_volume_ratio: float | None,
    higher_timeframe_bias: str | None = None,
    detections=None,
    data_fresh: bool = True,
    oi_available: bool = True,
    room_to_range: float | None = None,
    expected_move: float | None = None,
    trend_maturity_percent: float | None = None,
) -> EvidenceBundle:
    """Assemble every observation into a ledger and derive conviction from it."""
    entries: list[Observation] = []
    missing: list[str] = []

    def add(source: str, observation: str, stance: str, weight: float = WEIGHT_NORMAL) -> None:
        entries.append(Observation(source, observation, stance, weight))

    # --- Trend structure -------------------------------------------------
    if ema9 is not None and ema21 is not None:
        gap = (ema9 - ema21) / price * 100 if price else 0.0
        stance = BULLISH if ema9 > ema21 else (BEARISH if ema9 < ema21 else NEUTRAL)
        add(
            "EMA structure",
            f"EMA9 {ema9:,.2f} vs EMA21 {ema21:,.2f} ({gap:+.2f}% separation)",
            stance,
            WEIGHT_STRONG if abs(gap) >= 0.1 else WEIGHT_WEAK,
        )
        position = BULLISH if price > ema21 else BEARISH
        add(
            "Price vs EMA21",
            f"Price ₹{price:,.2f} is {'above' if price > ema21 else 'below'} EMA21",
            position,
        )
    else:
        missing.append("EMA values unavailable")

    # --- Momentum --------------------------------------------------------
    if rsi is not None:
        if rsi >= 70:
            add("RSI", f"RSI {rsi:.1f}: overbought, extension risk", BEARISH, WEIGHT_WEAK)
        elif rsi <= 30:
            add("RSI", f"RSI {rsi:.1f}: oversold, snapback risk", BULLISH, WEIGHT_WEAK)
        else:
            add("RSI", f"RSI {rsi:.1f}", _stance_from_sign(rsi, 55.0, 45.0), WEIGHT_NORMAL)
    else:
        missing.append("RSI unavailable")

    # --- Composite score -------------------------------------------------
    if score is not None:
        add(
            "Composite score",
            f"Weighted indicator score {score:+d}",
            _stance_from_sign(float(score), 2.0, -2.0),
            WEIGHT_STRONG if abs(score) >= 4 else WEIGHT_NORMAL,
        )

    # --- Multi-timeframe agreement ---------------------------------------
    if higher_timeframe_bias:
        if higher_timeframe_bias == direction:
            add(
                "Higher timeframe",
                f"Higher timeframe agrees ({higher_timeframe_bias})",
                direction,
                WEIGHT_STRONG,
            )
        elif higher_timeframe_bias in {BULLISH, BEARISH}:
            add(
                "Higher timeframe",
                f"Higher timeframe disagrees ({higher_timeframe_bias}): "
                "this is a counter-trend trade",
                higher_timeframe_bias,
                WEIGHT_STRONG,
            )
        else:
            add("Higher timeframe", "Higher timeframe is neutral", NEUTRAL, WEIGHT_WEAK)
    else:
        missing.append("Higher-timeframe bias not computed")

    # --- Opening / intraday session state --------------------------------
    if opening_stage and opening_stage != "NO_TRADE":
        add(
            "Opening session",
            f"{opening_stage} ({opening_direction})"
            + (f", relative volume {opening_volume_ratio:.2f}x" if opening_volume_ratio else ""),
            opening_direction or NEUTRAL,
            WEIGHT_STRONG if opening_stage == "ENTRY_TRIGGER" else WEIGHT_NORMAL,
        )
    elif opening_volume_ratio:
        add(
            "Relative volume",
            f"{opening_volume_ratio:.2f}x the session's own average rate",
            NEUTRAL if opening_volume_ratio < 1.3 else direction,
            WEIGHT_WEAK,
        )

    # --- Detector registry consensus -------------------------------------
    bullish_count, bearish_count, neutral_count = detector_consensus(detections)
    if bullish_count or bearish_count:
        total = bullish_count + bearish_count
        majority = BULLISH if bullish_count > bearish_count else BEARISH
        share = max(bullish_count, bearish_count) / total
        add(
            "Detector consensus",
            f"{bullish_count} bullish / {bearish_count} bearish patterns fired "
            f"({share * 100:.0f}% one-sided)",
            majority,
            WEIGHT_STRONG if share >= 0.7 else WEIGHT_WEAK,
        )
    elif detections is not None:
        add("Detector consensus", "No directional patterns fired", NEUTRAL, WEIGHT_WEAK)

    # --- Option chain structure ------------------------------------------
    if oi_available:
        if pcr is not None:
            # A high PCR means put writers dominate: supportive for upside.
            add(
                "Put/call ratio",
                f"PCR {pcr:.2f}"
                + (" (put writers dominant)" if pcr > 1.1 else
                   " (call writers dominant)" if pcr < 0.9 else " (balanced)"),
                _stance_from_sign(pcr, 1.1, 0.9),
            )
        if call_oi_change is not None and put_oi_change is not None:
            net = put_oi_change - call_oi_change
            add(
                "OI flow",
                f"Call OI {call_oi_change:+,.0f}, put OI {put_oi_change:+,.0f}",
                _stance_from_sign(net, 0.0, 0.0),
                WEIGHT_WEAK,
            )
        if direction == BULLISH and call_wall:
            distance = call_wall - price
            add(
                "Call wall",
                f"Call wall at {call_wall:,.0f}, {distance:+,.0f} pts away",
                BEARISH if 0 < distance < (expected_move or 0) else NEUTRAL,
                WEIGHT_NORMAL,
            )
        if direction == BEARISH and put_wall:
            distance = price - put_wall
            add(
                "Put wall",
                f"Put wall at {put_wall:,.0f}, {distance:+,.0f} pts away",
                BULLISH if 0 < distance < (expected_move or 0) else NEUTRAL,
                WEIGHT_NORMAL,
            )
    else:
        missing.append("Option chain unavailable: no OI, PCR or wall context")

    # --- Room and maturity -----------------------------------------------
    if room_to_range is not None and expected_move:
        if room_to_range <= 0:
            add(
                "Range position",
                "Price is already beyond the reference range edge",
                NEUTRAL,
                WEIGHT_WEAK,
            )
        elif room_to_range < expected_move:
            add(
                "Range position",
                f"Only {room_to_range:,.0f} pts to the range edge, "
                f"less than the {expected_move:,.0f} pt expected move",
                BEARISH if direction == BULLISH else BULLISH,
                WEIGHT_NORMAL,
            )
    if trend_maturity_percent is not None and trend_maturity_percent >= 85:
        add(
            "Trend maturity",
            f"{trend_maturity_percent:.0f}% of a normal day's range already used",
            BEARISH if direction == BULLISH else BULLISH,
            WEIGHT_NORMAL,
        )

    # --- Tally ------------------------------------------------------------
    supporting = tuple(e for e in entries if e.stance == direction and direction in {BULLISH, BEARISH})
    opposing = tuple(
        e for e in entries
        if e.stance in {BULLISH, BEARISH} and e.stance != direction and direction in {BULLISH, BEARISH}
    )
    neutral = tuple(e for e in entries if e not in supporting and e not in opposing)

    support_weight = sum(e.weight for e in supporting)
    oppose_weight = sum(e.weight for e in opposing)
    decided = support_weight + oppose_weight
    agreement = (support_weight / decided) if decided else 0.0

    # --- Vetoes: conditions that make the direction untradeable -----------
    veto = None
    if not data_fresh:
        veto = "Market data is stale: the signal is not acted on."
    elif direction not in {BULLISH, BEARISH}:
        veto = "No directional signal."
    elif decided == 0:
        veto = "No decisive evidence either way."
    elif agreement < 0.5:
        veto = (
            f"Evidence is net against the direction "
            f"({support_weight:.1f} for vs {oppose_weight:.1f} against)."
        )

    # Conviction scales with agreement and with how much evidence exists,
    # so a 100% agreement on two observations outranks nothing but is not
    # treated like 100% agreement on ten.
    if veto or decided == 0:
        conviction = MIN_CONVICTION
    else:
        breadth = min(1.0, decided / 8.0)
        # Scaled into the ceiling rather than clipped at it, so unanimous-and-
        # broad reaches the cap exactly and every weaker case stays below it.
        # Clipping instead made a disagreeing higher timeframe look identical
        # to an agreeing one.
        raw = MAX_CONVICTION * agreement * (0.55 + 0.45 * breadth)
        penalty = 0.05 * len(missing)
        conviction = max(MIN_CONVICTION, min(MAX_CONVICTION, raw - penalty))

    if veto:
        headline = veto
    else:
        headline = (
            f"{len(supporting)} of {len(supporting) + len(opposing)} decisive observations "
            f"back {direction.lower()} ({agreement * 100:.0f}% weighted agreement)"
        )
        if opposing:
            headline += f"; {len(opposing)} argue against"

    return EvidenceBundle(
        direction=direction,
        supporting=supporting,
        opposing=opposing,
        neutral=neutral,
        missing=tuple(missing),
        support_weight=support_weight,
        oppose_weight=oppose_weight,
        agreement_ratio=agreement,
        conviction=conviction,
        veto=veto,
        headline=headline,
    )


def format_evidence(bundle: EvidenceBundle, *, max_items: int = 5) -> str:
    """Render the ledger for a Telegram alert."""
    lines = [f"WHY — {bundle.headline}", f"Conviction: {bundle.conviction * 100:.0f}%"]
    if bundle.supporting:
        lines.append("For:")
        for item in bundle.supporting[:max_items]:
            lines.append(f"  • {item.source}: {item.observation}")
    if bundle.opposing:
        lines.append("Against:")
        for item in bundle.opposing[:max_items]:
            lines.append(f"  • {item.source}: {item.observation}")
    if bundle.missing:
        lines.append("Not available: " + "; ".join(bundle.missing))
    return "\n".join(lines)
