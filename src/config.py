import os
from pathlib import Path
from dotenv import load_dotenv

# Base directory paths
BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"
TOKEN_FILE_PATH = BASE_DIR / "access_token.txt"
STOCKS_FILE_PATH = BASE_DIR / "stocks.md"

def load_watchlist_from_file() -> list:
    """
    Reads stocks.md and extracts active stock symbols.
    Only parses list items (starting with -, *, or numbers) or standalone symbols.
    Ignores prose, sentences, headers, comments, and empty lines.
    """
    if not STOCKS_FILE_PATH.exists():
        return ["M&M", "IOC", "HEROMOTOCO", "POWERGRID", "WIPRO", "INFY"]

    stocks = []
    with open(STOCKS_FILE_PATH, "r", encoding="utf-8") as f:
        for line in f:
            raw = line.strip()
            # Ignore headers, markdown dividers, comments, empty lines
            if not raw or raw.startswith(("#", "---", "___", "<!--", ">")):
                continue

            # Only accept lines that explicitly start with a list bullet (-, *, •, or 1.)
            if raw.startswith(("-", "*", "•")) or (raw[0].isdigit() and "." in raw[:3]):
                clean = raw.lstrip("-*•0123456789. \t").strip()
                if not clean:
                    continue
                # Take first word (ticker symbol)
                symbol = clean.split()[0].replace("`", "").strip().upper()
                # Valid ticker check (alphanumeric, hyphens, &, ^)
                valid_chars = symbol.replace("-", "").replace("&", "").replace("^", "")
                if symbol and 1 <= len(symbol) <= 15 and valid_chars.isalnum():
                    stocks.append(symbol)

    # Return unique list while preserving order
    seen = set()
    return [s for s in stocks if not (s in seen or seen.add(s))]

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
USE_NEWS_FILTER = os.getenv("USE_NEWS_FILTER", "true").lower() in ("true", "1", "yes")
