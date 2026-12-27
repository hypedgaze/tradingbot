
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from broker.sahi_auth import connect_sahi

IST = ZoneInfo("Asia/Kolkata")

INDICES = {
    "NIFTY": "Nifty 50",
    "BANKNIFTY": "Nifty Bank"
}

TIMEFRAME = "15m"
LOOKBACK_DAYS = 10
RSI_PERIOD = 14


# -----------------------------
# TECHNICAL INDICATORS
# -----------------------------

def calculate_ema(values, period):
    if len(values) < period:
        return None

    current = sum(values[:period]) / period
    multiplier = 2 / (period + 1)

    for value in values[period:]:
        current = (
            value * multiplier
            + current * (1 - multiplier)
        )

    return current


def calculate_ema_series(values, period):
    result = [None] * len(values)

    if len(values) < period:
        return result

    current = sum(values[:period]) / period
    result[period - 1] = current

    multiplier = 2 / (period + 1)

    for i in range(period, len(values)):
        current = (
            values[i] * multiplier
            + current * (1 - multiplier)
        )
        result[i] = current

    return result


def calculate_rsi_series(values, period=14):
    result = [None] * len(values)

    if len(values) <= period:
        return result

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def rsi_value(gain, loss):
        if loss == 0:
            return 100.0 if gain > 0 else 50.0

        rs = gain / loss
        return 100 - (100 / (1 + rs))

    result[period] = rsi_value(avg_gain, avg_loss)

    for i in range(period + 1, len(values)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i - 1]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i - 1]
        ) / period

        result[i] = rsi_value(avg_gain, avg_loss)

    return result


# -----------------------------
# INSTRUMENT LOOKUP
# -----------------------------

def find_instrument(instruments, company_name):
    for instrument in instruments:
        if instrument.get("company_name") == company_name:
            return instrument

    return None


# -----------------------------
# EMA CROSSOVER ANALYSIS
# -----------------------------

def analyse_ema(candles):
    closes = [candle[4] / 100 for candle in candles]

    ema9 = calculate_ema_series(closes, 9)
    ema21 = calculate_ema_series(closes, 21)
    rsi_values = calculate_rsi_series(closes, RSI_PERIOD)

    trading_dates = sorted({
        datetime.fromtimestamp(
            candle[0] / 1000,
            timezone.utc
        ).astimezone(IST).date()
        for candle in candles
    })

    selected_dates = set(trading_dates[-3:])

    events = []

    for i in range(1, len(candles)):
        timestamp = datetime.fromtimestamp(
            candles[i][0] / 1000,
            timezone.utc
        ).astimezone(IST)

        if timestamp.date() not in selected_dates:
            continue

        if any(x is None for x in [
            ema9[i], ema21[i],
            ema9[i-1], ema21[i-1],
            rsi_values[i]
        ]):
            continue

        if rsi_values[i] <= 45:
            continue

        previous_close = closes[i - 1]
        current_close = closes[i]

        for period, ema_values in [
            (9, ema9),
            (21, ema21)
        ]:
            crossed_above = (
                previous_close <= ema_values[i - 1]
                and current_close > ema_values[i]
            )

            crossed_below = (
                previous_close >= ema_values[i - 1]
                and current_close < ema_values[i]
            )

            if crossed_above or crossed_below:
                events.append({
                    "time": timestamp,
                    "ema": period,
                    "direction": (
                        "ABOVE" if crossed_above else "BELOW"
                    ),
                    "price": current_close,
                    "rsi": rsi_values[i]
                })

    return {
        "price": closes[-1],
        "ema9": ema9[-1],
        "ema21": ema21[-1],
        "rsi": rsi_values[-1],
        "events": events,
        "dates": trading_dates[-3:]
    }


# -----------------------------
# OPTIONS OI ANALYSIS
# -----------------------------

def analyse_oi(api, instrument_id, chain=None, expiry=None):
    if chain is None:
        expiries = api.get_option_expiries(
            instrument_id
        ).get("expiries", [])

        if not expiries:
            return None

        expiry = expiries[0]
        chain = api.get_option_chain(
            instrument_id,
            expiry
        )

    strikes = chain.get("strikes", [])

    call_oi = 0
    put_oi = 0

    calls = []
    puts = []

    for row in strikes:
        strike = row.get("strike")

        if strike is None:
            continue

        strike = strike / 100

        ce = row.get("ce")
        pe = row.get("pe")

        if ce:
            oi = int(ce.get("open_interest") or 0)
            call_oi += oi
            calls.append({
                "strike": strike,
                "oi": oi
            })

        if pe:
            oi = int(pe.get("open_interest") or 0)
            put_oi += oi
            puts.append({
                "strike": strike,
                "oi": oi
            })

    if not calls or not puts:
        return None

    pcr = put_oi / call_oi if call_oi else None

    call_wall = max(calls, key=lambda x: x["oi"])
    put_wall = max(puts, key=lambda x: x["oi"])

    return {
        "expiry": expiry or chain.get("expiry"),
        "call_oi": call_oi,
        "put_oi": put_oi,
        "pcr": pcr,
        "call_wall": call_wall,
        "put_wall": put_wall
    }


# -----------------------------
# COMBINED MARKET SCORING
# -----------------------------

