import pandas as pd
import numpy as np

def calculate_vwap(df: pd.DataFrame) -> pd.Series:
    """
    Calculates intraday Volume-Weighted Average Price (VWAP).
    Resets cumulative values at the beginning of each trading calendar day.
    Formula: Cumulative(Typical Price * Volume) / Cumulative(Volume)
    """
    data = df.copy()
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    vol = data["Volume"].replace(0, 1) # Prevent division by zero

    # Group by calendar date for intraday reset
    date_group = data.index.date
    vp = typical_price * vol

    cum_vp = vp.groupby(date_group).cumsum()
    cum_vol = vol.groupby(date_group).cumsum()

    vwap = cum_vp / cum_vol
    return vwap

def calculate_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """
    Calculates Average True Range (ATR) across the specified window.
    True Range = max(High - Low, abs(High - PrevClose), abs(Low - PrevClose))
    """
    data = df.copy()
    high = data["High"]
    low = data["Low"]
    close = data["Close"]
    prev_close = close.shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()

    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.rolling(window=period, min_periods=1).mean()
    return atr
