
from broker.sahi_auth import connect_sahi


INDICES = {
    "NIFTY": "Nifty 50",
    "BANKNIFTY": "Nifty Bank"
}


def get_instrument_id(api, company_name):
    instruments = api.get_instruments()

    for instrument in instruments:
        if instrument.get("company_name") == company_name:
            return instrument["id"]

    return None


def print_option_leg(label, leg):
    if not leg:
        print(f"  {label}: No data")
        return

    price = leg.get("last_trade_price")
    oi = leg.get("open_interest")
    volume = leg.get("volume_today")
    iv = leg.get("implied_volatility")
    greeks = leg.get("greeks") or {}

    price = price / 100 if price is not None else None

    print(
        f"  {label} | "
        f"LTP: {price if price is not None else 'N/A'} | "
        f"OI: {oi if oi is not None else 'N/A'} | "
        f"Volume: {volume if volume is not None else 'N/A'} | "
        f"IV: {iv if iv is not None else 'N/A'}"
    )

    if greeks:
        print(
            f"      Delta: {greeks.get('delta')} | "
            f"Gamma: {greeks.get('gamma')} | "
            f"Theta: {greeks.get('theta')} | "
            f"Vega: {greeks.get('vega')}"
        )


def collect_option_chain(api, index_name, company_name):
    print("\n" + "=" * 60)
    print(f"OPTIONS CHAIN: {index_name}")
    print("=" * 60)

    instrument_id = get_instrument_id(api, company_name)

    if instrument_id is None:
        print("Index instrument not found.")
        return

    expiry_response = api.get_option_expiries(instrument_id)
    expiries = expiry_response.get("expiries", [])

    if not expiries:
        print("No option expiries available.")
        return

    expiry = expiries[0]

    print("Instrument ID:", instrument_id)
    print("Available expiries:", expiries[:5])
    print("Selected expiry:", expiry)

    chain = api.get_option_chain(instrument_id, expiry)

    last_price = chain.get("last_price")

    if last_price is None:
        print("Underlying price unavailable.")
        return

    underlying_price = last_price / 100

    print(f"Underlying price: {underlying_price:.2f}")

    strikes = chain.get("strikes", [])

    if not strikes:
        print("Option chain is empty.")
        return

    # Find the five strikes closest to ATM
    atm_strikes = sorted(
        strikes,
        key=lambda row: abs(row["strike"] - last_price)
    )[:5]

    print("\n--- FIVE STRIKES CLOSEST TO ATM ---")

    for row in sorted(atm_strikes, key=lambda item: item["strike"]):
        strike = row["strike"] / 100

        print(f"\nSTRIKE: {strike:.2f}")

        print_option_leg("CALL CE", row.get("ce"))
        print_option_leg("PUT PE", row.get("pe"))


def main():
    api = connect_sahi()

    if api is None:
        return

    for index_name, company_name in INDICES.items():
        try:
            collect_option_chain(api, index_name, company_name)

        except Exception as error:
            print(f"\nError collecting {index_name} chain:")
            print(type(error).__name__, str(error))


if __name__ == "__main__":
    main()
