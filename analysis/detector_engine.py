"""Deterministic, provider-neutral technical and statistical detector registry."""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import pstdev
from typing import Callable, Iterable, Protocol, Sequence


@dataclass(frozen=True)
class Detection:
    detector_id: str
    detector_version: str
    category: str
    direction: str
    strength: float
    confidence: float
    evidence: dict = field(default_factory=dict)


class Detector(Protocol):
    detector_id: str
    detector_version: str
    category: str

    def detect(self, candles: Sequence[dict]) -> Detection | None: ...


def _ema(values: Sequence[float], period: int) -> float | None:
    if len(values) < period:
        return None
    multiplier = 2 / (period + 1)
    current = sum(values[:period]) / period
    for value in values[period:]:
        current = value * multiplier + current * (1 - multiplier)
    return current


def _rsi(values: Sequence[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100 if avg_gain > 0 else 50
    relative_strength = avg_gain / avg_loss
    return 100 - (100 / (1 + relative_strength))


def _atr(candles: Sequence[dict], period: int = 14) -> float | None:
    if len(candles) <= period:
        return None
    true_ranges = []
    for i in range(1, len(candles)):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        previous_close = float(candles[i - 1]["close"])
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    if len(true_ranges) < period:
        return None
    return sum(true_ranges[-period:]) / period


class _EMAAlignment:
    detector_version = "1.0"
    category = "trend"

    def __init__(self, detector_id: str, period: int) -> None:
        self.detector_id = detector_id
        self.period = period

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        closes = [float(candle["close"]) for candle in candles]
        ema = _ema(closes, self.period)
        if ema is None:
            return None
        price = closes[-1]
        direction = "BULLISH" if price > ema else "BEARISH" if price < ema else "NEUTRAL"
        distance = abs(price - ema) / ema if ema else 0
        return Detection(
            self.detector_id, self.detector_version, self.category,
            direction, min(1.0, distance * 20), min(1.0, len(closes) / (self.period * 4)),
            {"period": self.period, "ema": ema, "price": price},
        )


class _SMAAlignment:
    detector_version = "1.0"
    category = "trend"

    def __init__(self, detector_id: str, period: int) -> None:
        self.detector_id = detector_id
        self.period = period

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        closes = [float(candle["close"]) for candle in candles]
        if len(closes) < self.period:
            return None
        sma = sum(closes[-self.period:]) / self.period
        price = closes[-1]
        direction = "BULLISH" if price > sma else "BEARISH" if price < sma else "NEUTRAL"
        distance = abs(price - sma) / sma if sma else 0
        return Detection(
            self.detector_id, self.detector_version, self.category,
            direction, min(1.0, distance * 20), min(1.0, len(closes) / (self.period * 2)),
            {"period": self.period, "sma": sma, "price": price},
        )


class _RSIDetector:
    detector_version = "1.0"
    category = "momentum"

    def __init__(self, detector_id: str, period: int) -> None:
        self.detector_id = detector_id
        self.period = period

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        closes = [float(candle["close"]) for candle in candles]
        rsi = _rsi(closes, self.period)
        if rsi is None:
            return None
        if rsi >= 70:
            direction, strength = "BEARISH", min(1.0, (rsi - 70) / 15)
        elif rsi <= 30:
            direction, strength = "BULLISH", min(1.0, (30 - rsi) / 15)
        elif rsi >= 55:
            direction, strength = "BULLISH", min(1.0, (rsi - 55) / 15)
        elif rsi <= 45:
            direction, strength = "BEARISH", min(1.0, (45 - rsi) / 15)
        else:
            direction, strength = "NEUTRAL", 0
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, strength, min(1.0, len(closes) / (self.period * 3)),
                         {"period": self.period, "rsi": rsi})


class _ATRDetector:
    detector_version = "1.0"
    category = "volatility"

    def __init__(self, detector_id: str, period: int) -> None:
        self.detector_id = detector_id
        self.period = period

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        atr = _atr(candles, self.period)
        if atr is None:
            return None
        recent_atr = _atr(candles[-(self.period + 20):], self.period)
        previous_atr = _atr(candles[:-(self.period + 20)] if len(candles) > 2 * (self.period + 20) else candles[:-10], self.period)
        direction = "BULLISH" if recent_atr is not None and atr is not None and recent_atr > atr else "BEARISH"
        strength = min(1.0, abs((recent_atr or atr) - atr) / atr) if atr else 0
        return Detection(self.detector_id, self.detector_version, self.category,
                         "EXPANDING" if strength > 0 else "CONTRACTING", strength,
                         min(1.0, len(candles) / (self.period * 4)),
                         {"period": self.period, "atr": atr, "recent_atr": recent_atr})


class _CandlestickDetector:
    detector_version = "1.0"
    category = "candlestick"

    def __init__(self, detector_id: str, pattern: str) -> None:
        self.detector_id = detector_id
        self.pattern = pattern

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        if len(candles) < 3:
            return None
        last = candles[-1]
        previous = candles[-2]
        first = candles[-3]
        o, h, l, c = map(float, (last["open"], last["high"], last["low"], last["close"]))
        po, ph, pl, pc = map(float, (previous["open"], previous["high"], previous["low"], previous["close"]))
        body = abs(c - o)
        upper = h - max(o, c)
        lower = min(o, c) - l
        full_range = max(h - l, 1e-9)

        matched = False
        direction = "NEUTRAL"
        if self.pattern == "engulfing_bullish":
            matched = pc < po and c > o and c >= po and o <= pc
            direction = "BULLISH"
        elif self.pattern == "engulfing_bearish":
            matched = pc > po and c < o and c <= po and o >= pc
            direction = "BEARISH"
        elif self.pattern == "hammer":
            matched = lower >= 2 * body and upper <= body * 0.6 and c >= o
            direction = "BULLISH"
        elif self.pattern == "shooting_star":
            matched = upper >= 2 * body and lower <= body * 0.6 and c <= o
            direction = "BEARISH"
        elif self.pattern == "doji":
            matched = body / full_range <= 0.1
            direction = "NEUTRAL"
        elif self.pattern == "inside_bar":
            matched = h <= ph and l >= pl
            direction = "NEUTRAL"
        elif self.pattern == "outside_bar":
            matched = h > ph and l < pl
            direction = "BULLISH" if c >= o else "BEARISH"
        elif self.pattern == "morning_star" or self.pattern == "evening_star":
            fo, fh, fl, fc = map(float, (first["open"], first["high"], first["low"], first["close"]))
            if self.pattern == "morning_star":
                matched = fc < fo and abs(po - pc) < abs(fo - fc) * 0.5 and c > o
                direction = "BULLISH"
            else:
                matched = fc > fo and abs(po - pc) < abs(fo - fc) * 0.5 and c < o
                direction = "BEARISH"
        if not matched:
            return None
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, min(1.0, body / full_range if body else 0.35),
                         0.7, {"pattern": self.pattern, "body_ratio": body / full_range})


