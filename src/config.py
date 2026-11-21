import os
from pathlib import Path
from dotenv import load_dotenv

# Base directory paths
BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"
TOKEN_FILE_PATH = BASE_DIR / "access_token.txt"

# Load .env file
load_dotenv(dotenv_path=ENV_PATH)

# Kite API Keys
API_KEY = os.getenv("ZERODHA_API_KEY", "").strip()
API_SECRET = os.getenv("ZERODHA_API_SECRET", "").strip()
REDIRECT_URL = os.getenv("REDIRECT_URL", "http://127.0.0.1").strip()

# Optional credentials for automated login
USER_ID = os.getenv("ZERODHA_USER_ID", "").strip()
PASSWORD = os.getenv("ZERODHA_PASSWORD", "").strip()
TOTP_KEY = os.getenv("ZERODHA_TOTP_KEY", "").strip()

# Risk & Execution Config
TRADING_MODE = os.getenv("TRADING_MODE", "PAPER").upper()
MAX_DAILY_LOSS = float(os.getenv("MAX_DAILY_LOSS", "2000"))
MAX_RISK_PER_TRADE = float(os.getenv("MAX_RISK_PER_TRADE", "500"))
