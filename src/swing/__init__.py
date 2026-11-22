"""
Zerodha Trading Agent — Swing / Long-Term Momentum Package.

Executes a Stan Weinstein / Mark Minervini inspired Stage 2 Momentum Trend-Following
system on daily candles ('1d') using delivery equity (CNC) orders and a strictly
segregated capital budget.
"""

from src.swing.portfolio_manager import (
    SwingPortfolioManager,
    calculate_indian_delivery_charges,
)
from src.swing.swing_engine import SwingTradingEngine

__all__ = [
    "SwingTradingEngine",
    "SwingPortfolioManager",
    "calculate_indian_delivery_charges",
]
