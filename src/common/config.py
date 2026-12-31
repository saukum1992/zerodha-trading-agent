import os
from pathlib import Path

import tomllib
from dotenv import load_dotenv

# Base directory paths
BASE_DIR = Path(__file__).resolve().parent.parent.parent
ENV_PATH = BASE_DIR / ".env"
TOKEN_FILE_PATH = BASE_DIR / "access_token.txt"
TOML_PATH = BASE_DIR / "config.toml"
STOCKS_FILE_PATH = BASE_DIR / "stocks.md"

# Load config.toml
toml_config = {}
if TOML_PATH.exists():
    try:
        with open(TOML_PATH, "rb") as f:
            toml_config = tomllib.load(f)
    except Exception as e:
        print(f"[Warning] Could not parse config.toml: {e}")

trading_cfg = toml_config.get("trading", {})
intraday_cfg = toml_config.get("intraday", {})
risk_cfg = toml_config.get("risk", intraday_cfg.get("risk", {}))
alerts_cfg = toml_config.get("alerts", {})
institutional_cfg = toml_config.get("institutional", intraday_cfg.get("institutional", {}))
swing_cfg = toml_config.get("swing", toml_config.get("longterm", {}))
longterm_cfg = swing_cfg


def load_watchlist_from_file() -> list:
    """
    Reads stocks.md and extracts active stock symbols.
    Only parses list items (starting with -, *, or numbers) or standalone symbols.
    Ignores prose, sentences, headers, comments, and empty lines.
    """
    source_filename = toml_config.get("watchlist", {}).get("source_file", "stocks.md")
    target_path = BASE_DIR / source_filename
    if not target_path.exists():
        target_path = STOCKS_FILE_PATH

    if not target_path.exists():
        return ["M&M", "IOC", "HEROMOTOCO", "POWERGRID", "WIPRO", "INFY"]

    stocks = []
    with open(target_path, encoding="utf-8") as f:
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