def calculate_market_score(technical, oi):
    score = 0
    reasons = []

    price = technical["price"]
    ema9 = technical["ema9"]
    ema21 = technical["ema21"]
    rsi = technical["rsi"]

    if ema9 is None or ema21 is None or rsi is None:
        return 0, ["Insufficient technical data"]

    # EMA structure
    if ema9 > ema21:
        score += 1
        reasons.append("9 EMA above 21 EMA: bullish")
    elif ema9 < ema21:
        score -= 1
        reasons.append("9 EMA below 21 EMA: bearish")

    # Price relative to EMA21
    if price > ema21:
        score += 1
        reasons.append("Price above EMA21")
    elif price < ema21:
        score -= 1
        reasons.append("Price below EMA21")

    # RSI momentum
    if rsi >= 55:
        score += 1
        reasons.append("Strong RSI momentum")
    elif rsi <= 45:
        score -= 1
        reasons.append("Weak RSI momentum")
    else:
        reasons.append("RSI in neutral zone")

    # Options positioning
    if oi and oi["pcr"] is not None:
        if oi["pcr"] >= 1.2:
            score += 1
            reasons.append("PCR indicates relatively higher Put OI")
        elif oi["pcr"] <= 0.8:
            score -= 1
            reasons.append("PCR indicates relatively higher Call OI")
        else:
            reasons.append("PCR relatively balanced")

        if (
            oi.get("put_wall")
            and oi.get("call_wall")
            and oi["put_wall"].get("strike") is not None
            and oi["call_wall"].get("strike") is not None
            and oi["put_wall"]["strike"] <= price
            and oi["call_wall"]["strike"] >= price
        ):
            reasons.append(
                "Largest Put OI below spot and Call OI above spot"
            )

    return score, reasons


def get_market_bias(score, rsi):
    if score >= 3 and rsi > 45:
        return "BULLISH"

    if score <= -3:
        return "BEARISH"

    return "NEUTRAL / MIXED"


# -----------------------------
# PRINT REPORT
# -----------------------------

def print_report(name, technical, oi):
    print("\n" + "=" * 75)
    print(f"{name} MARKET INTELLIGENCE REPORT")
    print("=" * 75)

    print("\nTECHNICAL ANALYSIS")
    print("-" * 45)

    print(f"Price: ₹{technical['price']:.2f}")
    print(f"EMA 9: ₹{technical['ema9']:.2f}")
    print(f"EMA 21: ₹{technical['ema21']:.2f}")
    print(f"RSI 14: {technical['rsi']:.2f}")

    print("\nLAST THREE TRADING DAYS")
    print("-" * 45)

    print("Dates:", ", ".join(
        str(d) for d in technical["dates"]
    ))

    events = technical["events"]

    for period in (9, 21):
        selected = [
            event for event in events
            if event["ema"] == period
        ]

        print(f"\nEMA {period} qualifying crosses: {len(selected)}")

        for event in selected:
            print(
                f"{event['time'].strftime('%d-%m %H:%M')} | "
                f"{event['direction']} | "
                f"Price ₹{event['price']:.2f} | "
                f"RSI {event['rsi']:.2f}"
            )

    print("\nOPTIONS ANALYSIS")
    print("-" * 45)

    if oi:
        print("Expiry:", oi["expiry"])
        print(f"Total Call OI: {oi['call_oi']:,}")
        print(f"Total Put OI: {oi['put_oi']:,}")

        if oi["pcr"] is not None:
            print(f"PCR: {oi['pcr']:.3f}")

        print(
            f"Highest Call OI: {oi['call_wall']['strike']:.0f} "
            f"({oi['call_wall']['oi']:,})"
        )

        print(
            f"Highest Put OI: {oi['put_wall']['strike']:.0f} "
            f"({oi['put_wall']['oi']:,})"
        )
    else:
        print("Options data unavailable.")

    score, reasons = calculate_market_score(
        technical, oi
    )

    bias = get_market_bias(score, technical["rsi"])

    print("\nCOMBINED MARKET INTELLIGENCE")
    print("-" * 45)

    print(f"Market score: {score:+d} / 4")
    print("Market bias:", bias)

    for reason in reasons:
        print(" •", reason)

    print("\nRSI FILTER:", (
        "PASSED" if technical["rsi"] > 45 else "FAILED"
    ))

    print("\n" + "=" * 75)


# -----------------------------
# MAIN ENGINE
# -----------------------------

def main():
    print("\nSTARTING MARKET INTELLIGENCE ENGINE")

    api = connect_sahi()

    if api is None:
        return

    instruments = api.get_instruments()

    now = datetime.now(timezone.utc)

    from_ms = int(
        (now - timedelta(days=LOOKBACK_DAYS)).timestamp() * 1000
    )

    to_ms = int(now.timestamp() * 1000)

    for name, company_name in INDICES.items():
        try:
            print(f"\nFetching {name} data...")

            instrument = find_instrument(
                instruments, company_name
            )

            if not instrument:
                print("Instrument not found.")
                continue

            instrument_id = int(instrument["id"])

            candles = api.get_candle_history(
                instrument_id,
                TIMEFRAME,
                from_ms,
                to_ms
            )

            if len(candles) < 60:
                print("Insufficient candle history:", len(candles))
                continue

            candles = sorted(candles, key=lambda x: x[0])

            technical = analyse_ema(candles)

            oi = analyse_oi(api, instrument_id)

            print_report(name, technical, oi)

        except Exception as error:
            print(f"\n{name} ERROR")
            print(type(error).__name__, str(error))


if __name__ == "__main__":
    main()
