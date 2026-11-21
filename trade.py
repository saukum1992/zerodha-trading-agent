#!/usr/bin/env python
"""
Zerodha Trading Agent — Simple Human-Friendly Runner (trade.py)

Usage:
  python trade.py scan         Scan all stocks in stocks.md (Strategy + News)
  python trade.py live         Start continuous live market loop (9:15 AM - 3:30 PM)
  python trade.py test         Run immediate test cycle (works off-market / weekends)
  python trade.py report       Generate 7-day paper trading performance report
  python trade.py portfolio    View Zerodha account funds, margins & stock holdings
  python trade.py news         View Indian market news & watchlist sentiment
  python trade.py backtest     Run backtest on a stock (e.g. python trade.py backtest M&M)
"""

import sys
from src import config
from src.agent import TradingAgent

def show_help():
    print("""
=============================================================================
🤖 ZERODHA TRADING AGENT — SIMPLE COMMAND RUNNER
=============================================================================
All settings are configured in: config.toml

Available Commands:
  python trade.py scan         Scan all watchlist stocks (Ensemble Strategy + News)
  python trade.py live         Start automated continuous trading loop
  python trade.py test         Instant test trade cycle (works anytime/weekends)
  python trade.py report       View 7-day performance report & trade ledger
  python trade.py portfolio    Check Zerodha cash, margins & stock holdings
  python trade.py news         View live macroeconomic market news & sentiment
  python trade.py backtest     Run backtest on a stock (e.g. python trade.py backtest M&M)
=============================================================================
""")

def cmd_scan():
    print(f"\n[Config] Mode: {config.TRADING_MODE} | Strategy: {config.STRATEGY.upper()} | Timeframe: {config.CANDLE_INTERVAL} | News Gate: {config.USE_NEWS_FILTER}")
    stocks = config.load_watchlist_from_file()
    agent = TradingAgent(
        strategy_name=config.STRATEGY,
        watchlist=stocks,
        mode=config.TRADING_MODE,
        interval=config.CANDLE_INTERVAL,
        period=config.LOOKBACK_PERIOD,
        use_news_filter=config.USE_NEWS_FILTER
    )
    agent.scan_watchlist(with_news=config.USE_NEWS_FILTER)

def cmd_live():
    print(f"\n[Config] Starting LIVE LOOP in {config.TRADING_MODE} mode with {config.STRATEGY.upper()} strategy.")
    print(f"         Timeframe: {config.CANDLE_INTERVAL} | Poll: {config.POLL_INTERVAL_SEC}s | News Gate: {config.USE_NEWS_FILTER}")
    stocks = config.load_watchlist_from_file()
    agent = TradingAgent(
        strategy_name=config.STRATEGY,
        watchlist=stocks,
        mode=config.TRADING_MODE,
        interval=config.CANDLE_INTERVAL,
        period=config.LOOKBACK_PERIOD,
        use_news_filter=config.USE_NEWS_FILTER
    )
    agent.run_continuous_loop(poll_interval_seconds=config.POLL_INTERVAL_SEC, ignore_hours=False)

def cmd_test():
    print(f"\n[Config] Running instant evaluation cycle in {config.TRADING_MODE} mode (bypasses market hours)...")
    stocks = config.load_watchlist_from_file()
    agent = TradingAgent(
        strategy_name=config.STRATEGY,
        watchlist=stocks,
        mode=config.TRADING_MODE,
        interval=config.CANDLE_INTERVAL,
        period=config.LOOKBACK_PERIOD,
        use_news_filter=config.USE_NEWS_FILTER
    )
    agent.run_cycle(ignore_hours=True)

def cmd_report():
    from report import generate_report
    generate_report()

def cmd_portfolio():
    from src.fetch_holdings import fetch_account_and_holdings
    fetch_account_and_holdings()

def cmd_news():
    from src.news.run_news import display_market_news, display_watchlist_news
    display_market_news()
    stocks = config.load_watchlist_from_file()
    display_watchlist_news(stocks)

def cmd_backtest(symbol: str = "M&M"):
    from src.strategy.run_backtest import run_backtest_cli
    print(f"\nRunning backtest on {symbol} across 2 years...")
    run_backtest_cli(symbol=symbol, period="2y", interval="1d")

def main():
    if len(sys.argv) < 2:
        # Default action when run without arguments is scan
        cmd_scan()
        return

    command = sys.argv[1].lower().strip()

    if command in ("scan", "check"):
        cmd_scan()
    elif command in ("live", "start", "run"):
        cmd_live()
    elif command in ("test", "now"):
        cmd_test()
    elif command in ("report", "stats", "performance"):
        cmd_report()
    elif command in ("portfolio", "funds", "holdings", "account"):
        cmd_portfolio()
    elif command in ("news", "sentiment"):
        cmd_news()
    elif command in ("backtest", "bt"):
        symbol = sys.argv[2] if len(sys.argv) > 2 else "M&M"
        cmd_backtest(symbol)
    elif command in ("help", "-h", "--help"):
        show_help()
    else:
        print(f"\nUnknown command: '{command}'")
        show_help()

if __name__ == "__main__":
    main()