KNOWN_SECTOR_MAP: dict[str, str] = {
    # Automobiles & Auto Ancillaries
    "M&M": "Automobiles & Auto Ancillaries",
    "HEROMOTOCO": "Automobiles & Auto Ancillaries",
    "MOTHERSON": "Automobiles & Auto Ancillaries",
    "SUNDRMFAST": "Automobiles & Auto Ancillaries",
    "KPITTECH": "Automobiles & Auto Ancillaries",
    "BHARATFORG": "Automobiles & Auto Ancillaries",
    "TMPV": "Automobiles & Auto Ancillaries",
    "TMCV": "Automobiles & Auto Ancillaries",
    "TATAMOTORS": "Automobiles & Auto Ancillaries",
    "BAJAJ-AUTO": "Automobiles & Auto Ancillaries",
    "MARUTI": "Automobiles & Auto Ancillaries",
    "EICHERMOT": "Automobiles & Auto Ancillaries",
    "TVSMOTOR": "Automobiles & Auto Ancillaries",
    "BOSCHLTD": "Automobiles & Auto Ancillaries",
    "APOLLOTYRE": "Automobiles & Auto Ancillaries",
    "BALKRISIND": "Automobiles & Auto Ancillaries",
    "ASHOKLEY": "Automobiles & Auto Ancillaries",
    "EXIDEIND": "Automobiles & Auto Ancillaries",
    "SONACOMS": "Automobiles & Auto Ancillaries",
    # IT & Software
    "WIPRO": "Information Technology",
    "TATAELXSI": "Information Technology",
    "INFY": "Information Technology",
    "TCS": "Information Technology",
    "HCLTECH": "Information Technology",
    "TECHM": "Information Technology",
    "LTIM": "Information Technology",
    "LTM": "Information Technology",
    "COFORGE": "Information Technology",
    "PERSISTENT": "Information Technology",
    "MPHASIS": "Information Technology",
    # Banking & Financial Services
    "SBIN": "Banking & Financial Services",
    "JSFB": "Banking & Financial Services",
    "HDFCBANK": "Banking & Financial Services",
    "ICICIBANK": "Banking & Financial Services",
    "AXISBANK": "Banking & Financial Services",
    "KOTAKBANK": "Banking & Financial Services",
    "BAJFINANCE": "Banking & Financial Services",
    "BAJAJFINSV": "Banking & Financial Services",
    "HDFCLIFE": "Banking & Financial Services",
    "SBILIFE": "Banking & Financial Services",
    "BANKBARODA": "Banking & Financial Services",
    "CANBK": "Banking & Financial Services",
    "PNB": "Banking & Financial Services",
    "SHRIRAMFIN": "Banking & Financial Services",
    "CHOLAFIN": "Banking & Financial Services",
    "MUTHOOTFIN": "Banking & Financial Services",
    "PFC": "Banking & Financial Services",
    "RECLTD": "Banking & Financial Services",
    "INDUSINDBK": "Banking & Financial Services",
    "FEDERALBNK": "Banking & Financial Services",
    "IDFCFIRSTB": "Banking & Financial Services",
    "AUBANK": "Banking & Financial Services",
    "JIOFIN": "Banking & Financial Services",
    "ICICIGI": "Banking & Financial Services",
    "BSE": "Banking & Financial Services",
    "CDSL": "Banking & Financial Services",
    "MCX": "Banking & Financial Services",
    # Power, Utilities & Energy
    "POWERGRID": "Power, Utilities & Energy",
    "IOC": "Power, Utilities & Energy",
    "RELIANCE": "Power, Utilities & Energy",
    "NTPC": "Power, Utilities & Energy",
    "TATAPOWER": "Power, Utilities & Energy",
    "ONGC": "Power, Utilities & Energy",
    "BPCL": "Power, Utilities & Energy",
    "COALINDIA": "Power, Utilities & Energy",
    "GAIL": "Power, Utilities & Energy",
    "PETRONET": "Power, Utilities & Energy",
    "NHPC": "Power, Utilities & Energy",
    "SJVN": "Power, Utilities & Energy",
    "ADANIGREEN": "Power, Utilities & Energy",
    "HINDPETRO": "Power, Utilities & Energy",
    "JSWENERGY": "Power, Utilities & Energy",
    "TORNTPOWER": "Power, Utilities & Energy",
    "ADANIPOWER": "Power, Utilities & Energy",
    # FMCG & Consumer Goods
    "ITC": "FMCG & Consumer Goods",
    "HINDUNILVR": "FMCG & Consumer Goods",
    "NESTLEIND": "FMCG & Consumer Goods",
    "BRITANNIA": "FMCG & Consumer Goods",
    "TATACONSUM": "FMCG & Consumer Goods",
    "DABUR": "FMCG & Consumer Goods",
    "VBL": "FMCG & Consumer Goods",
    "GODREJCP": "FMCG & Consumer Goods",
    "MARICO": "FMCG & Consumer Goods",
    "COLPAL": "FMCG & Consumer Goods",
    "UNITDSPR": "FMCG & Consumer Goods",
    # Metals & Mining
    "TATASTEEL": "Metals & Mining",
    "JSWSTEEL": "Metals & Mining",
    "HINDALCO": "Metals & Mining",
    "VEDL": "Metals & Mining",
    "JINDALSTEL": "Metals & Mining",
    "NMDC": "Metals & Mining",
    "NATIONALUM": "Metals & Mining",
    "HINDZINC": "Metals & Mining",
    "SAIL": "Metals & Mining",
    "APLAPOLLO": "Metals & Mining",
    # Telecommunications & Digital Infrastructure
    "JPL": "Telecommunications & Digital Infrastructure",
    "BHARTIARTL": "Telecommunications & Digital Infrastructure",
    "INDUSTOWER": "Telecommunications & Digital Infrastructure",
    "TATACOMM": "Telecommunications & Digital Infrastructure",
    "HFCL": "Telecommunications & Digital Infrastructure",
    # Capital Goods & Defense
    "BEL": "Capital Goods & Defense",
    "LT": "Capital Goods & Defense",
    "HAL": "Capital Goods & Defense",
    "BDL": "Capital Goods & Defense",
    "MAZDOCK": "Capital Goods & Defense",
    "COCHINSHIP": "Capital Goods & Defense",
    "SIEMENS": "Capital Goods & Defense",
    "ABB": "Capital Goods & Defense",
    "BHEL": "Capital Goods & Defense",
    "POLYCAB": "Capital Goods & Defense",
    "HAVELLS": "Capital Goods & Defense",
    "CUMMINSIND": "Capital Goods & Defense",
    "CGPOWER": "Capital Goods & Defense",
    "SOLARINDS": "Capital Goods & Defense",
    "THERMAX": "Capital Goods & Defense",
    "TIINDIA": "Capital Goods & Defense",
    # Pharmaceuticals & Healthcare
    "SUNPHARMA": "Pharmaceuticals & Healthcare",
    "CIPLA": "Pharmaceuticals & Healthcare",
    "DIVISLAB": "Pharmaceuticals & Healthcare",
    "DRREDDY": "Pharmaceuticals & Healthcare",
    "APOLLOHOSP": "Pharmaceuticals & Healthcare",
    "LUPIN": "Pharmaceuticals & Healthcare",
    "TORNTPHARM": "Pharmaceuticals & Healthcare",
    "MANKIND": "Pharmaceuticals & Healthcare",
    "MAXHEALTH": "Pharmaceuticals & Healthcare",
    "FORTIS": "Pharmaceuticals & Healthcare",
    "AUROPHARMA": "Pharmaceuticals & Healthcare",
    "ZYDUSLIFE": "Pharmaceuticals & Healthcare",
    "ALKEM": "Pharmaceuticals & Healthcare",
    "BIOCON": "Pharmaceuticals & Healthcare",
    "LAURUSLABS": "Pharmaceuticals & Healthcare",
    # Retail & Consumer Discretionary
    "TRENT": "Retail & Consumer Discretionary",
    "TITAN": "Retail & Consumer Discretionary",
    "DMART": "Retail & Consumer Discretionary",
    "INDIGO": "Retail & Consumer Discretionary",
    "NAUKRI": "Retail & Consumer Discretionary",
    "DIXON": "Retail & Consumer Discretionary",
    "VOLTAS": "Retail & Consumer Discretionary",
    # Cement & Building Materials
    "ULTRACEMCO": "Cement & Building Materials",
    "GRASIM": "Cement & Building Materials",
    "SHREECEM": "Cement & Building Materials",
    "AMBUJACEM": "Cement & Building Materials",
    "ACC": "Cement & Building Materials",
    "DALBHARAT": "Cement & Building Materials",
    # Infrastructure & Logistics
    "ADANIPORTS": "Infrastructure & Logistics",
    "ADANIENT": "Infrastructure & Logistics",
    "DLF": "Infrastructure & Logistics",
    "GODREJPROP": "Infrastructure & Logistics",
    "CONCOR": "Infrastructure & Logistics",
    "IRCTC": "Infrastructure & Logistics",
    # Paints & Chemicals
    "ASIANPAINT": "Paints & Chemicals",
    "PIDILITIND": "Paints & Chemicals",
    "SRF": "Paints & Chemicals",
    "BERGEPAINT": "Paints & Chemicals",
    "DEEPAKNTR": "Paints & Chemicals",
    # Cash / Liquid ETF (Idle Cash Sweep)
    "LIQUIDCASE": "Cash / Liquid ETF",
    "LIQUIDBEES": "Cash / Liquid ETF",
}


