import numpy as np
import pandas as pd
from src.strategy.base_strategy import BaseStrategy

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

        final_ub = basic_ub.copy()
        final_lb = basic_lb.copy()
        supertrend = pd.Series(0.0, index=data.index)
        trend = pd.Series(1, index=data.index)

        for i in range(1, len(data)):
            # Final Upper Band
            if basic_ub.iloc[i] < final_ub.iloc[i - 1] or data["Close"].iloc[i - 1] > final_ub.iloc[i - 1]:
                final_ub.iloc[i] = basic_ub.iloc[i]
            else:
                final_ub.iloc[i] = final_ub.iloc[i - 1]

            # Final Lower Band
            if basic_lb.iloc[i] > final_lb.iloc[i - 1] or data["Close"].iloc[i - 1] < final_lb.iloc[i - 1]:
                final_lb.iloc[i] = basic_lb.iloc[i]
            else:
                final_lb.iloc[i] = final_lb.iloc[i - 1]

            # Determine Trend
            if trend.iloc[i - 1] == 1:
                if data["Close"].iloc[i] < final_ub.iloc[i]:
                    trend.iloc[i] = -1
                    supertrend.iloc[i] = final_ub.iloc[i]
                else:
                    trend.iloc[i] = 1
                    supertrend.iloc[i] = final_lb.iloc[i]
            else:
                if data["Close"].iloc[i] > final_lb.iloc[i]:
                    trend.iloc[i] = 1
                    supertrend.iloc[i] = final_lb.iloc[i]
                else:
                    trend.iloc[i] = -1
                    supertrend.iloc[i] = final_ub.iloc[i]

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
        data.loc[data["rsi"] < self.oversold, "signal"] = 1   # Buy on oversold dip
        data.loc[data["rsi"] > self.overbought, "signal"] = -1 # Exit / Sell on overbought surge
        data["signal"] = data["signal"].replace(0, np.nan).ffill().fillna(0)
        data["position"] = data["signal"].diff()
        return data
