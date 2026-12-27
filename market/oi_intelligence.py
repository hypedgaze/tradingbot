
from broker.sahi_auth import connect_sahi

INDICES = {
    "NIFTY": "Nifty 50",
    "BANKNIFTY": "Nifty Bank"
}


def safe_int(value):
    return int(value) if value is not None else 0


def get_oi_data(leg):
    if not leg:
        return None

    current_oi = safe_int(leg.get("open_interest"))
    previous_oi = safe_int(leg.get("prev_open_interest"))

    return {
        "oi": current_oi,
        "previous_oi": previous_oi,
        "change": current_oi - previous_oi,
        "volume": safe_int(leg.get("volume_today")),
        "ltp": safe_int(leg.get("last_trade_price")) / 100
    }


def analyse_index(api, index_name, company_name, instruments):
    print("\n" + "=" * 80)
    print(f"{index_name} - OPEN INTEREST INTELLIGENCE")
    print("=" * 80)

    matches = [
        item for item in instruments
        if item.get("company_name") == company_name
    ]

    if not matches:
        print("Index not found.")
        return

    instrument_id = int(matches[0]["id"])

    expiry_response = api.get_option_expiries(instrument_id)
    expiries = expiry_response.get("expiries", [])

    if not expiries:
        print("No option expiries available.")
        return

    expiry = expiries[0]

    print("Instrument ID:", instrument_id)
    print("Expiry:", expiry)

    chain = api.get_option_chain(instrument_id, expiry)

    underlying = chain.get("last_price")

    if underlying is None:
        print("Underlying price unavailable.")
        return

    underlying = underlying / 100
    strikes = chain.get("strikes", [])

    if not strikes:
        print("No option-chain data.")
        return

    call_total = 0
    put_total = 0

    call_change_total = 0
    put_change_total = 0

    call_data = []
    put_data = []

    for row in strikes:
        strike = row["strike"] / 100

        ce = get_oi_data(row.get("ce"))
        pe = get_oi_data(row.get("pe"))

        if ce:
            call_total += ce["oi"]
            call_change_total += ce["change"]

            call_data.append({
                "strike": strike,
                **ce
            })

        if pe:
            put_total += pe["oi"]
            put_change_total += pe["change"]

            put_data.append({
                "strike": strike,
                **pe
            })

    pcr = put_total / call_total if call_total else None

    print(f"\nUnderlying price: ₹{underlying:,.2f}")

    print("\n--- TOTAL OPEN INTEREST ---")
    print(f"Total CALL OI: {call_total:,}")
    print(f"Total PUT OI:  {put_total:,}")

    print("\n--- CHANGE IN OI VS PREVIOUS SESSION ---")
    print(f"CALL OI change: {call_change_total:+,}")
    print(f"PUT OI change:  {put_change_total:+,}")

    print("\n--- PUT CALL RATIO ---")

    if pcr is not None:
        print(f"PCR: {pcr:.3f}")
    else:
        print("PCR unavailable.")

    if call_data:
        call_wall = max(call_data, key=lambda x: x["oi"])
        print(
            f"\nHighest CALL OI (potential resistance): "
            f"{call_wall['strike']:,.0f}"
            f" | OI: {call_wall['oi']:,}"
        )

    if put_data:
        put_wall = max(put_data, key=lambda x: x["oi"])
        print(
            f"Highest PUT OI (potential support): "
            f"{put_wall['strike']:,.0f}"
            f" | OI: {put_wall['oi']:,}"
        )

    print("\n--- TOP 5 CALL OI STRIKES ---")

    for item in sorted(
        call_data,
        key=lambda x: x["oi"],
        reverse=True
    )[:5]:
        print(
            f"CE {item['strike']:,.0f} | "
            f"OI: {item['oi']:,} | "
            f"Change: {item['change']:+,} | "
            f"Volume: {item['volume']:,}"
        )

    print("\n--- TOP 5 PUT OI STRIKES ---")

    for item in sorted(
        put_data,
        key=lambda x: x["oi"],
        reverse=True
    )[:5]:
        print(
            f"PE {item['strike']:,.0f} | "
            f"OI: {item['oi']:,} | "
            f"Change: {item['change']:+,} | "
            f"Volume: {item['volume']:,}"
        )

    print("\n--- BASIC OI INTERPRETATION ---")

    if pcr is None:
        print("Insufficient OI data.")
    elif pcr > 1.2:
        print("Higher PUT OI relative to CALL OI.")
        print("Potentially bullish positioning; verify price action.")
    elif pcr < 0.8:
        print("Higher CALL OI relative to PUT OI.")
        print("Potentially bearish positioning; verify price action.")
    else:
        print("PCR is relatively balanced.")

    print("\nNote: OI changes are compared with previous-session OI.")
    print("They are not intraday OI changes.")


def main():
    api = connect_sahi()

    if api is None:
        return

    print("\nLoading instrument master...")
    instruments = api.get_instruments()

    for name, company in INDICES.items():
        try:
            analyse_index(api, name, company, instruments)

        except Exception as error:
            print(f"\n{name} analysis failed:")
            print(type(error).__name__, str(error))


if __name__ == "__main__":
    main()
