from pathlib import Path
import pandas as pd
import yfinance as yf

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "historical"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

SYMBOL_ALIASES = {
    "TATAMOTORS": "TMPV",  # Tata Motors demerged into TMPV (Passenger/EV) and TMCV (Commercial)
    "TATAMOTOR": "TMPV",
}

def get_historical_candles(symbol: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
    """
    Fetches historical OHLCV data using Yahoo Finance (free).
    Auto-appends '.NS' for Indian NSE symbols if not present.
    """
    clean_symbol = symbol.upper().strip()
    if clean_symbol in SYMBOL_ALIASES:
        clean_symbol = SYMBOL_ALIASES[clean_symbol]

    if not clean_symbol.endswith(".NS") and not clean_symbol.endswith(".BO") and not clean_symbol.startswith("^"):
        ticker_symbol = f"{clean_symbol}.NS"
    else:
        ticker_symbol = clean_symbol

    # URL-encode special characters (e.g. '&' -> '%26' for M&M.NS)
    yf_symbol = ticker_symbol.replace("&", "%26")
    safe_file_symbol = ticker_symbol.replace("&", "_AND_").replace("^", "").replace("%", "")
    cache_file = CACHE_DIR / f"{safe_file_symbol}_{period}_{interval}.csv"

    # Fetch from yfinance
    ticker = yf.Ticker(yf_symbol)
    df = ticker.history(period=period, interval=interval)

    if df.empty:
        raise ValueError(f"No historical data returned for symbol: {ticker_symbol}")

    # Standardize column names
    df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
    df.dropna(inplace=True)
    df.index = pd.to_datetime(df.index)
    
    # Save cache
    df.to_csv(cache_file)
    return df
