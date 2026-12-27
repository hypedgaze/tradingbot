
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from broker.sahi_auth import connect_sahi


# -----------------------------
# CONFIGURATION
# -----------------------------

INTERVAL_SECONDS = 300  # 5 minutes

INDICES = {
    "NIFTY": "Nifty 50",
    "BANKNIFTY": "Nifty Bank"
}

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "database" / "market_data.db"


# -----------------------------
# DATABASE
# -----------------------------

def initialize_database():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(DB_PATH)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS option_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            captured_at INTEGER NOT NULL,
            index_name TEXT NOT NULL,
            expiry TEXT NOT NULL,
            underlying REAL,
            strike REAL NOT NULL,
            option_type TEXT NOT NULL,
            oi INTEGER,
            volume INTEGER,
            ltp REAL,
            iv REAL
        )
    """)

    connection.execute("""
        CREATE INDEX IF NOT EXISTS idx_option_history
        ON option_snapshots (
            index_name,
            expiry,
            captured_at,
            strike,
            option_type
        )
    """)

    connection.commit()
    connection.close()

    print("Database initialized:", DB_PATH)


def get_previous_snapshot(connection, index_name, expiry):
    previous_time = connection.execute("""
        SELECT MAX(captured_at)
        FROM option_snapshots
        WHERE index_name = ? AND expiry = ?
    """, (index_name, str(expiry))).fetchone()[0]

    if previous_time is None:
        return None

    rows = connection.execute("""
        SELECT strike, option_type, oi
        FROM option_snapshots
        WHERE index_name = ?
        AND expiry = ?
        AND captured_at = ?
    """, (index_name, str(expiry), previous_time)).fetchall()

    return {
        (row[0], row[1]): row[2]
        for row in rows
    }


# -----------------------------
# INSTRUMENT LOOKUP
# -----------------------------

def find_instrument(instruments, company_name):
    for instrument in instruments:
        if instrument.get("company_name") == company_name:
            return instrument

    return None


# -----------------------------
# SNAPSHOT COLLECTION
# -----------------------------

def collect_snapshot(api, connection, index_name, company_name, instruments):
    instrument = find_instrument(instruments, company_name)

    if not instrument:
        print(f"{index_name}: Instrument not found.")
        return

    instrument_id = int(instrument["id"])

    expiry_response = api.get_option_expiries(instrument_id)
    expiries = expiry_response.get("expiries", [])

    if not expiries:
        print(f"{index_name}: No expiries available.")
        return

    expiry = str(expiries[0])

    chain = api.get_option_chain(instrument_id, expiry)

    underlying = chain.get("last_price")

    if underlying is None:
        print(f"{index_name}: Underlying price unavailable.")
        return

    underlying = underlying / 100

    strikes = chain.get("strikes", [])

    if not strikes:
        print(f"{index_name}: Empty option chain.")
        return

    captured_at = int(time.time())

    previous = get_previous_snapshot(
        connection, index_name, expiry
    )

    snapshot_rows = []

    call_total = 0
    put_total = 0

    changes = []

    for row in strikes:
        strike_raw = row.get("strike")

        if strike_raw is None:
            continue

        strike = strike_raw / 100

        for option_type, leg_key in [
            ("CE", "ce"),
            ("PE", "pe")
        ]:
            leg = row.get(leg_key)

            if not leg:
                continue

            oi = int(leg.get("open_interest") or 0)
            volume = int(leg.get("volume_today") or 0)

            ltp_raw = leg.get("last_trade_price")
            iv = leg.get("implied_volatility")

            ltp = (
                ltp_raw / 100
                if ltp_raw is not None
                else None
            )

            if option_type == "CE":
                call_total += oi
            else:
                put_total += oi

            snapshot_rows.append((
                captured_at,
                index_name,
                expiry,
                underlying,
                strike,
                option_type,
                oi,
                volume,
                ltp,
                iv
            ))

            previous_oi = (
                previous.get((strike, option_type))
                if previous is not None
                else None
            )

            if previous_oi is not None:
                changes.append({
                    "strike": strike,
                    "type": option_type,
                    "oi": oi,
                    "change": oi - previous_oi
                })

    connection.executemany("""
        INSERT INTO option_snapshots (
            captured_at,
            index_name,
            expiry,
            underlying,
            strike,
            option_type,
            oi,
            volume,
            ltp,
            iv
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, snapshot_rows)

    connection.commit()

    pcr = put_total / call_total if call_total else None

    timestamp = datetime.fromtimestamp(
        captured_at,
        timezone.utc
    ).astimezone().strftime("%H:%M:%S")

    print("\n" + "=" * 70)
    print(f"{index_name} | {timestamp}")
    print("=" * 70)

    print(f"Expiry: {expiry}")
    print(f"Underlying: ₹{underlying:,.2f}")
    print(f"Call OI: {call_total:,}")
    print(f"Put OI: {put_total:,}")

    if pcr is not None:
        print(f"PCR: {pcr:.3f}")

    print(f"Option records saved: {len(snapshot_rows)}")

    if previous is None:
        print("\nFirst snapshot saved. OI changes available next cycle.")
        return

    print("\n--- TOP OI INCREASES ---")

    increases = sorted(
        [item for item in changes if item["change"] > 0],
        key=lambda x: x["change"],
        reverse=True
    )[:5]

    if not increases:
        print("No OI increases.")
    else:
        for item in increases:
            print(
                f"{item['type']} {item['strike']:.0f} | "
                f"OI: {item['oi']:,} | "
                f"Change: +{item['change']:,}"
            )

    print("\n--- TOP OI DECREASES ---")

    decreases = sorted(
        [item for item in changes if item["change"] < 0],
        key=lambda x: x["change"]
    )[:5]

    if not decreases:
        print("No OI decreases.")
    else:
        for item in decreases:
            print(
                f"{item['type']} {item['strike']:.0f} | "
                f"OI: {item['oi']:,} | "
                f"Change: {item['change']:,}"
            )


# -----------------------------
# MAIN TRACKER
# -----------------------------

def main():
    initialize_database()

    print("\nStarting Intraday OI Tracker")
    print("Collection interval: 5 minutes")
    print("Press CTRL+C to stop.")

    api = connect_sahi()

    if api is None:
        return

    print("\nLoading instrument master...")
    instruments = api.get_instruments()

    while True:
        cycle_start = time.monotonic()

        try:
            for name, company in INDICES.items():
                try:
                    collect_snapshot(
                        api,
                        connection,
                        name,
                        company,
                        instruments
                    )

                except Exception as error:
                    print(f"\n{name} collection error:")
                    print(type(error).__name__, str(error))

        except KeyboardInterrupt:
            break

        elapsed = time.monotonic() - cycle_start
        remaining = max(0, INTERVAL_SECONDS - elapsed)

        print(
            f"\nNext collection in {remaining:.0f} seconds..."
        )

        try:
            time.sleep(remaining)
        except KeyboardInterrupt:
            break

    print("\nOI tracker stopped.")
    print("Database saved at:", DB_PATH)


if __name__ == "__main__":
    connection = sqlite3.connect(DB_PATH)
    try:
        main()
    finally:
        connection.close()
