"""
Zerodha Trading Agent — Shared Common Services Package.

Foundation modules imported by both Intraday (MIS) and Swing (CNC) engines:
- auth: Zerodha Kite Connect login & automated session manager
- config: Master TOML configuration, watchlist parser, and sector map
- data_loader: Historical & real-time candle data loader, token cache, and aliases
- indicators: Quantitative indicators (ADX, ATR, VWAP, RVol, RS, statutory fees)
- market_regime: Macro NIFTY 50 regime detector & India VIX governor
- order_manager: Kite order execution gateway, tick snapping, and broker reconciliation
- news: Financial RSS news sentiment analyzer & direct NSE regulatory filings
- alerts: Telegram notification service and remote control handler
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.common.auth import get_kite_client

from src.common import config
from src.common.alerts.telegram_notifier import TelegramNotifier, send_telegram_alert
from src.common.data_loader import (
    SYMBOL_ALIASES,
    get_historical_candles,
    get_instrument_token_map,
)
from src.common.indicators import (
    calculate_adx,
    calculate_atr,
    calculate_indian_market_charges,
    calculate_relative_strength,
    calculate_relative_volume,
    calculate_vwap,
)
from src.common.market_regime import MarketRegimeDetector
from src.common.news.news_fetcher import fetch_market_news, fetch_stock_news
from src.common.news.nse_disclosures import check_symbol_regulatory_flags
from src.common.order_manager import OrderManager

__all__ = [
    "config",
    "get_kite_client",
    "get_historical_candles",
    "get_instrument_token_map",
    "SYMBOL_ALIASES",
    "calculate_adx",
    "calculate_atr",
    "calculate_vwap",
    "calculate_relative_volume",
    "calculate_relative_strength",
    "calculate_indian_market_charges",
    "MarketRegimeDetector",
    "OrderManager",
    "TelegramNotifier",
    "send_telegram_alert",
    "fetch_stock_news",
    "fetch_market_news",
    "check_symbol_regulatory_flags",
]


def __getattr__(name: str):
    if name == "get_kite_client":
        from src.common.auth import get_kite_client

        return get_kite_client
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")