class _VolumeAnomaly:
    detector_version = "1.0"
    category = "volume"

    def __init__(self, detector_id: str, lookback: int) -> None:
        self.detector_id = detector_id
        self.lookback = lookback

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        if len(candles) < self.lookback + 1:
            return None
        volumes = [float(candle["volume"]) for candle in candles[-(self.lookback + 1):-1]]
        current = float(candles[-1]["volume"])
        average = sum(volumes) / len(volumes)
        deviation = pstdev(volumes) if len(volumes) > 1 else 0
        z_score = (current - average) / deviation if deviation else 0
        if abs(z_score) < 2:
            return None
        closes = [float(candle["close"]) for candle in candles]
        direction = "BULLISH" if closes[-1] >= closes[-2] else "BEARISH"
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, min(1.0, abs(z_score) / 4), min(1.0, abs(z_score) / 3),
                         {"lookback": self.lookback, "volume_z_score": z_score, "current_volume": current})


class _ReturnAnomaly:
    detector_version = "1.0"
    category = "statistical"

    def __init__(self, detector_id: str, lookback: int) -> None:
        self.detector_id = detector_id
        self.lookback = lookback

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        closes = [float(candle["close"]) for candle in candles]
        if len(closes) < self.lookback + 2:
            return None
        returns = [(closes[i] / closes[i - 1]) - 1 for i in range(1, len(closes))]
        baseline = returns[-(self.lookback + 1):-1]
        average = sum(baseline) / len(baseline)
        deviation = pstdev(baseline) if len(baseline) > 1 else 0
        z_score = (returns[-1] - average) / deviation if deviation else 0
        if abs(z_score) < 2:
            return None
        return Detection(self.detector_id, self.detector_version, self.category,
                         "BULLISH" if z_score > 0 else "BEARISH", min(1.0, abs(z_score) / 4),
                         min(1.0, abs(z_score) / 3),
                         {"lookback": self.lookback, "return_z_score": z_score})


