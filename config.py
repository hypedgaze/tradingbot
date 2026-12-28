
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

SAHI_API_KEY = os.getenv("SAHI_API_KEY")
SAHI_API_SECRET = os.getenv("SAHI_API_SECRET")
SAHI_TOTP_SECRET = os.getenv("SAHI_TOTP_SECRET")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_ADMIN_ID = os.getenv("TELEGRAM_ADMIN_ID")
TELEGRAM_POLLING_MODE = os.getenv("TELEGRAM_POLLING_MODE", "auto").lower()
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "300"))
MARKET_TIME_ONLY = os.getenv("MARKET_TIME_ONLY", "true").lower() == "true"
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
GROQ_TIMEOUT_SECONDS = float(os.getenv("GROQ_TIMEOUT_SECONDS", "30"))
GROQ_MAX_RETRIES = int(os.getenv("GROQ_MAX_RETRIES", "3"))
GROQ_REQUESTS_PER_MINUTE = int(os.getenv("GROQ_REQUESTS_PER_MINUTE", "30"))
GROQ_INPUT_COST_PER_MILLION = float(os.getenv("GROQ_INPUT_COST_PER_MILLION", "0"))
GROQ_OUTPUT_COST_PER_MILLION = float(os.getenv("GROQ_OUTPUT_COST_PER_MILLION", "0"))
NEWS_RSS_FEEDS = tuple(
    item.strip()
    for item in os.getenv("NEWS_RSS_FEEDS", "").split("|")
    if item.strip()
)
NEWS_POLL_INTERVAL_SECONDS = int(os.getenv("NEWS_POLL_INTERVAL_SECONDS", "300"))

FIREBASE_ENABLED = os.getenv("FIREBASE_ENABLED", "false").lower() == "true"
FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID")
FIREBASE_CREDENTIALS_JSON = os.getenv("FIREBASE_CREDENTIALS_JSON")
FIREBASE_CREDENTIALS_PATH = os.getenv("FIREBASE_CREDENTIALS_PATH")

DATABASE_URL = os.getenv("DATABASE_URL")
REDIS_URL = os.getenv("REDIS_URL")

MIN_BACKTEST_TRADES = int(os.getenv("MIN_BACKTEST_TRADES", "100"))
MIN_BACKTEST_WIN_RATE = float(os.getenv("MIN_BACKTEST_WIN_RATE", "0.52"))
MIN_BACKTEST_PROFIT_FACTOR = float(os.getenv("MIN_BACKTEST_PROFIT_FACTOR", "1.25"))
MIN_BACKTEST_EXPECTANCY = float(os.getenv("MIN_BACKTEST_EXPECTANCY", "0.10"))
MIN_PAPER_TRADES = int(os.getenv("MIN_PAPER_TRADES", "30"))
MIN_PAPER_WIN_RATE = float(os.getenv("MIN_PAPER_WIN_RATE", "0.50"))
MAX_BRIER_SCORE = float(os.getenv("MAX_BRIER_SCORE", "0.24"))
STRATEGY_ALERTS_ENABLED = os.getenv("STRATEGY_ALERTS_ENABLED", "false").lower() == "true"
NSE_HOLIDAY_DATES = tuple(
    item.strip()
    for item in os.getenv("NSE_HOLIDAY_DATES", "").split("|")
    if item.strip()
)
DATABASE_PATH = Path(
	os.getenv("LIVE_DB_PATH")
	or (
		Path(os.environ["RAILWAY_VOLUME_MOUNT_PATH"]) / "market_data.db"
		if os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
		else Path(__file__).resolve().parent / "database" / "market_data.db"
	)
)
