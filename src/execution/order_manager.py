"""
OrderManager — Re-exported from src.common.order_manager.
Maintained for backwards-compatibility with existing scripts and test harnesses.
"""

from src.common import order_manager as _om
from src.common.order_manager import OrderManager, snap_to_tick

DATA_DIR = _om.DATA_DIR

__all__ = ["OrderManager", "snap_to_tick", "DATA_DIR"]
