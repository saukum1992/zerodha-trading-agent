import argparse

import pandas as pd

from src.common.data_loader import get_historical_candles
from src.intraday.backtester import IntradayBacktester
from src.intraday.strategies import (
    EMACrossoverStrategy,
    EnsembleMultiStrategy,
    RSIMeanReversionStrategy,
    SuperTrendStrategy,
)


def run_backtest_cli(symbol: str = "M&M", period: str = "60d", interval: str = "15m"):
    print("\n" + "=" * 80)
    print(
        f"📈 15-MINUTE INTRADAY WALK-FORWARD BACKTEST: [{symbol}] | Period: {period} | Interval: {interval}"
    )
    print("   Engine: MIS Leverage (2.0x) | ATR SL/TP | Midday Blackout | 15:15 MIS Square-Off | Indian Taxes")
    print("=" * 80)

    # 1. Fetch 15m intraday data
    try:
        df = get_historical_candles(symbol, period=period, interval=interval)
        start_date = pd.Timestamp(str(df.index[0])).strftime("%Y-%m-%d %H:%M")
        end_date = pd.Timestamp(str(df.index[-1])).strftime("%Y-%m-%d %H:%M")
        print(f"Fetched {len(df)} 15m candles from {start_date} to {end_date}.")
    except Exception as e:
        print(f"Failed to fetch historical data: {e}")
        return

    # 2. Define strategies to compare
    strategies = [
        SuperTrendStrategy(period=10, multiplier=3.0),
        EMACrossoverStrategy(fast_period=9, slow_period=21),
        RSIMeanReversionStrategy(period=14, oversold=30.0, overbought=70.0),
        EnsembleMultiStrategy(),
    ]

    results = []
    for strat in strategies:
        backtester = IntradayBacktester(
            strategy=strat,
            initial_capital=100_000.0,
            max_open_positions=3,
            mis_leverage_multiplier=2.0,
            slippage_pct=0.0005,  # 0.05% slippage each side
            atr_sl_multiplier=1.2,
            atr_tp_multiplier=2.0,
            use_trailing_sl=True,
            use_time_stop=True,
            use_closed_candles=True,
        )
        res = backtester.run(symbol, df)
        results.append(res)

    # 3. Print Strategy Comparison Table
    print("\n" + "=" * 88)
    print(
        f"{'Strategy':<22} | {'Gross P&L':<11} | {'Charges':<9} | {'Net P&L':<11} | {'ROI %':<7} | {'Win Rate':<8} | {'Trades':<6} | {'Max DD %':<8}"
    )
    print("-" * 88)
    for r in results:
        print(
            f"{r['strategy']:<22} | {r['gross_pnl']:>+10,.2f} | {r['total_charges']:>8,.2f} | {r['total_pnl']:>+10,.2f} | {r['roi_pct']:>6.2f}% | {r['win_rate']:>6.1f}% | {r['total_trades']:>6} | {r['max_drawdown_pct']:>7.2f}%"
        )
    print("=" * 88)

    # 4. Display Trade Log for the Best Strategy
    best_strategy = max(results, key=lambda x: x["total_pnl"])
    print(
        f"\n🏆 Best Performing Intraday Strategy: {best_strategy['strategy']} (Net PnL: ₹{best_strategy['total_pnl']:+,.2f} | ROI: {best_strategy['roi_pct']}%)"
    )
    trades = best_strategy["trades"]
    if trades:
        print(f"\nRecent Completed Intraday Trades (Showing last {min(5, len(trades))} of {len(trades)}):")
        for t in trades[-5:]:
            e_str = t.entry_date.strftime("%m-%d %H:%M") if hasattr(t.entry_date, "strftime") else str(t.entry_date)
            x_str = t.exit_date.strftime("%m-%d %H:%M") if hasattr(t.exit_date, "strftime") else str(t.exit_date)
            print(
                f" • [{e_str} -> {x_str}] Qty: {t.quantity:<4} @ ₹{t.entry_price:<7.2f} -> ₹{t.exit_price:<7.2f} | Gross: ₹{t.gross_pnl:+,.2f} | Taxes: ₹{t.charges:,.2f} | Net: ₹{t.net_pnl:+,.2f} ({t.r_multiple:+.2f}R) [{t.reason}]"
            )
    else:
        print(" No intraday trades executed in this period.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Zerodha Trading Agent 15m Intraday Backtester")
    parser.add_argument(
        "--symbol",
        type=str,
        default="M&M",
        help="Stock symbol (e.g., M&M, INFY, RELIANCE, TCS)",
    )
    parser.add_argument(
        "--period", type=str, default="60d", help="Historical period: 30d, 60d"
    )
    parser.add_argument(
        "--interval", type=str, default="15m", help="Candle interval: 15m, 5m"
    )
    args = parser.parse_args()

    run_backtest_cli(symbol=args.symbol, period=args.period, interval=args.interval)