def load_watchlist_sectors() -> dict:
    """
    Parses stocks.md and returns an authoritative dictionary mapping symbol -> industry sector name.
    Falls back to KNOWN_SECTOR_MAP for standard symbols.
    """
    source_filename = toml_config.get("watchlist", {}).get("source_file", "stocks.md")
    target_path = BASE_DIR / source_filename
    if not target_path.exists():
        target_path = STOCKS_FILE_PATH

    symbol_to_sector = dict(KNOWN_SECTOR_MAP)
    current_sector = None

    if not target_path.exists():
        return symbol_to_sector

    with open(target_path, encoding="utf-8") as f:
        for line in f:
            raw = line.strip()
            if not raw or raw.startswith(("---", "___", "<!--")):
                continue

            # Detect Sector Header (e.g. ### 🚗 Automobiles & Auto Ancillaries)
            if raw.startswith("###"):
                header_text = raw.lstrip("#").strip()
                clean_sec = "".join(
                    c for c in header_text if c.isalnum() or c in (" ", "&", "-")
                ).strip()
                if clean_sec:
                    current_sector = clean_sec
                continue

            # Detect Stock Bullet
            if raw.startswith(("-", "*", "•")) or (raw[0].isdigit() and "." in raw[:3]):
                clean = raw.lstrip("-*•0123456789. \t").strip()
                if not clean:
                    continue
                symbol = clean.split()[0].replace("`", "").strip().upper()
                valid_chars = symbol.replace("-", "").replace("&", "").replace("^", "")
                if symbol and 1 <= len(symbol) <= 15 and valid_chars.isalnum():
                    if current_sector:
                        symbol_to_sector[symbol] = current_sector

    return symbol_to_sector


