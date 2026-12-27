
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

INDICES = {
    "NIFTY": "Nifty 50",
    "BANKNIFTY": "Nifty Bank"
}


def calculate_ema(values, period):
    if len(values) < period:
        return None

    multiplier = 2 / (period + 1)

    ema = sum(values[:period]) / period

    for value in values[period:]:
        ema = (value * multiplier) + (ema * (1 - multiplier))

    return ema


def calculate_rsi(values, period=14):
    if len(values) <= period:
        return None

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calculate_session_vwap(candles):
    latest_date = datetime.fromtimestamp(
        candles[-1][0] / 1000,
        timezone.utc
    ).astimezone(IST).date()

    session_candles = []

    for candle in candles:
        candle_date = datetime.fromtimestamp(
            candle[0] / 1000,
            timezone.utc
        ).astimezone(IST).date()

        if candle_date == latest_date:
            session_candles.append(candle)

    total_value = 0
    total_volume = 0

    for candle in session_candles:
        _, open_price, high, low, close, volume = candle[:6]

        typical_price = (high + low + close) / 3

        total_value += typical_price * volume
        total_volume += volume

    if total_volume == 0:
        return None

    return total_value / total_volume / 100


def determine_market_bias(latest_price, ema20, ema50, rsi, vwap):
    if any(value is None for value in (ema20, ema50, rsi, vwap)):
        return "NEUTRAL / MIXED"

    if ema20 > ema50 and latest_price > vwap and rsi > 50:
        return "BULLISH"
    if ema20 < ema50 and latest_price < vwap and rsi < 50:
        return "BEARISH"
    return "NEUTRAL / MIXED"


def analyse_market(api, index_name, company_name):
    print("\n" + "=" * 55)
    print(f"TECHNICAL ANALYSIS: {index_name}")
    print("=" * 55)

    instruments = api.get_instruments()

    matches = [
        item for item in instruments
        if item.get("company_name") == company_name
    ]

    if not matches:
        print("Instrument not found.")
        return

    instrument_id = int(matches[0]["id"])

    now = datetime.now(timezone.utc)

    from_ms = int(
        (now - timedelta(days=30)).timestamp() * 1000
    )

    to_ms = int(now.timestamp() * 1000)

    print("Downloading 5-minute historical candles...")

    candles = api.get_candle_history(
        instrument_id,
        "5m",
        from_ms,
        to_ms
    )

    if not candles:
        print("No historical candles available.")
        return

    # Convert paise into rupees
    closes = [candle[4] / 100 for candle in candles]
    highs = [candle[2] / 100 for candle in candles]
    lows = [candle[3] / 100 for candle in candles]

    latest_price = closes[-1]

    ema20 = calculate_ema(closes, 20)
    ema50 = calculate_ema(closes, 50)
    rsi = calculate_rsi(closes, 14)
    vwap = calculate_session_vwap(candles)

    recent_high = max(highs[-50:])
    recent_low = min(lows[-50:])

    latest_time = datetime.fromtimestamp(
        candles[-1][0] / 1000,
        timezone.utc
    ).astimezone(IST)

    print("\n--- MARKET DATA ---")
    print("Instrument ID:", instrument_id)
    print("Candles collected:", len(candles))
    print("Latest candle:", latest_time.strftime("%d-%m-%Y %H:%M"))
    print(f"Latest price: ₹{latest_price:.2f}")

    print("\n--- TECHNICAL INDICATORS ---")

    print(f"EMA 20: ₹{ema20:.2f}" if ema20 is not None else "EMA 20: N/A")
    print(f"EMA 50: ₹{ema50:.2f}" if ema50 is not None else "EMA 50: N/A")
    print(f"RSI 14: {rsi:.2f}" if rsi is not None else "RSI 14: N/A")
    print(f"Session VWAP: ₹{vwap:.2f}" if vwap is not None else "Session VWAP: N/A")

    print("\n--- SUPPORT & RESISTANCE ---")
    print(f"Recent 50-candle resistance: ₹{recent_high:.2f}")
    print(f"Recent 50-candle support: ₹{recent_low:.2f}")

    print("\n--- MARKET BIAS ---")

    if ema20 is None or ema50 is None or rsi is None:
        print("Insufficient historical data.")
        return

    bias = determine_market_bias(latest_price, ema20, ema50, rsi, vwap)
    print("Market bias:", bias)
    if vwap is None:
        print("VWAP unavailable; market bias is not confirmed.")


def main():
    from broker.sahi_auth import connect_sahi

    api = connect_sahi()

    if api is None:
        return

    for index_name, company_name in INDICES.items():
        try:
            analyse_market(api, index_name, company_name)

        except Exception as error:
            print(f"\nError analysing {index_name}:")
            print(type(error).__name__, str(error))


if __name__ == "__main__":
    main()
