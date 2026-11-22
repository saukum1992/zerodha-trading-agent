import argparse

import pandas as pd

from src.strategy.backtester import Backtester
from src.strategy.data_loader import get_historical_candles
from src.strategy.strategies import (
    EMACrossoverStrategy,
    RSIMeanReversionStrategy,
    SuperTrendStrategy,
)


def run_backtest_cli(symbol: str = "M&M", period: str = "1y", interval: str = "1d"):
    print("\n" + "=" * 65)
    print(f"📈 RUNNING BACKTEST ENGINE: [{symbol}] | Period: {period} | Interval: {interval}")
    print("=" * 65)

    # 1. Fetch data
    try:
        df = get_historical_candles(symbol, period=period, interval=interval)
        start_date = pd.Timestamp(str(df.index[0])).date()
        end_date = pd.Timestamp(str(df.index[-1])).date()
        print(f"Fetched {len(df)} historical candles from {start_date} to {end_date}.")
    except Exception as e:
        print(f"Failed to fetch historical data: {e}")
        return

    # 2. Define strategies to compare
    strategies = [
        SuperTrendStrategy(period=10, multiplier=3.0),
        EMACrossoverStrategy(fast_period=9, slow_period=21),
        RSIMeanReversionStrategy(period=14, oversold=30.0, overbought=70.0),
    ]

    results = []
    for strat in strategies:
        backtester = Backtester(
            strategy=strat,
            initial_capital=100_000.0,  # ₹1,00,000 initial capital
            risk_per_trade_pct=0.02,  # 2% risk per trade
            stop_loss_pct=0.03,  # 3% SL
            target_pct=0.06,  # 6% Profit Target (1:2 R:R)
        )
        res = backtester.run(symbol, df)
        results.append(res)

    # 3. Print Strategy Comparison Table
    print("\n" + "=" * 65)
    print(f"{'Strategy':<25} | {'ROI %':<8} | {'Win Rate':<9} | {'Trades':<6} | {'Max DD %':<8}")
    print("-" * 65)
    for r in results:
        print(
            f"{r['strategy']:<25} | {r['roi_pct']:>6.2f}% | {r['win_rate']:>7.2f}% | {r['total_trades']:>6} | {r['max_drawdown_pct']:>7.2f}%"
        )
    print("=" * 65)

    # 4. Display Trade Log for the Best Strategy
    best_strategy = max(results, key=lambda x: x["roi_pct"])
    print(
        f"\n🏆 Best Performing Strategy: {best_strategy['strategy']} (ROI: {best_strategy['roi_pct']}%)"
    )
    print("\nRecent 5 Trades:")
    trades = best_strategy["trades"]
    if trades:
        for t in trades[-5:]:
            print(
                f" • Entry: {t.entry_date.date()} @ ₹{t.entry_price} -> Exit: {t.exit_date.date()} @ ₹{t.exit_price} | PnL: ₹{t.pnl:+,.2f} ({t.return_pct:+,.2f}%) [{t.reason}]"
            )
    else:
        print(" No trades executed in this period.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Zerodha Trading Agent Backtester")
    parser.add_argument(
        "--symbol",
        type=str,
        default="M&M",
        help="Stock symbol (e.g., M&M, INFY, RELIANCE, HEROMOTOCO)",
    )
    parser.add_argument(
        "--period", type=str, default="2y", help="Historical period: 6mo, 1y, 2y, 5y"
    )
    parser.add_argument(
        "--interval", type=str, default="1d", help="Candle interval: 1d, 1h, 15m, 5m"
    )
    args = parser.parse_args()

    run_backtest_cli(symbol=args.symbol, period=args.period, interval=args.interval)