# Load .env file for private credentials
load_dotenv(dotenv_path=ENV_PATH)

# Kite API Keys (Always from .env for security)
API_KEY = os.getenv("ZERODHA_API_KEY", "").strip()
API_SECRET = os.getenv("ZERODHA_API_SECRET", "").strip()
REDIRECT_URL = os.getenv("REDIRECT_URL", "http://127.0.0.1").strip()
CALLBACK_BIND_HOST = os.getenv("CALLBACK_BIND_HOST", "").strip()
try:
    CALLBACK_BIND_PORT = int(os.getenv("CALLBACK_BIND_PORT", "0") or 0)
except ValueError:
    CALLBACK_BIND_PORT = 0

# Settings from config.toml
TRADING_MODE = trading_cfg.get("mode", "PAPER").upper()
PRIMARY_ENGINE = trading_cfg.get("primary_engine", "swing").lower()
DATA_SOURCE = trading_cfg.get("data_source", "zerodha").lower()
STRATEGY = str(
    intraday_cfg.get(
        "strategy_type",
        intraday_cfg.get(
            "strategy",
            trading_cfg.get("strategy_type", trading_cfg.get("strategy", "ensemble")),
        ),
    )
).lower()
CANDLE_INTERVAL = str(
    intraday_cfg.get("candle_interval", trading_cfg.get("candle_interval", "15m"))
)
LOOKBACK_PERIOD = str(
    intraday_cfg.get("lookback_period", trading_cfg.get("lookback_period", "1mo"))
)
POLL_INTERVAL_SEC = int(trading_cfg.get("poll_interval_sec", 60))
INCREMENTAL_FETCH_ENABLED = bool(trading_cfg.get("incremental_fetch_enabled", True))
ALIGN_TO_BAR_CLOSE = bool(trading_cfg.get("align_to_bar_close", True))
REUSE_FRESH_DAILY_CACHE = bool(trading_cfg.get("reuse_fresh_daily_cache", True))
USE_NEWS_FILTER = bool(trading_cfg.get("use_news_filter", True))
PAPER_SLIPPAGE_PCT = float(trading_cfg.get("paper_slippage_pct", 0.0005))

# Risk parameters from config.toml
USE_LIVE_PORTFOLIO_MARGIN = bool(risk_cfg.get("use_live_portfolio_margin", True))
MARGIN_UTILIZATION_PCT = float(risk_cfg.get("margin_utilization_pct", 0.90))
MIS_LEVERAGE_MULTIPLIER = float(risk_cfg.get("mis_leverage_multiplier", 2.0))
DAILY_BUDGET = float(risk_cfg.get("daily_budget", 100000.0))
MAX_DAILY_LOSS = float(risk_cfg.get("max_daily_loss", 2000.0))
MAX_RISK_PER_TRADE = float(risk_cfg.get("max_risk_per_trade", 1000.0))
STOP_LOSS_PCT = float(risk_cfg.get("stop_loss_pct", 0.015))
TARGET_PCT = float(risk_cfg.get("take_profit_pct", risk_cfg.get("target_pct", 0.030)))
TRAILING_STOP_LOSS = bool(risk_cfg.get("trailing_stop_loss", True))
TRAILING_TRIGGER_PCT = float(risk_cfg.get("trailing_trigger_pct", 0.015))
MAX_OPEN_POSITIONS = int(risk_cfg.get("max_open_positions", 1))
MAX_DAILY_TRADES = int(risk_cfg.get("max_daily_trades", 1))
MIN_CONVICTION_SCORE = float(risk_cfg.get("min_conviction_score", 75.0))
MAX_SECTOR_ALLOCATION = int(risk_cfg.get("max_sector_allocation", 2))
SECTOR_BLACKLIST = [
    str(s).strip()
    for s in risk_cfg.get("sector_blacklist", ["Telecommunications & Digital Infrastructure"])
]
SECTOR_WHITELIST = [str(s).strip() for s in risk_cfg.get("sector_whitelist", [])]
RANK_BY_CONVICTION = bool(risk_cfg.get("rank_by_conviction", True))

