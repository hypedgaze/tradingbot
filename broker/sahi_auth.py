
import pyotp

from sahiapi import SahiAPI
from config import SAHI_API_KEY, SAHI_API_SECRET, SAHI_TOTP_SECRET


def connect_sahi():
    try:
        if not all((SAHI_API_KEY, SAHI_API_SECRET, SAHI_TOTP_SECRET)):
            raise ValueError("Sahi API credentials are not configured.")

        totp = pyotp.TOTP(SAHI_TOTP_SECRET)
        totp_code = totp.now()

        api = SahiAPI.from_credentials(
            key_id=SAHI_API_KEY,
            secret=SAHI_API_SECRET,
            totp=totp_code,
            scopes=[SahiAPI.SCOPE_MARKETDATA_READ]
        )

        return api

    except Exception as error:
        print(f"Sahi connection failed ({type(error).__name__}).")
        return None


if __name__ == "__main__":
    connect_sahi()
