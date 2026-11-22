"""
RiskManager — Re-exported from src.intraday.risk_manager.
Maintained for backwards-compatibility with existing scripts and test harnesses.
"""

from src.intraday import risk_manager as _rm
from src.intraday.risk_manager import IntradayRiskManager, RiskManager

DATA_DIR = _rm.DATA_DIR

__all__ = ["RiskManager", "IntradayRiskManager", "DATA_DIR"]
