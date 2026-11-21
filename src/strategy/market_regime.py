import pandas as pd
from typing import Dict, Any
from src.strategy.data_loader import get_historical_candles
from src import config

class MarketRegimeDetector:
    """
    Macro Market Regime Detector & Volatility Governor.
    Analyzes:
      1. Benchmark index (^NSEI - NIFTY 50) on 15m candles to classify trend regime:
         - BULLISH: Nifty above EMA 9 & EMA 21 (Full risk allowed, long trades active)
         - NEUTRAL / SIDEWAYS: Nifty consolidating (Selective stock picking allowed)
         - BEARISH: Nifty trending down below EMA 9 & EMA 21 (Blocks long buying to prevent drawdown)
      2. India VIX (^INDIAVIX):
         - If VIX > VIX_THRESHOLD (e.g. 22.0), signals high market fear/volatility
           which prompts the agent to reduce daily budget by 50%.
    """
    def __init__(self, benchmark_symbol: str = "^NSEI", vix_symbol: str = config.VIX_SYMBOL):
        self.benchmark_symbol = benchmark_symbol
        self.vix_symbol = vix_symbol

    def get_vix(self) -> float:
        """
        Fetches latest India VIX (^INDIAVIX) value.
        """
        try:
            vix_df = get_historical_candles(self.vix_symbol, period="5d", interval="15m")
            if not vix_df.empty:
                return round(float(vix_df["Close"].iloc[-1]), 2)
        except Exception:
            pass
        return 0.0

    def detect_regime(self) -> Dict[str, Any]:
        """
        Evaluates the current macro trend of Nifty 50 and India VIX.
        """
        vix_val = self.get_vix() if config.USE_VIX_GOVERNOR else 0.0
        vix_high = bool(vix_val > config.VIX_THRESHOLD) if vix_val > 0 else False

        try:
            df = get_historical_candles(self.benchmark_symbol, period="5d", interval="15m")
            if df.empty or len(df) < 25:
                return {
                    "regime": "NEUTRAL",
                    "price": 0.0,
                    "change_pct": 0.0,
                    "allow_longs": True,
                    "vix": vix_val,
                    "vix_high": vix_high,
                    "reason": "Insufficient index data for regime calculation"
                }

            latest_close = float(df["Close"].iloc[-1])
            prev_close = float(df["Close"].iloc[-2])
            day_open = float(df["Open"].iloc[-1])

            # Calculate fast (9) and slow (21) EMAs on Nifty
            ema9 = df["Close"].ewm(span=9, adjust=False).mean().iloc[-1]
            ema21 = df["Close"].ewm(span=21, adjust=False).mean().iloc[-1]

            # 1-day change %
            change_pct = round(((latest_close - prev_close) / prev_close) * 100, 2)

            # Determine regime
            if latest_close >= ema9 and ema9 >= ema21:
                regime = "BULLISH"
                allow_longs = True
                reason = "NIFTY 50 in sustained uptrend (Close > EMA 9 > EMA 21)"
            elif latest_close <= ema9 and ema9 <= ema21:
                regime = "BEARISH"
                # If market is down more than -0.5% and below both EMAs, halt long buys
                allow_longs = False
                reason = "NIFTY 50 in intraday downtrend (Close < EMA 9 < EMA 21)"
            else:
                regime = "NEUTRAL"
                allow_longs = True
                reason = "NIFTY 50 in sideways consolidation / range"

            return {
                "regime": regime,
                "price": round(latest_close, 2),
                "change_pct": change_pct,
                "ema9": round(ema9, 2),
                "ema21": round(ema21, 2),
                "allow_longs": allow_longs,
                "vix": vix_val,
                "vix_high": vix_high,
                "reason": reason
            }
        except Exception as e:
            return {
                "regime": "NEUTRAL",
                "price": 0.0,
                "change_pct": 0.0,
                "allow_longs": True,
                "vix": vix_val,
                "vix_high": vix_high,
                "reason": f"Regime detection fallback: {e}"
            }
