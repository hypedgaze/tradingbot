
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from broker.sahi_auth import connect_sahi

IST = ZoneInfo("Asia/Kolkata")

INDICES = {
    "NIFTY": "Nifty 50",
    "BANKNIFTY": "Nifty Bank"
}


def ema(values, period):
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


def rsi(values, period=14):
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

    def get_value(gain, loss):
        if loss == 0:
            return 100.0 if gain > 0 else 50.0

        rs = gain / loss
        return 100 - (100 / (1 + rs))

    result[period] = get_value(avg_gain, avg_loss)

    for i in range(period + 1, len(values)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i - 1]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i - 1]
        ) / period

        result[i] = get_value(avg_gain, avg_loss)

    return result


def scan_index(api, name, company_name):
    print("\n" + "=" * 75)
    print(f"{name} | 15-MINUTE EMA CROSS SCANNER")
    print("=" * 75)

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
    start = now - timedelta(days=7)

    candles = api.get_candle_history(
        instrument_id,
        "15m",
        int(start.timestamp() * 1000),
        int(now.timestamp() * 1000)
    )

    if not candles:
        print("No historical data returned.")
        return

    # Sort oldest to newest
    candles = sorted(candles, key=lambda x: x[0])

    closes = [c[4] / 100 for c in candles]

    ema9 = ema(closes, 9)
    ema21 = ema(closes, 21)
    rsi14 = rsi(closes, 14)

    # Use the latest three distinct trading dates
    trading_dates = sorted({
        datetime.fromtimestamp(
            c[0] / 1000, timezone.utc
        ).astimezone(IST).date()
        for c in candles
    })

    selected_dates = set(trading_dates[-3:])

    print("Instrument ID:", instrument_id)
    print("Trading dates:", sorted(selected_dates))
    print("Candles received:", len(candles))

    events = []

    for i in range(1, len(candles)):
        candle_date = datetime.fromtimestamp(
            candles[i][0] / 1000, timezone.utc
        ).astimezone(IST).date()

        if candle_date not in selected_dates:
            continue

        if None in (ema9[i], ema21[i], rsi14[i],
                    ema9[i-1], ema21[i-1]):
            continue

        if rsi14[i] <= 45:
            continue

        price_now = closes[i]
        price_prev = closes[i - 1]

        for period, ema_values in (
            (9, ema9),
            (21, ema21)
        ):
            crossed_up = (
                price_prev <= ema_values[i - 1]
                and price_now > ema_values[i]
            )

            crossed_down = (
                price_prev >= ema_values[i - 1]
                and price_now < ema_values[i]
            )

            if crossed_up or crossed_down:
                direction = "CROSSED ABOVE" if crossed_up else "CROSSED BELOW"

                timestamp = datetime.fromtimestamp(
                    candles[i][0] / 1000,
                    timezone.utc
                ).astimezone(IST)

                events.append({
                    "date": timestamp.strftime("%d-%m-%Y"),
                    "time": timestamp.strftime("%H:%M"),
                    "ema": period,
                    "direction": direction,
                    "price": price_now,
                    "ema_value": ema_values[i],
                    "rsi": rsi14[i]
                })

    print("\nQUALIFYING CROSSOVERS (RSI > 45)")
    print("-" * 75)

    if not events:
        print("No qualifying crossovers found.")
    else:
        print(
            f"{'DATE':<13} {'TIME':<7} {'EMA':<6} "
            f"{'DIRECTION':<15} {'PRICE':<12} {'RSI':<8}"
        )

        for event in events:
            print(
                f"{event['date']:<13} "
                f"{event['time']:<7} "
                f"{event['ema']:<6} "
                f"{event['direction']:<15} "
                f"{event['price']:<12.2f} "
                f"{event['rsi']:<8.2f}"
            )

    print("\nTOTAL QUALIFYING EVENTS:", len(events))
    print("9 EMA EVENTS:", sum(e["ema"] == 9 for e in events))
    print("21 EMA EVENTS:", sum(e["ema"] == 21 for e in events))


def main():
    api = connect_sahi()

    if api is None:
        return

    for name, company in INDICES.items():
        try:
            scan_index(api, name, company)
        except Exception as error:
            print(f"\n{name} ERROR:")
            print(type(error).__name__, str(error))


if __name__ == "__main__":
    main()
