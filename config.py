
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

SAHI_API_KEY = os.getenv("SAHI_API_KEY")
SAHI_API_SECRET = os.getenv("SAHI_API_SECRET")
SAHI_TOTP_SECRET = os.getenv("SAHI_TOTP_SECRET")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_ADMIN_ID = os.getenv("TELEGRAM_ADMIN_ID") or os.getenv("TELEGRAM_CHAT_ID")
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "300"))
MARKET_TIME_ONLY = os.getenv("MARKET_TIME_ONLY", "true").lower() == "true"
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
DATABASE_PATH = Path(
	os.getenv("LIVE_DB_PATH")
	or (
		Path(os.environ["RAILWAY_VOLUME_MOUNT_PATH"]) / "market_data.db"
		if os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
		else Path(__file__).resolve().parent / "database" / "market_data.db"
	)
)
