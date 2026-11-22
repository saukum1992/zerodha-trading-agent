"""
Zerodha Trading Agent — Intraday (MIS) Trading Package.

Contains all intraday-specific trading logic:
- IntradayTradingAgent (continuous market loops, 15m candle evaluation, 15:15 MIS emergency square-off)
- IntradayRiskManager (2X MIS leverage margin allocation, ₹2,000 daily kill-switch, ₹600 trade risk cap)
- Intraday Strategies (SuperTrend, EMA Crossover, RSI Mean Reversion, Ensemble consensus)
- Event Risk Calendar & Corporate Action Blackouts
- Intraday Strategy Backtester
"""

from src.intraday.agent import IntradayTradingAgent, TradingAgent
from src.intraday.backtester import Backtester
from src.intraday.base_strategy import BaseStrategy
from src.intraday.events import check_macro_event_regime, is_corporate_action_blackout
from src.intraday.risk_manager import IntradayRiskManager, RiskManager
from src.intraday.strategies import (
    EMACrossoverStrategy,
    EnsembleMultiStrategy,
    RSIMeanReversionStrategy,
    SuperTrendStrategy,
)

__all__ = [
    "IntradayTradingAgent",
    "TradingAgent",
    "IntradayRiskManager",
    "RiskManager",
    "EMACrossoverStrategy",
    "EnsembleMultiStrategy",
    "RSIMeanReversionStrategy",
    "SuperTrendStrategy",
    "BaseStrategy",
    "Backtester",
    "check_macro_event_regime",
    "is_corporate_action_blackout",
]