# Dynamic Breakeven & Partial Profit Taking
USE_PARTIAL_PROFIT = bool(institutional_cfg.get("use_partial_profit", True))
PARTIAL_TP_RATIO = float(institutional_cfg.get("partial_tp_ratio", 0.50))
ATR_PARTIAL_TP_MULTIPLIER = float(institutional_cfg.get("atr_partial_tp_multiplier", 1.0))
USE_BREAKEVEN_LOCK = bool(institutional_cfg.get("use_breakeven_lock", True))
BREAKEVEN_TRIGGER_ATR = float(institutional_cfg.get("breakeven_trigger_atr", 0.8))
BREAKEVEN_BUFFER_PCT = float(institutional_cfg.get("breakeven_buffer_pct", 0.001))

# Volatility-Adjusted Target Sizing
USE_VOLATILITY_ADJUSTED_TARGETS = bool(
    institutional_cfg.get("use_volatility_adjusted_targets", True)
)
VOLATILITY_TARGET_BAND_CAP = bool(institutional_cfg.get("volatility_target_band_cap", True))
TIME_OF_DAY_TARGET_DECAY = bool(institutional_cfg.get("time_of_day_target_decay", True))

# Institutional Quantitative Enhancements
USE_VWAP_FILTER = bool(institutional_cfg.get("use_vwap_filter", True))
USE_ADX_FILTER = bool(institutional_cfg.get("use_adx_filter", True))
ADX_THRESHOLD = float(
    institutional_cfg.get("min_adx", institutional_cfg.get("adx_threshold", 22.0))
)
USE_VOLUME_FILTER = bool(institutional_cfg.get("use_volume_filter", True))
VOLUME_MULTIPLIER = float(
    institutional_cfg.get("min_rvol", institutional_cfg.get("volume_multiplier", 1.25))
)
USE_MARKET_REGIME = bool(institutional_cfg.get("use_market_regime", True))
BENCHMARK_INDEX = str(institutional_cfg.get("benchmark_index", "NIFTY 50"))
USE_ATR_VOLATILITY_SIZING = bool(institutional_cfg.get("use_atr_volatility_sizing", True))
ATR_SL_MULTIPLIER = float(
    institutional_cfg.get("atr_sl_multiplier", institutional_cfg.get("atr_multiplier", 1.2))
)
ATR_TP_MULTIPLIER = float(institutional_cfg.get("atr_tp_multiplier", 2.0))
USE_CLOSED_CANDLES = bool(institutional_cfg.get("use_closed_candles", True))
USE_RELATIVE_STRENGTH = bool(institutional_cfg.get("use_relative_strength", True))
USE_TIME_WINDOW_FILTER = bool(institutional_cfg.get("use_time_window_filter", True))
ENTRY_START_TIME = str(institutional_cfg.get("entry_start_time", "09:45"))
ENTRY_END_TIME = str(institutional_cfg.get("entry_end_time", "14:15"))
USE_MIDDAY_BLACKOUT = bool(institutional_cfg.get("use_midday_blackout", True))
MIDDAY_BLACKOUT_START = str(institutional_cfg.get("midday_blackout_start", "11:30"))
MIDDAY_BLACKOUT_END = str(institutional_cfg.get("midday_blackout_end", "13:15"))
USE_VIX_GOVERNOR = bool(institutional_cfg.get("use_vix_governor", True))
VIX_SYMBOL = str(institutional_cfg.get("vix_symbol", "INDIA VIX"))
VIX_THRESHOLD = float(institutional_cfg.get("vix_threshold", 22.0))
VIX_BUDGET_REDUCTION_PCT = float(institutional_cfg.get("vix_budget_reduction_pct", 0.50))
USE_FII_DII_FLOW = bool(institutional_cfg.get("use_fii_dii_flow", True))

# Alerts
TELEGRAM_ENABLED = bool(alerts_cfg.get("telegram_enabled", False))
TELEGRAM_LOGIN_ENABLED = bool(alerts_cfg.get("telegram_login_enabled", True))
TELEGRAM_LOGIN_TIMEOUT_SEC = int(alerts_cfg.get("telegram_login_timeout_sec", 300))
PREMARKET_AUTH_REMINDER = bool(alerts_cfg.get("premarket_auth_reminder", True))
PREMARKET_AUTH_REMINDER_TIME = str(alerts_cfg.get("premarket_auth_reminder_time", "08:00"))