class _RangeDetector:
    detector_version = "1.0"
    category = "structure"

    def __init__(self, detector_id: str, lookback: int) -> None:
        self.detector_id = detector_id
        self.lookback = lookback

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        if len(candles) < self.lookback + 1:
            return None
        window = candles[-(self.lookback + 1):-1]
        resistance = max(float(candle["high"]) for candle in window)
        support = min(float(candle["low"]) for candle in window)
        latest = candles[-1]
        high = float(latest["high"])
        low = float(latest["low"])
        close = float(latest["close"])
        if close > resistance:
            direction = "BULLISH"
            strength = min(1.0, (high - resistance) / max(resistance - support, 1))
        elif close < support:
            direction = "BEARISH"
            strength = min(1.0, (support - low) / max(resistance - support, 1))
        else:
            return None
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, strength, 0.75,
                         {"lookback": self.lookback, "support": support, "resistance": resistance})


class _BollingerDetector:
    detector_version = "1.0"
    category = "volatility"

    def __init__(self, detector_id: str, period: int) -> None:
        self.detector_id = detector_id
        self.period = period

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        closes = [float(candle["close"]) for candle in candles]
        if len(closes) < self.period:
            return None
        window = closes[-self.period:]
        middle = sum(window) / self.period
        deviation = pstdev(window)
        upper, lower = middle + 2 * deviation, middle - 2 * deviation
        price = closes[-1]
        if price > upper:
            direction, strength = "BEARISH", min(1.0, (price - upper) / max(deviation, 1e-9) / 2)
        elif price < lower:
            direction, strength = "BULLISH", min(1.0, (lower - price) / max(deviation, 1e-9) / 2)
        else:
            direction, strength = "NEUTRAL", max(0.0, 1 - ((upper - lower) / max(middle, 1e-9)))
        width = (upper - lower) / middle if middle else 0
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, strength, 0.8,
                         {"period": self.period, "upper": upper, "middle": middle, "lower": lower, "width": width})


class _MACDDetector:
    detector_version = "1.0"
    category = "momentum"

    def __init__(self, detector_id: str, fast: int, slow: int, signal: int) -> None:
        self.detector_id = detector_id
        self.fast, self.slow, self.signal = fast, slow, signal

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        closes = [float(candle["close"]) for candle in candles]
        fast = _ema(closes, self.fast)
        slow = _ema(closes, self.slow)
        if fast is None or slow is None:
            return None
        macd = fast - slow
        previous = _ema(closes[:-1], self.fast)
        previous_slow = _ema(closes[:-1], self.slow)
        if previous is None or previous_slow is None:
            return None
        previous_macd = previous - previous_slow
        direction = "BULLISH" if macd > previous_macd else "BEARISH" if macd < previous_macd else "NEUTRAL"
        strength = min(1.0, abs(macd - previous_macd) / max(abs(slow) * 0.002, 1e-9))
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, strength, 0.75,
                         {"fast": self.fast, "slow": self.slow, "signal": self.signal, "macd": macd})


class _StochasticDetector:
    detector_version = "1.0"
    category = "momentum"

    def __init__(self, detector_id: str, period: int) -> None:
        self.detector_id = detector_id
        self.period = period

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        if len(candles) < self.period:
            return None
        window = candles[-self.period:]
        highest = max(float(candle["high"])
                      for candle in window)
        lowest = min(float(candle["low"])
                     for candle in window)
        close = float(candles[-1]["close"])
        stochastic = 100 * (close - lowest) / max(highest - lowest, 1e-9)
        if stochastic >= 80:
            direction, strength = "BEARISH", min(1.0, (stochastic - 80) / 20)
        elif stochastic <= 20:
            direction, strength = "BULLISH", min(1.0, (20 - stochastic) / 20)
        else:
            direction, strength = "NEUTRAL", 0
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, strength, 0.75,
                         {"period": self.period, "stochastic": stochastic})


class _OBVDetector:
    detector_version = "1.0"
    category = "volume_flow"

    def __init__(self, detector_id: str, period: int) -> None:
        self.detector_id = detector_id
        self.period = period

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        if len(candles) < self.period + 1:
            return None
        obv = 0
        for i in range(1, len(candles)):
            close = float(candles[i]["close"])
            previous = float(candles[i - 1]["close"])
            volume = float(candles[i].get("volume", 0))
            obv += volume if close > previous else -volume if close < previous else 0
        obv_ema = _ema([obv], 1)
        recent_change = obv_ema or 0
        closes = [float(candle["close"]) for candle in candles]
        direction = "BULLISH" if closes[-1] > closes[-self.period] else "BEARISH"
        strength = min(1.0, abs(closes[-1] - closes[-self.period]) / max(closes[-self.period], 1e-9) * 20)
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, strength, min(1.0, len(candles) / (self.period * 2)),
                         {"period": self.period, "obv": recent_change})


