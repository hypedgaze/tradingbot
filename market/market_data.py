
from broker.sahi_auth import connect_sahi
from sahiapi import SahiAPI


def get_index_instrument(api, index_name):
    instruments = api.get_instruments()

    matches = [
        item for item in instruments
        if item.get("company_name") == index_name
    ]

    if not matches:
        print(f"{index_name} not found!")
        return None

    return matches[0]


def get_quote(api, instrument):
    instrument_id = instrument["id"]

    response = api.get_quotes(instrument_id)
    quote = response["data"].get(str(instrument_id))

    if not quote:
        print("Quote unavailable.")
        return

    print(f"\n{instrument.get('company_name')}")
    print("-" * 35)

    for field in ["last_trade_price", "open", "high", "low", "close"]:
        value = quote.get(field)

        if value is not None:
            print(f"{field}: {value / 100:.2f}")

    print("Instrument ID:", instrument_id)


def main():
    api = connect_sahi()

    if api is None:
        return

    print("\nDownloading instrument master...")

    nifty = get_index_instrument(api, "Nifty 50")
    banknifty = get_index_instrument(api, "Nifty Bank")

    if nifty:
        get_quote(api, nifty)

    if banknifty:
        get_quote(api, banknifty)


if __name__ == "__main__":
    main()