# Swing Momentum Configuration (Segregated CNC Delivery Portfolio)
SWING_ENABLED = bool(swing_cfg.get("enabled", True))
SWING_MODE = str(swing_cfg.get("mode", TRADING_MODE)).upper()
SWING_CAPITAL_BUDGET = float(swing_cfg.get("capital_budget", 100000.0))
SWING_MAX_POSITIONS = int(swing_cfg.get("max_positions", 2))
SWING_MAX_SECTOR_POSITIONS = int(swing_cfg.get("max_sector_allocation", MAX_SECTOR_ALLOCATION))
SWING_MAX_CONGLOMERATE_POSITIONS = int(swing_cfg.get("max_conglomerate_allocation", 1))
SWING_MAX_ALLOCATION_PER_STOCK = float(swing_cfg.get("max_allocation_per_stock", 0.50))
SWING_COMPOUND_SIZING = bool(swing_cfg.get("compound_sizing", False))
SWING_REGIME_MODE = str(swing_cfg.get("regime_mode", "HYBRID_VOL_SMA200")).upper()
SWING_REGIME_VOL_THRESHOLD_PCT = float(swing_cfg.get("regime_vol_threshold_pct", 18.0))
SWING_REGIME_HIGH_VOL_CAP_PCT = float(swing_cfg.get("regime_high_vol_cap_pct", 22.0))
SWING_REGIME_WEAK_SIZE_MULT = float(swing_cfg.get("regime_weak_size_mult", 0.50))
SWING_MAX_PORTFOLIO_RISK_PCT = float(swing_cfg.get("max_portfolio_risk_pct", 0.03))
SWING_MAX_DAILY_LOSS = float(swing_cfg.get("max_daily_loss", 3000.0))
SWING_STOP_LOSS_PCT = float(swing_cfg.get("stop_loss_pct", 0.08))
SWING_GTT_LIMIT_BUFFER_PCT = float(swing_cfg.get("gtt_limit_buffer_pct", 0.04))
SWING_TRAIL_EMA_PERIOD = int(swing_cfg.get("trail_ema_period", 50))
SWING_TRAIL_REQUIRES_PROFIT_PCT = float(swing_cfg.get("trail_requires_profit_pct", 0.05))
SWING_BREAKEVEN_TRIGGER_PCT = float(swing_cfg.get("breakeven_trigger_pct", 0.05))
SWING_BREAKEVEN_BUFFER_PCT = float(swing_cfg.get("breakeven_buffer_pct", 0.0))
SWING_TAKE_PROFIT_TARGET_1 = float(swing_cfg.get("take_profit_target_1", 0.15))
SWING_ENABLE_LIQUID_CASH_SWEEP = bool(swing_cfg.get("enable_liquid_cash_sweep", True))
SWING_LIQUID_CASH_SYMBOL = str(swing_cfg.get("liquid_cash_symbol", "LIQUIDCASE"))
SWING_LIQUID_CASH_MIN_PARK = float(swing_cfg.get("liquid_cash_min_park", 15000.0))
SWING_LIQUID_CASH_BUFFER = float(swing_cfg.get("liquid_cash_buffer", 2000.0))
SWING_USE_OPTIONS_PCR = bool(swing_cfg.get("use_options_pcr", True))
SWING_OPTIONS_PCR_STRIKES = int(swing_cfg.get("options_pcr_strikes", 10))
SWING_OPTIONS_PCR_BEARISH_THRESHOLD = float(swing_cfg.get("options_pcr_bearish_threshold", 0.65))
SWING_TAKE_PROFIT_TARGET_2 = float(swing_cfg.get("take_profit_target_2", 0.25))
SWING_MIN_ADX = float(swing_cfg.get("min_adx", 20.0))
SWING_MIN_RVOL = float(swing_cfg.get("min_rvol", 1.3))
SWING_CANDLE_INTERVAL = str(swing_cfg.get("candle_interval", "1d"))
SWING_LOOKBACK_PERIOD = str(swing_cfg.get("lookback_period", "1y"))
SWING_STRATEGY_TYPE = str(swing_cfg.get("strategy_type", "STAGE2_BREAKOUT")).upper()
SWING_CLENOW_WINDOW = int(swing_cfg.get("clenow_window", 90))
SWING_CLENOW_TOP_K = int(swing_cfg.get("clenow_top_k", 8))
SWING_CLENOW_HOLD_RANK = int(swing_cfg.get("clenow_hold_rank", 16))
SWING_CLENOW_REBALANCE_DAYS = int(swing_cfg.get("clenow_rebalance_days", 21))
SWING_CLENOW_MAX_52W_DIST_PCT = float(swing_cfg.get("clenow_max_52w_dist_pct", 0.10))
SWING_CLENOW_TRAIL_STOP_PCT = float(swing_cfg.get("clenow_trail_stop_pct", 0.12))
SWING_MIN_DIST_TO_52W_HIGH_PCT = float(swing_cfg.get("min_dist_to_52w_high_pct", 0.80))
SWING_MIN_DIST_FROM_52W_LOW_PCT = float(swing_cfg.get("min_dist_from_52w_low_pct", 0.15))
SWING_SMA_200_SLOPE_POSITIVE = bool(swing_cfg.get("sma_200_slope_positive", True))
SWING_MIN_DAILY_TURNOVER_CR = float(swing_cfg.get("min_daily_turnover_cr", 1.0))
SWING_TIME_STOP_MODE = str(swing_cfg.get("time_stop_mode", "fixed")).lower()
SWING_REVIEW_GRACE_BARS = int(swing_cfg.get("review_grace_bars", 3))
SWING_REVIEW_STRUCTURE_EMA = int(swing_cfg.get("review_structure_ema", 20))
SWING_REVIEW_ATR_PACE_MULT = float(swing_cfg.get("review_atr_pace_mult", 0.5))
SWING_REVIEW_EXIT_SCORE_THRESHOLD = float(swing_cfg.get("review_exit_score_threshold", 60.0))
SWING_REVIEW_EXIT_CONFIRM_DAYS = int(swing_cfg.get("review_exit_confirm_days", 2))
SWING_MAX_HOLDING_DAYS = int(swing_cfg.get("max_holding_days", 30))
SWING_FAILURE_STOP_DAYS = int(swing_cfg.get("failure_stop_days", 6))
SWING_MAX_EXTENSION_PCT = float(swing_cfg.get("max_extension_pct", 0.10))