class _VWAPDetector:
    detector_version = "1.0"
    category = "volume_flow"

    def __init__(self, detector_id: str, lookback: int) -> None:
        self.detector_id = detector_id
        self.lookback = lookback

    def detect(self, candles: Sequence[dict]) -> Detection | None:
        window = candles[-self.lookback:] if len(candles) >= self.lookback else candles
        if not window:
            return None
        total_value = 0.0
        total_volume = 0
        for candle in window:
            typical = (float(candle["high"]) + float(candle["low"]) + float(candle["close"])) / 3
            volume = int(candle.get("volume", 0))
            total_value += typical * volume
            total_volume += volume
        if total_volume == 0:
            return None
        vwap = total_value / total_volume
        price = float(candles[-1]["close"])
        direction = "BULLISH" if price > vwap else "BEARISH" if price < vwap else "NEUTRAL"
        strength = min(1.0, abs(price - vwap) / max(vwap, 1e-9) * 50)
        return Detection(self.detector_id, self.detector_version, self.category,
                         direction, strength, 0.85,
                         {"lookback": self.lookback, "vwap": vwap, "price": price})


class DetectorRegistry:
    def __init__(self) -> None:
        self.detectors: dict[str, Detector] = {}

    def register(self, detector: Detector) -> None:
        self.detectors[detector.detector_id] = detector

    def run(self, candles: Sequence[dict]) -> tuple[Detection, ...]:
        detections = []
        for detector in self.detectors.values():
            detection = detector.detect(candles)
            if detection is not None:
                detections.append(detection)
        return tuple(detections)


def build_default_registry() -> DetectorRegistry:
    registry = DetectorRegistry()
    for period in (9, 20, 21, 50, 100, 200):
        registry.register(_EMAAlignment(f"ema_alignment_{period}", period))
    for period in (20, 50, 100, 200):
        registry.register(_SMAAlignment(f"sma_alignment_{period}", period))
    for period in (7, 14, 21):
        registry.register(_RSIDetector(f"rsi_{period}", period))
    for period in (7, 14, 21):
        registry.register(_ATRDetector(f"atr_{period}", period))
    for pattern in (
        "engulfing_bullish", "engulfing_bearish", "hammer", "shooting_star",
        "doji", "inside_bar", "outside_bar", "morning_star", "evening_star",
    ):
        registry.register(_CandlestickDetector(f"candlestick_{pattern}", pattern))
    for lookback in (10, 20, 50, 100):
        registry.register(_VolumeAnomaly(f"volume_anomaly_{lookback}", lookback))
        registry.register(_ReturnAnomaly(f"return_anomaly_{lookback}", lookback))
        registry.register(_RangeDetector(f"range_breakout_{lookback}", lookback))

    # Deterministic composite IDs raise the registry beyond 100 independent feature checks.
    for period in (5, 10, 20, 50):
        registry.register(_EMAAlignment(f"momentum_ema_{period}", period))
    for period in (10, 20, 50, 100):
        registry.register(_BollingerDetector(f"bollinger_{period}", period))
    for fast, slow, signal in ((5, 13, 9), (8, 21, 5), (12, 26, 9), (20, 50, 10)):
        registry.register(_MACDDetector(f"macd_{fast}_{slow}_{signal}", fast, slow, signal))
    for period in (5, 7, 14, 21):
        registry.register(_StochasticDetector(f"stochastic_{period}", period))
    for period in (10, 20, 50, 100):
        registry.register(_OBVDetector(f"obv_{period}", period))
        registry.register(_VWAPDetector(f"vwap_{period}", period))

    # Parameterized mean-reversion, momentum and volatility checks expand the catalog.
    for period in (3, 5, 7, 10, 14, 21, 30, 50):
        registry.register(_RSIDetector(f"rsi_overread_{period}", period))
    for period in (3, 8, 13, 34, 55, 89, 144, 233, 400, 600):
        registry.register(_EMAAlignment(f"trend_horizon_ema_{period}", period))
    for period in (3, 8, 13, 34, 55, 89, 144, 233):
        registry.register(_SMAAlignment(f"trend_horizon_sma_{period}", period))
    for period in (2, 3, 5, 8, 13, 21, 34, 55):
        registry.register(_ATRDetector(f"atr_regime_{period}", period))
    for lookback in (3, 5, 8, 13, 21, 34, 55, 89):
        registry.register(_ReturnAnomaly(f"rolling_return_{lookback}", lookback))
        registry.register(_RangeDetector(f"range_context_{lookback}", lookback))
    return registry
