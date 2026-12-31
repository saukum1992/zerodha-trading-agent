import numpy as np
import pandas as pd


def calculate_vwap(df: pd.DataFrame) -> pd.Series:
    """
    Calculates intraday Volume-Weighted Average Price (VWAP).
    Resets cumulative values at the beginning of each trading calendar day in IST.
    Formula: Cumulative(Typical Price * Volume) / Cumulative(Volume)
    """
    data = df.copy()
    typical_price = (data["High"] + data["Low"] + data["Close"]) / 3.0
    vol = data["Volume"].replace(0, 1)  # Prevent division by zero

    # Ensure index is timezone-converted to Asia/Kolkata for exact midnight IST reset
    dt_index = pd.DatetimeIndex(data.index)
    if dt_index.tz is not None:
        ist_index = dt_index.tz_convert("Asia/Kolkata")
    else:
        ist_index = dt_index.tz_localize("Asia/Kolkata")
    date_group = ist_index.normalize()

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


def calculate_adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """
    Calculates Average Directional Index (ADX) using Wilder's smoothing.
    Identifies whether the market/stock is in a strong trending regime (ADX >= 22)
    or in a choppy/range-bound consolidation regime (ADX < 20).
    """
    if len(df) < period + 2:
        return pd.Series(0.0, index=df.index)

    data = df.copy()
    high = data["High"]
    low = data["Low"]
    close = data["Close"]
    prev_close = close.shift(1)

    up_move = high - high.shift(1)
    down_move = low.shift(1) - low

    pos_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    neg_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    # Wilder's exponential smoothing (alpha = 1 / period)
    alpha = 1.0 / period
    tr_smooth = tr.ewm(alpha=alpha, min_periods=period, adjust=False).mean()
    pos_dm_smooth = (
        pd.Series(pos_dm, index=data.index)
        .ewm(alpha=alpha, min_periods=period, adjust=False)
        .mean()
    )
    neg_dm_smooth = (
        pd.Series(neg_dm, index=data.index)
        .ewm(alpha=alpha, min_periods=period, adjust=False)
        .mean()
    )

    pos_di = 100.0 * (pos_dm_smooth / tr_smooth.replace(0, np.nan))
    neg_di = 100.0 * (neg_dm_smooth / tr_smooth.replace(0, np.nan))

    di_sum = (pos_di + neg_di).replace(0, np.nan)
    dx = 100.0 * ((pos_di - neg_di).abs() / di_sum)
    adx = dx.ewm(alpha=alpha, min_periods=period, adjust=False).mean()

    return adx.fillna(0.0)


def calculate_relative_volume(df: pd.DataFrame, window: int = 20) -> float:
    """
    Calculates Relative Volume (RVol) of the signal candle compared to its 20-period SMA.
    RVol >= 1.25 indicates strong institutional volume backing the candle.
    RVol < 1.0 indicates below-average retail drift (high false breakout risk).
    """
    if len(df) < window + 2 or "Volume" not in df.columns:
        return 1.0

    try:
        vol = df["Volume"]
        # Use candles preceding the signal candle to establish baseline
        avg_vol = vol.iloc[-window - 2 : -2].mean()
        signal_vol = vol.iloc[-2]

        if avg_vol <= 0:
            return 1.0

        rvol = round(float(signal_vol) / float(avg_vol), 2)
        return max(0.0, rvol)
    except Exception:
        return 1.0


def calculate_relative_strength(
    stock_df: pd.DataFrame, benchmark_df: pd.DataFrame, window: int = 10
) -> float:
    """
    Calculates Relative Strength (RS) of a stock against the Benchmark (NIFTY 50)
    over the last `window` candles by timestamp-aligning historical bars.

    Formula: Stock Return (%) - Benchmark Return (%)
    Positive RS indicates the stock is exhibiting alpha / outperforming the market.
    """
    if stock_df.empty or benchmark_df.empty:
        return 0.0

    try:
        # Align timestamps via inner join to guarantee matching historical candles
        s_close = stock_df["Close"].copy()
        s_close.name = "stock"
        b_close = benchmark_df["Close"].copy()
        b_close.name = "bench"

        # Normalize timezones to ensure matching keys
        s_dt = pd.DatetimeIndex(s_close.index)
        b_dt = pd.DatetimeIndex(b_close.index)
        if s_dt.tz is not None and b_dt.tz is None:
            b_close.index = b_dt.tz_localize(s_dt.tz)
        elif s_dt.tz is None and b_dt.tz is not None:
            s_close.index = s_dt.tz_localize(b_dt.tz)

        aligned = pd.concat([s_close, b_close], axis=1, join="inner").dropna()
        if len(aligned) < window + 1:
            return 0.0

        stock_curr = float(aligned["stock"].iloc[-1])
        stock_past = float(aligned["stock"].iloc[-window - 1])
        stock_ret = ((stock_curr - stock_past) / stock_past) * 100.0

        bench_curr = float(aligned["bench"].iloc[-1])
        bench_past = float(aligned["bench"].iloc[-window - 1])
        bench_ret = ((bench_curr - bench_past) / bench_past) * 100.0

        rs = round(stock_ret - bench_ret, 2)
        return rs
    except Exception:
        return 0.0