# Strategy 2: Larry Connors RSI(2) Mean-Reversion Parameters
SWING_RSI2_ENTRY_THRESHOLD = float(swing_cfg.get("rsi2_entry_threshold", 10.0))
SWING_RSI2_EXIT_THRESHOLD = float(swing_cfg.get("rsi2_exit_threshold", 70.0))
SWING_RSI2_SMA_EXIT_PERIOD = int(swing_cfg.get("rsi2_sma_exit_period", 5))
SWING_RSI2_MAX_HOLDING_DAYS = int(swing_cfg.get("rsi2_max_holding_days", 7))

# Strategy 4: Sector Momentum Rotation Parameters
SWING_SECTOR_ROTATION_TOP_N = int(swing_cfg.get("sector_rotation_top_n", 2))
SWING_SECTOR_ROTATION_MIN_RS = float(swing_cfg.get("sector_rotation_min_rs", 0.0))

# Backwards-compatibility aliases for legacy references
LONGTERM_ENABLED = SWING_ENABLED
LONGTERM_MODE = SWING_MODE
LONGTERM_CAPITAL_BUDGET = SWING_CAPITAL_BUDGET
LONGTERM_MAX_POSITIONS = SWING_MAX_POSITIONS
LONGTERM_MAX_ALLOCATION_PER_STOCK = SWING_MAX_ALLOCATION_PER_STOCK
LONGTERM_STOP_LOSS_PCT = SWING_STOP_LOSS_PCT
LONGTERM_TRAIL_EMA_PERIOD = SWING_TRAIL_EMA_PERIOD
LONGTERM_TRAIL_REQUIRES_PROFIT_PCT = SWING_TRAIL_REQUIRES_PROFIT_PCT
LONGTERM_TAKE_PROFIT_TARGET_1 = SWING_TAKE_PROFIT_TARGET_1
LONGTERM_TAKE_PROFIT_TARGET_2 = SWING_TAKE_PROFIT_TARGET_2
LONGTERM_MIN_ADX = SWING_MIN_ADX
LONGTERM_MIN_RVOL = SWING_MIN_RVOL
LONGTERM_CANDLE_INTERVAL = SWING_CANDLE_INTERVAL
LONGTERM_LOOKBACK_PERIOD = SWING_LOOKBACK_PERIOD
