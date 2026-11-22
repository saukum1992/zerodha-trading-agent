import argparse

import pandas as pd

from src.common import config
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
    print(
        "   Engine: MIS Leverage (2.0x) | ATR SL/TP | Midday Blackout | 15:15 MIS Square-Off | Indian Taxes"
    )
    print("=" * 80)

    # 1. Fetch 15m intraday data
    try:
        df = get_historical_candles(symbol, period=period, interval=interval)
        start_date = pd.Timestamp(str(df.index[0])).strftime("%Y-%m-%d %H:%M")
        end_date = pd.Timestamp(str(df.index[-1])).strftime("%Y-%m-%d %H:%M")
        print(f"Fetched {len(df)} 15m candles from {start_date} to {end_date}.")
    except Exception as e:
        print(f"Failed to fetch historical data for {symbol}: {e}")
        return None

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
        print(
            f"\nRecent Completed Intraday Trades (Showing last {min(5, len(trades))} of {len(trades)}):"
        )
        for t in trades[-5:]:
            e_str = (
                t.entry_date.strftime("%m-%d %H:%M")
                if hasattr(t.entry_date, "strftime")
                else str(t.entry_date)
            )
            x_str = (
                t.exit_date.strftime("%m-%d %H:%M")
                if hasattr(t.exit_date, "strftime")
                else str(t.exit_date)
            )
            print(
                f" • [{e_str} -> {x_str}] Qty: {t.quantity:<4} @ ₹{t.entry_price:<7.2f} -> ₹{t.exit_price:<7.2f} | Gross: ₹{t.gross_pnl:+,.2f} | Taxes: ₹{t.charges:,.2f} | Net: ₹{t.net_pnl:+,.2f} ({t.r_multiple:+.2f}R) [{t.reason}]"
            )
    else:
        print(" No intraday trades executed in this period.")

    return best_strategy