def calculate_indian_market_charges(
    buy_price: float, sell_price: float, quantity: int
) -> dict[str, float]:
    """
    Calculates exact statutory taxes and Zerodha brokerage for NSE Intraday Equity (MIS):
      - Brokerage: 0.03% or ₹20/executed order, whichever is lower (Buy + Sell)
      - STT (Securities Transaction Tax): 0.025% on Sell turnover
      - Exchange Transaction Charges: 0.00297% on round-trip turnover (NSE equity cash segment)
        (Source: Zerodha Charges & Fees Page / NSE Circular effective October 1, 2024, verified 2026-11-22)
      - GST: 18% on (Brokerage + Exchange Txn Charges + SEBI Turnover Charges)
      - SEBI Turnover Charges: ₹10 per crore (0.0001% on round-trip turnover)
      - Stamp Duty: 0.003% on Buy turnover
    """
    buy_turnover = buy_price * quantity
    sell_turnover = sell_price * quantity
    total_turnover = buy_turnover + sell_turnover

    buy_brokerage = min(20.0, buy_turnover * 0.0003)
    sell_brokerage = min(20.0, sell_turnover * 0.0003)
    total_brokerage = round(buy_brokerage + sell_brokerage, 2)

    stt = round(sell_turnover * 0.00025, 2)
    # NSE Exchange Transaction Charges: 0.00297% (Source: Zerodha Charges & Fees Page / NSE Circular effective October 1, 2024, verified 2026-11-22)
    exchange_charges = round(total_turnover * 0.0000297, 2)
    sebi_charges = round(total_turnover * 0.000001, 2)
    # GST: 18% applied on (Brokerage + Exchange Txn Charges + SEBI Charges) per statutory tax guidelines
    gst = round((total_brokerage + exchange_charges + sebi_charges) * 0.18, 2)
    stamp_duty = round(buy_turnover * 0.00003, 2)

    total_charges = round(
        total_brokerage + stt + exchange_charges + gst + sebi_charges + stamp_duty, 2
    )

    return {
        "brokerage": total_brokerage,
        "stt": stt,
        "exchange_charges": exchange_charges,
        "gst": gst,
        "sebi_charges": sebi_charges,
        "stamp_duty": stamp_duty,
        "total_charges": total_charges,
    }


def calculate_bollinger_bands(
    df: pd.DataFrame, period: int = 20, num_std: float = 2.0
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """
    Calculates 20-period Bollinger Bands (Upper, Middle, Lower).
    Used for statistical session exhaustion and volatility-adjusted target boundaries.
    """
    close = df["Close"]
    mid = close.rolling(window=period, min_periods=1).mean()
    std = close.rolling(window=period, min_periods=1).std().fillna(0.0)
    upper = mid + (num_std * std)
    lower = mid - (num_std * std)
    return upper, mid, lower


def calculate_rsi(data: pd.Series | pd.DataFrame, period: int = 14) -> pd.Series:
    """
    Calculates Relative Strength Index (RSI) using Wilder's exponential smoothing.
    Works for any period (e.g. RSI(14) standard or RSI(2) for Connors mean-reversion).
    Formula: RSI = 100 - (100 / (1 + RS)), where RS = avg_gain / avg_loss
    """
    close = data["Close"] if isinstance(data, pd.DataFrame) else data
    if len(close) < period + 1:
        return pd.Series(50.0, index=close.index)

    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)

    # Wilder's exponential smoothing: alpha = 1 / period
    alpha = 1.0 / period
    avg_gain = gain.ewm(alpha=alpha, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=alpha, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))

    # Boundary conditions:
    # If both avg_loss == 0 and avg_gain == 0 -> 50.0
    # If zero loss and avg_gain > 0 -> 100.0
    # If zero gain and avg_loss > 0 -> 0.0
    both_zero = (avg_gain == 0) & (avg_loss == 0)
    rsi = rsi.where(~((avg_loss == 0) & (avg_gain > 0)), 100.0)
    rsi = rsi.where(~((avg_gain == 0) & (avg_loss > 0)), 0.0)
    rsi = rsi.where(~both_zero, 50.0)
    return rsi.fillna(50.0)


def calculate_clenow_momentum(close: pd.Series, window: int = 90) -> pd.Series:
    """
    Computes the Andreas Clenow momentum score: annualized exponential
    regression slope multiplied by goodness-of-fit (R^2) over ``window`` bars.

    Higher scores identify smooth, persistent uptrends while penalizing noisy
    spikes and sideways chop. Returns ``NaN`` until ``window`` valid closes
    are available.
    """
    n_win = max(10, int(window))
    vals = pd.to_numeric(close, errors="coerce").to_numpy(dtype=float)
    out = np.full(len(vals), np.nan, dtype=float)
    if len(vals) < n_win:
        return pd.Series(out, index=close.index)

    log_vals = np.where(vals > 0.0, np.log(np.where(vals > 0.0, vals, 1.0)), np.nan)
    x = np.arange(n_win, dtype=float)
    x_mean = float(x.mean())
    x_centered = x - x_mean
    x_var = float(np.sum(x_centered * x_centered))
    if x_var <= 0.0:
        return pd.Series(out, index=close.index)

    for i in range(n_win - 1, len(log_vals)):
        y = log_vals[i - n_win + 1 : i + 1]
        if np.any(np.isnan(y)):
            continue
        y_mean = float(y.mean())
        y_centered = y - y_mean
        cov = float(np.sum(x_centered * y_centered))
        y_var = float(np.sum(y_centered * y_centered))
        if y_var <= 0.0:
            out[i] = 0.0
            continue
        slope = cov / x_var
        r2 = (cov * cov) / (x_var * y_var)
        ann_slope = (float(np.exp(slope)) ** 252 - 1.0) * 100.0
        out[i] = ann_slope * r2

    return pd.Series(out, index=close.index)
