"""
Zerodha Trading Agent — Re-export Wrapper.

This module re-exports the Intraday Trading Agent from `src.intraday.agent`.
Maintained for backwards-compatibility with existing scripts and launch configurations.
"""

from src.intraday.agent import (
    DATA_DIR,
    NSE_HOLIDAYS_2024_2027,
    IntradayTradingAgent,
    TradingAgent,
)

__all__ = [
    "TradingAgent",
    "IntradayTradingAgent",
    "DATA_DIR",
    "NSE_HOLIDAYS_2024_2027",
]