def run_batch_backtest_cli(
    stocks: list[str] | None = None, period: str = "60d", interval: str = "15m"
):
    """
    Runs the 15-minute walk-forward intraday backtester across all stocks in stocks.md.
    Evaluates individual asset expectancy, statutory transaction charges, and cross-sectional watchlist performance.
    """
    if stocks is None:
        stocks = config.load_watchlist_from_file()

    print("\n" + "=" * 115)
    print(
        f"📊 WATCHLIST 15-MINUTE INTRADAY WALK-FORWARD BACKTEST ({len(stocks)} Stocks | Period: {period} | Interval: {interval})"
    )
    print(
        "   Engine: MIS Leverage (2.0x) | ATR SL/TP | Midday Blackout | 15:15 MIS Square-Off | Indian Statutory Taxes"
    )
    print("=" * 115)

    sector_map = config.load_watchlist_sectors()
    batch_results = []

    strategies_classes = [
        SuperTrendStrategy(period=10, multiplier=3.0),
        EMACrossoverStrategy(fast_period=9, slow_period=21),
        RSIMeanReversionStrategy(period=14, oversold=30.0, overbought=70.0),
        EnsembleMultiStrategy(),
    ]

    for sym in stocks:
        try:
            df = get_historical_candles(sym, period=period, interval=interval)
            if df is None or len(df) < 50:
                print(
                    f"⚠️  {sym:<12} | Skipped: Insufficient candle history ({len(df) if df is not None else 0} bars)."
                )
                continue

            strat_runs = []
            for strat in strategies_classes:
                bt = IntradayBacktester(
                    strategy=strat,
                    initial_capital=100_000.0,
                    max_open_positions=3,
                    mis_leverage_multiplier=2.0,
                    slippage_pct=0.0005,
                    atr_sl_multiplier=1.2,
                    atr_tp_multiplier=2.0,
                    use_trailing_sl=True,
                    use_time_stop=True,
                    use_closed_candles=True,
                )
                res = bt.run(sym, df)
                strat_runs.append(res)

            best_res = max(strat_runs, key=lambda x: x["total_pnl"])
            ensemble_res = next(
                (r for r in strat_runs if "Ensemble" in r["strategy"]), strat_runs[-1]
            )
            sec = sector_map.get(sym, "General")

            batch_results.append(
                {
                    "symbol": sym,
                    "sector": sec,
                    "best_strategy": best_res["strategy"],
                    "trades": best_res["total_trades"],
                    "win_rate": best_res["win_rate"],
                    "gross_pnl": best_res["gross_pnl"],
                    "charges": best_res["total_charges"],
                    "net_pnl": best_res["total_pnl"],
                    "roi_pct": best_res["roi_pct"],
                    "profit_factor": best_res["profit_factor"],
                    "max_drawdown_pct": best_res["max_drawdown_pct"],
                    "ensemble_net_pnl": ensemble_res["total_pnl"],
                    "ensemble_trades": ensemble_res["total_trades"],
                }
            )
            print(
                f" ✓ Processed {sym:<12} | Best: {best_res['strategy']:<18} | Net: ₹{best_res['total_pnl']:>+9,.2f} | Trades: {best_res['total_trades']:<3} | Win: {best_res['win_rate']:>5.1f}%"
            )
        except Exception as e:
            print(f"❌ Failed to backtest {sym}: {e}")

    if not batch_results:
        print("No stocks were successfully backtested.")
        return

    # Sort results by Net P&L descending
    batch_results.sort(key=lambda x: x["net_pnl"], reverse=True)

    # Print Summary Table
    print("\n" + "=" * 115)
    print(
        f"{'Symbol':<12} | {'Sector':<26} | {'Best Strategy':<18} | {'Trades':<6} | {'Win %':<6} | {'Gross P&L':<11} | {'Charges':<9} | {'Net P&L':<11} | {'Edge Status':<12}"
    )
    print("-" * 115)
    for r in batch_results:
        edge_tag = "Positive ✅" if r["net_pnl"] > 0 else "Negative ❌"
        sec_trunc = (r["sector"][:24] + "..") if len(r["sector"]) > 26 else r["sector"]
        print(
            f"{r['symbol']:<12} | {sec_trunc:<26} | {r['best_strategy']:<18} | {r['trades']:>6} | {r['win_rate']:>5.1f}% | {r['gross_pnl']:>+10,.2f} | {r['charges']:>8,.2f} | {r['net_pnl']:>+10,.2f} | {edge_tag:<12}"
        )
    print("=" * 115)

    # Watchlist Aggregate Performance
    total_trades_all = sum(r["trades"] for r in batch_results)
    total_gross_all = sum(r["gross_pnl"] for r in batch_results)
    total_charges_all = sum(r["charges"] for r in batch_results)
    total_net_all = sum(r["net_pnl"] for r in batch_results)
    pos_count = sum(1 for r in batch_results if r["net_pnl"] > 0)
    neg_count = sum(1 for r in batch_results if r["net_pnl"] <= 0)

    print("\n" + "=" * 80)
    print("📊 WATCHLIST PORTFOLIO AGGREGATE SUMMARY (15m Intraday MIS Walk-Forward):")
    print("=" * 80)
    print(f"Total Stocks Evaluated       : {len(batch_results)} / {len(stocks)}")
    print(f"Total Intraday Trades Executed: {total_trades_all}")
    print(f"Gross Portfolio Realized P&L : INR {total_gross_all:+,.2f}")
    print(
        f"Total Statutory Frictions    : -INR {total_charges_all:,.2f} (STT + Zerodha Brokerage + GST + Stamp)"
    )
    print(f"Net Portfolio Realized P&L   : INR {total_net_all:+,.2f}")
    print(
        f"Positive-Edge Symbols        : {pos_count} / {len(batch_results)} ({pos_count / len(batch_results) * 100:.1f}%)"
    )
    print(
        f"Negative-Edge Symbols        : {neg_count} / {len(batch_results)} ({neg_count / len(batch_results) * 100:.1f}%)"
    )
    print("-" * 80)
    print("\n!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!")
    print("⚠️  QUANTITATIVE EXPECTANCY & RISK GOVERNANCE DIRECTIVE:")
    print("   Raw intraday trend-following on 15m intervals experiences severe statutory cost")
    print(
        "   friction drag (~₹65-₹68 per trade) and choppy whipsaws when forced to square off at 15:15."
    )
    print(
        "   Live capital deployment MUST remain disabled until >= 30 verified closed paper trades"
    )
    print("   demonstrate statistical significance under multi-filter conviction scoring.")
    print("!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Zerodha Trading Agent 15m Intraday Backtester")
    parser.add_argument(
        "--symbol",
        type=str,
        default="ALL",
        help="Stock symbol (e.g., M&M, INFY, RELIANCE, TCS) or 'ALL' for entire stocks.md watchlist",
    )
    parser.add_argument("--period", type=str, default="60d", help="Historical period: 30d, 60d")
    parser.add_argument("--interval", type=str, default="15m", help="Candle interval: 15m, 5m")
    args = parser.parse_args()

    if args.symbol.upper() in ("ALL", "WATCHLIST", "STOCKS"):
        run_batch_backtest_cli(period=args.period, interval=args.interval)
    else:
        run_backtest_cli(symbol=args.symbol, period=args.period, interval=args.interval)
