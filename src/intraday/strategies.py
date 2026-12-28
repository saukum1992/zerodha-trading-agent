import numpy as np
import pandas as pd

from src.intraday.base_strategy import BaseStrategy


def _supertrend_trend(
    close: np.ndarray, basic_ub: np.ndarray, basic_lb: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """
    Sequential SuperTrend band/trend recursion on plain arrays.

    The recursion is inherently path-dependent (each bar depends on the previous final
    bands and trend), so it cannot be expressed as pandas vector ops. Running it over
    Python floats instead of ``Series.iloc[i] = ...`` avoids per-element pandas indexing
    overhead, which dominated the previous implementation.

    Returns ``(trend, supertrend)`` where trend is int64 (+1 / -1) and supertrend float64.
    """
    n = len(close)
    c = close.tolist()
    bub = basic_ub.tolist()
    blb = basic_lb.tolist()
    final_ub = list(bub)
    final_lb = list(blb)
    st = [0.0] * n
    trend = [1] * n

    for i in range(1, n):
        prev_close = c[i - 1]
        prev_ub = final_ub[i - 1]
        prev_lb = final_lb[i - 1]

        ub = bub[i] if (bub[i] < prev_ub or prev_close > prev_ub) else prev_ub
        lb = blb[i] if (blb[i] > prev_lb or prev_close < prev_lb) else prev_lb
        final_ub[i] = ub
        final_lb[i] = lb

        if trend[i - 1] == 1:
            if c[i] < ub:
                trend[i] = -1
                st[i] = ub
            else:
                trend[i] = 1
                st[i] = lb
        else:
            if c[i] > lb:
                trend[i] = 1
                st[i] = lb
            else:
                trend[i] = -1
                st[i] = ub

    return np.asarray(trend, dtype=np.int64), np.asarray(st, dtype=float)


class EMACrossoverStrategy(BaseStrategy):
    """
    Exponential Moving Average Crossover Strategy.
    Buys when fast EMA crosses above slow EMA, sells when it crosses below.
    """

    def __init__(self, fast_period: int = 9, slow_period: int = 21):
        super().__init__(name=f"EMA_Crossover_{fast_period}_{slow_period}")
        self.fast_period = fast_period
        self.slow_period = slow_period

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()
        data["ema_fast"] = data["Close"].ewm(span=self.fast_period, adjust=False).mean()
        data["ema_slow"] = data["Close"].ewm(span=self.slow_period, adjust=False).mean()

        data["signal"] = 0
        # Buy signal: Fast EMA crosses above Slow EMA
        data.loc[data["ema_fast"] > data["ema_slow"], "signal"] = 1
        # Sell signal: Fast EMA crosses below Slow EMA
        data.loc[data["ema_fast"] < data["ema_slow"], "signal"] = -1

        # Position changes (1 for buy entry, -1 for exit/sell entry)
        data["position"] = data["signal"].diff()
        return data


class SuperTrendStrategy(BaseStrategy):
    """
    SuperTrend Trend-Following Strategy (ATR + Multiplier).
    Extremely popular and effective in Indian equity markets.
    """

    def __init__(self, period: int = 10, multiplier: float = 3.0):
        super().__init__(name=f"SuperTrend_{period}_{multiplier}")
        self.period = period
        self.multiplier = multiplier

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()

        # Calculate ATR
        hl = data["High"] - data["Low"]
        hc = (data["High"] - data["Close"].shift(1)).abs()
        lc = (data["Low"] - data["Close"].shift(1)).abs()
        tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
        atr = tr.rolling(window=self.period).mean()

        # Basic Upper and Lower Bands
        hl2 = (data["High"] + data["Low"]) / 2
        basic_ub = hl2 + (self.multiplier * atr)
        basic_lb = hl2 - (self.multiplier * atr)

        trend, supertrend = _supertrend_trend(
            data["Close"].to_numpy(dtype=float),
            basic_ub.to_numpy(dtype=float),
            basic_lb.to_numpy(dtype=float),
        )
        trend = pd.Series(trend, index=data.index)
        supertrend = pd.Series(supertrend, index=data.index)

        data["supertrend"] = supertrend
        data["signal"] = trend  # 1 for Bullish, -1 for Bearish
        data["position"] = data["signal"].diff()
        return data


class RSIMeanReversionStrategy(BaseStrategy):
    """
    RSI Mean Reversion Strategy.
    Buys when RSI is oversold (< 30), exits when RSI reaches mid/neutral (> 50 or 70).
    """

    def __init__(self, period: int = 14, oversold: float = 30.0, overbought: float = 70.0):
        super().__init__(name=f"RSI_{period}_{oversold}_{overbought}")
        self.period = period
        self.oversold = oversold
        self.overbought = overbought

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()
        delta = data["Close"].diff()
        gain = (delta.where(delta > 0, 0)).rolling(window=self.period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=self.period).mean()

        rs = gain / (loss + 1e-9)
        data["rsi"] = 100 - (100 / (1 + rs))

        data["signal"] = 0
        # Buy on oversold dip (< oversold)
        data.loc[data["rsi"] < self.oversold, "signal"] = 1
        # Exit / Sell on overbought surge (> overbought)
        data.loc[data["rsi"] > self.overbought, "signal"] = -1
        # Neutral zone between oversold and overbought is 0 (HOLD) - eliminated forward-fill latching distortion
        data["position"] = data["signal"].diff()
        return data


class EnsembleMultiStrategy(BaseStrategy):
    """
    Multi-Strategy Consensus / Ensemble Engine.
    Combines SuperTrend, EMA Crossover, and RSI Mean Reversion concurrently.
    A trade signal requires a majority consensus (at least 2 out of 3 strategies in agreement).
    """

    def __init__(
        self,
        st_period: int = 10,
        st_multiplier: float = 3.0,
        ema_fast: int = 9,
        ema_slow: int = 21,
        rsi_period: int = 14,
    ):
        super().__init__(name="Ensemble_Consensus_Engine")
        self.supertrend = SuperTrendStrategy(period=st_period, multiplier=st_multiplier)
        self.ema = EMACrossoverStrategy(fast_period=ema_fast, slow_period=ema_slow)
        self.rsi = RSIMeanReversionStrategy(period=rsi_period, oversold=35.0, overbought=65.0)

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        df_st = self.supertrend.generate_signals(df)
        df_ema = self.ema.generate_signals(df)
        df_rsi = self.rsi.generate_signals(df)

        data = df.copy()
        data["sig_supertrend"] = df_st["signal"]
        data["sig_ema"] = df_ema["signal"]
        data["sig_rsi"] = df_rsi["signal"]
        data["rsi"] = df_rsi["rsi"]

        # Calculate votes for BUY and SELL
        data["buy_votes"] = (
            (data["sig_supertrend"] == 1).astype(int)
            + (data["sig_ema"] == 1).astype(int)
            + (data["sig_rsi"] == 1).astype(int)
        )
        data["sell_votes"] = (
            (data["sig_supertrend"] == -1).astype(int)
            + (data["sig_ema"] == -1).astype(int)
            + (data["sig_rsi"] == -1).astype(int)
        )

        # Consensus: Majority vote (>= 2 out of 3)
        data["signal"] = 0
        data.loc[data["buy_votes"] >= 2, "signal"] = 1
        data.loc[data["sell_votes"] >= 2, "signal"] = -1

        data["position"] = data["signal"].diff()
        return data
