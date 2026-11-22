import argparse

from src.common import config
from src.intraday.agent import TradingAgent


def main():
    parser = argparse.ArgumentParser(
        description="Zerodha Algorithmic Trading Agent",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --scan                        # Single scan of watchlist without placing orders
  python main.py --strategy rsi --run-now      # Run one trading cycle immediately (ignores market hours)
  python main.py --loop --interval-sec 60      # Continuous live loop during market hours
  python main.py --strategy supertrend         # Run with SuperTrend strategy
        """,
    )
    parser.add_argument(
        "--strategy",
        type=str,
        default="ensemble",
        choices=["ensemble", "rsi", "supertrend", "ema"],
        help="Strategy to trade with: ensemble (default: all strategies running concurrently in consensus), rsi, supertrend, ema",
    )
    parser.add_argument(
        "--watchlist",
        type=str,
        default=None,
        help="Optional comma-separated stock symbols (overrides stocks.md)",
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="Only scan watchlist and print signals & news sentiment (does not execute orders)",
    )
    parser.add_argument(
        "--no-news",
        action="store_true",
        help="Disable news sentiment fetching during scan (faster technical-only scan)",
    )
    parser.add_argument(
        "--run-now",
        action="store_true",
        help="Run a single evaluation and execution cycle immediately (ignores market hours check)",
    )
    parser.add_argument(
        "--candle-interval",
        type=str,
        default="15m",
        choices=["5m", "15m", "30m", "1h", "1d"],
        help="Candle timeframe: 15m (default for intraday), 5m, 1h, 1d (for swing)",
    )
    parser.add_argument(
        "--period",
        type=str,
        default="1mo",
        help="Historical lookback window: 1mo (default), 3mo, 6mo, 1y, 2y",
    )
    parser.add_argument("--loop", action="store_true", help="Run continuously in a loop")
    parser.add_argument(
        "--interval-sec",
        type=int,
        default=60,
        help="Seconds to wait between scan cycles in loop mode (default: 60)",
    )

    args = parser.parse_args()
    if args.watchlist:
        stocks = [s.strip().upper() for s in args.watchlist.split(",") if s.strip()]
    else:
        stocks = config.load_watchlist_from_file()
        print(
            f"[Watchlist] Loaded {len(stocks)} stocks from stocks.md: {', '.join(stocks[:6])}{'...' if len(stocks) > 6 else ''}"
        )

    agent = TradingAgent(
        strategy_name=args.strategy,
        watchlist=stocks,
        mode=config.TRADING_MODE,
        interval=args.candle_interval,
        period=args.period,
    )

    if args.scan:
        print("\n[Mode] Read-Only Watchlist Scan (Strategy Signals & News Sentiment)")
        agent.scan_watchlist(with_news=not args.no_news)
    elif args.run_now:
        print("\n[Mode] Instant Cycle Execution")
        agent.run_cycle(ignore_hours=True)
    elif args.loop:
        agent.run_continuous_loop(poll_interval_seconds=args.interval_sec, ignore_hours=False)
    else:
        # Default behavior: run single cycle with real market hours check
        agent.run_cycle(ignore_hours=False)


if __name__ == "__main__":
    main()
