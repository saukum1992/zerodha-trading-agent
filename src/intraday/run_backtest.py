import argparse
from pathlib import Path
from typing import Any

import pandas as pd

from src.common import config
from src.common.data_loader import get_historical_candles
from src.intraday.backtester import IntradayBacktester
from src.intraday.portfolio_backtester import (
    PortfolioBacktester,
    split_watchlist_dfs_by_time,
)
from src.intraday.strategies import (
    EMACrossoverStrategy,
    EnsembleMultiStrategy,
    RSIMeanReversionStrategy,
    SuperTrendStrategy,
)

DATA_BACKTEST_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "backtest"


def run_backtest_cli(symbol: str = "M&M", period: str = "60d", interval: str = "15m"):
    """
    Runs single-asset 15-minute intraday walk-forward backtest comparing 4 strategies.
    Preserves backward compatibility for individual stock research.
    """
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
        f"\n🏆 Best Performing Intraday Strategy on {symbol}: {best_strategy['strategy']} (Net PnL: ₹{best_strategy['total_pnl']:+,.2f} | ROI: {best_strategy['roi_pct']}%)"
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


def run_portfolio_backtest_cli(
    stocks: list[str] | None = None,
    period: str = "60d",
    interval: str = "15m",
    train_ratio: float = 0.60,
    initial_capital: float = 100_000.0,
) -> dict[str, Any]:
    """
    Runs the full-portfolio shared-capital chronological walk-forward backtest across stocks.md:
      - Unified capital and buying power across all stocks
      - Identical live pre-trade gate parity (VWAP, ADX, RVol, Turnover, Macro, VIX, Sector, Conglomerate)
      - Out-of-sample evaluation: Freezes parameters on Train (60%), strictly reports on Test (40%)
      - Evaluates all 4 strategies independently across the entire portfolio (zero cherry-picking)
      - Exports structured reports to data/backtest/
    """
    if stocks is None:
        stocks = config.load_watchlist_from_file()

    print("\n" + "=" * 115)
    print(
        f"📊 SHARED-CAPITAL INTRADAY PORTFOLIO WALK-FORWARD BACKTEST ({len(stocks)} Stocks | Period: {period} | Interval: {interval})"
    )
    print(
        f"   Portfolio Budget: ₹{initial_capital:,.0f} | MIS Leverage: 2.0x | Split: {int(train_ratio * 100)}% Train / {int((1 - train_ratio) * 100)}% Out-of-Sample Test"
    )
    print(
        "   Live Gates Replayed: Macro Regime, VIX Governor, VWAP, ADX, RVol, Turnover, Sector & Conglomerate Caps"
    )
    print("=" * 115)

    # 1. Fetch benchmark (NIFTY 50) and VIX data
    benchmark_df = None
    vix_df = None
    try:
        benchmark_df = get_historical_candles("NIFTY 50", period=period, interval=interval)
        print(f" ✓ Benchmark (NIFTY 50): {len(benchmark_df)} candles loaded.")
    except Exception as e:
        print(f"⚠️  Could not load NIFTY 50 benchmark: {e}")

    try:
        vix_df = get_historical_candles("INDIA VIX", period=period, interval=interval)
        print(f" ✓ Benchmark (INDIA VIX): {len(vix_df)} candles loaded.")
    except Exception as e:
        print(f"⚠️  Could not load INDIA VIX: {e}")

    # 2. Fetch candle data for all watchlist symbols
    watchlist_dfs: dict[str, pd.DataFrame] = {}
    print(f"\nLoading historical 15m candles for {len(stocks)} watchlist stocks...")
    for sym in stocks:
        try:
            df = get_historical_candles(sym, period=period, interval=interval)
            if df is not None and len(df) >= 20:
                watchlist_dfs[sym] = df
            else:
                print(
                    f"⚠️  {sym:<12} | Skipped: Insufficient candle history ({len(df) if df is not None else 0} bars)."
                )
        except Exception as e:
            print(f"❌ Failed to load candles for {sym}: {e}")

    if not watchlist_dfs:
        print("❌ Error: No valid historical candles available for portfolio backtest.")
        return {}

    print(f" ✓ Loaded {len(watchlist_dfs)} / {len(stocks)} symbols into portfolio pool.")

    # 3. Chronological Train / Out-of-Sample Test Partitioning
    _, out_sample_dfs = split_watchlist_dfs_by_time(watchlist_dfs, train_ratio=train_ratio)
    out_bench = None
    out_vix = None

    if benchmark_df is not None and not benchmark_df.empty:
        split_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0]
        out_bench = benchmark_df[benchmark_df.index >= split_dt]

    if vix_df is not None and not vix_df.empty:
        split_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0]
        out_vix = vix_df[vix_df.index >= split_dt]

    test_start = str(out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0])[:16]
    test_end = str(out_sample_dfs[list(out_sample_dfs.keys())[0]].index[-1])[:16]
    print(
        f"\n📅 Partitioning: In-Sample Training (to {test_start}) | Out-of-Sample Testing ({test_start} to {test_end})"
    )

    # 4. Evaluate each strategy independently on Out-of-Sample Test Data
    strategies_to_test = [
        EnsembleMultiStrategy(),
        SuperTrendStrategy(period=10, multiplier=3.0),
        EMACrossoverStrategy(fast_period=9, slow_period=21),
        RSIMeanReversionStrategy(period=14, oversold=30.0, overbought=70.0),
    ]

    oos_results = []
    for strat in strategies_to_test:
        bt = PortfolioBacktester(
            strategy=strat,
            initial_capital=initial_capital,
            daily_budget=initial_capital,
            max_open_positions=config.MAX_OPEN_POSITIONS,
            max_daily_trades=config.MAX_DAILY_TRADES,
            mis_leverage_multiplier=config.MIS_LEVERAGE_MULTIPLIER,
            max_risk_per_trade=config.MAX_RISK_PER_TRADE,
            max_daily_loss=config.MAX_DAILY_LOSS,
            max_daily_orders=30,
            max_sector_allocation=config.MAX_SECTOR_ALLOCATION,
            slippage_pct=config.PAPER_SLIPPAGE_PCT,
            atr_sl_multiplier=config.ATR_SL_MULTIPLIER,
            atr_tp_multiplier=config.ATR_TP_MULTIPLIER,
            use_trailing_sl=config.TRAILING_STOP_LOSS,
            use_time_stop=True,
            use_closed_candles=config.USE_CLOSED_CANDLES,
            use_vwap_filter=config.USE_VWAP_FILTER,
            use_adx_filter=config.USE_ADX_FILTER,
            adx_threshold=config.ADX_THRESHOLD,
            use_volume_filter=config.USE_VOLUME_FILTER,
            volume_multiplier=config.VOLUME_MULTIPLIER,
            use_market_regime=config.USE_MARKET_REGIME,
            min_conviction_score=config.MIN_CONVICTION_SCORE,
            sector_blacklist=config.SECTOR_BLACKLIST,
            sector_whitelist=config.SECTOR_WHITELIST,
            use_partial_profit=config.USE_PARTIAL_PROFIT,
            partial_tp_ratio=config.PARTIAL_TP_RATIO,
            atr_partial_tp_multiplier=config.ATR_PARTIAL_TP_MULTIPLIER,
            use_breakeven_lock=config.USE_BREAKEVEN_LOCK,
            breakeven_trigger_atr=config.BREAKEVEN_TRIGGER_ATR,
            breakeven_buffer_pct=config.BREAKEVEN_BUFFER_PCT,
            use_volatility_adjusted_targets=config.USE_VOLATILITY_ADJUSTED_TARGETS,
            volatility_target_band_cap=config.VOLATILITY_TARGET_BAND_CAP,
            time_of_day_target_decay=config.TIME_OF_DAY_TARGET_DECAY,
        )
        res = bt.run(out_sample_dfs, benchmark_df=out_bench, vix_df=out_vix)
        bt.export_results_to_disk(res)
        oos_results.append(res)

    # 5. Print Out-of-Sample Strategy Performance Table
    print("\n" + "=" * 125)
    print(
        "📈 OUT-OF-SAMPLE (TEST) PORTFOLIO PERFORMANCE SUMMARY (No Selection Bias | Full Statutory Fees & Slippage)"
    )
    print("=" * 125)
    print(
        f"{'Strategy':<24} | {'Trades':<6} | {'Win %':<6} | {'Profit Fac':<10} | {'Expectancy':<11} | {'Gross P&L':<11} | {'Charges':<9} | {'Net P&L':<11} | {'ROI %':<7} | {'Max DD %':<8} | {'Rejections'}"
    )
    print("-" * 125)
    for r in oos_results:
        print(
            f"{r['strategy']:<24} | {r['total_trades']:>6} | {r['win_rate']:>5.1f}% | {r['profit_factor']:>10.2f} | ₹{r['expectancy_per_trade']:>+9,.2f} | ₹{r['gross_pnl']:>+9,.2f} | ₹{r['total_charges']:>7,.2f} | ₹{r['total_pnl']:>+9,.2f} | {r['roi_pct']:>6.2f}% | {r['max_drawdown_pct']:>7.2f}% | {r['total_rejections']:>10}"
        )
    print("=" * 125)

    # 6. Detailed Analysis of the Primary Strategy (Ensemble Multi-Strategy)
    ensemble_res = oos_results[0]
    print(f"\n🔍 Detailed Diagnostic for Primary Production Strategy: [{ensemble_res['strategy']}]")
    print("-" * 75)
    print(
        f" • Out-of-Sample Realized Net P&L   : INR {ensemble_res['total_pnl']:+,.2f} ({ensemble_res['roi_pct']:+.2f}%)"
    )
    print(
        f" • Total Intraday Roundtrip Trades   : {ensemble_res['total_trades']} (Wins: {ensemble_res['winning_trades']}, Losses: {ensemble_res['losing_trades']})"
    )
    print(
        f" • Statutory Frictions Deducted      : INR {ensemble_res['total_charges']:,.2f} (Brokerage + STT + SEBI GST)"
    )
    print(
        f" • Execution Slippage Incurred       : INR {ensemble_res['total_slippage']:,.2f} (5 bps tick-snapped)"
    )
    print(
        f" • Net Expectancy per Trade          : INR {ensemble_res['expectancy_per_trade']:+,.2f}"
    )
    print(f" • Profit Factor                     : {ensemble_res['profit_factor']:.2f}")
    print(f" • Maximum Portfolio Drawdown        : {ensemble_res['max_drawdown_pct']:.2f}%")
    print(f" • Annualized Daily Sharpe Ratio     : {ensemble_res['annualized_sharpe']:.2f}")
    print(
        f" • Total Portfolio Turnover          : {ensemble_res['portfolio_turnover']:.2f}x capital"
    )
    print(f" • Candidates Screened & Rejected    : {ensemble_res['total_rejections']}")

    # Veto Rejection Breakdown
    rej_counts: dict[str, int] = {}
    for rj in ensemble_res["rejections"]:
        cat = rj.reason.split(" (")[0]
        rej_counts[cat] = rej_counts.get(cat, 0) + 1

    print("\n🛡️ Pre-Trade Risk Gate Rejections Breakdown (Top Veto Reasons):")
    for r_reason, count in sorted(rej_counts.items(), key=lambda x: x[1], reverse=True)[:8]:
        print(f" • {r_reason:<32}: {count:>4} candidate setup(s) blocked")

    # Segmented Breakdown
    seg = ensemble_res.get("segmented", {})
    if seg:
        v_norm = seg.get("vix_normal", {})
        v_high = seg.get("vix_high", {})
        print("\n🌐 Market Environment Segmentation:")
        print(
            f" • Normal Volatility (VIX <= 22)    : {v_norm.get('trades', 0)} trades | Net PnL: INR {v_norm.get('net_pnl', 0.0):+,.2f}"
        )
        print(
            f" • High Volatility (VIX > 22)       : {v_high.get('trades', 0)} trades | Net PnL: INR {v_high.get('net_pnl', 0.0):+,.2f}"
        )

    print("\n📁 Exported structured artifacts to data/backtest/:")
    print(f" • Trades CSV & JSON: {DATA_BACKTEST_DIR / 'trades_*.csv'}")
    print(f" • Pre-Trade Rejections CSV: {DATA_BACKTEST_DIR / 'rejections_*.csv'}")
    print(f" • Portfolio Equity Curve CSV: {DATA_BACKTEST_DIR / 'equity_curve_*.csv'}")
    print(f" • Daily P&L Series CSV: {DATA_BACKTEST_DIR / 'daily_pnl_*.csv'}")
    print(f" • Performance Summary JSON: {DATA_BACKTEST_DIR / 'summary_*.json'}")
    print("=" * 115)

    return {
        "oos_results": oos_results,
        "primary": ensemble_res,
        "symbols_count": len(watchlist_dfs),
    }


def run_batch_backtest_cli(
    stocks: list[str] | None = None, period: str = "60d", interval: str = "15m"
):
    """
    Main batch backtest entry point.
    Delegates to run_portfolio_backtest_cli to guarantee shared-capital simulation
    and honest out-of-sample walk-forward reporting without selection bias.
    """
    return run_portfolio_backtest_cli(stocks=stocks, period=period, interval=interval)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Zerodha Trading Agent Shared-Capital Portfolio Backtester"
    )
    parser.add_argument(
        "--symbol",
        type=str,
        default="ALL",
        help="Stock symbol (e.g., M&M, INFY, RELIANCE) or 'ALL' for entire stocks.md watchlist portfolio",
    )
    parser.add_argument(
        "--period", type=str, default="60d", help="Historical lookback period (e.g. 30d, 60d)"
    )
    parser.add_argument(
        "--interval", type=str, default="15m", help="Candle interval (e.g. 15m, 5m)"
    )
    parser.add_argument(
        "--capital", type=float, default=100_000.0, help="Initial portfolio capital budget"
    )
    parser.add_argument(
        "--train-ratio",
        type=float,
        default=0.60,
        help="In-sample training split ratio (default 0.60)",
    )
    args = parser.parse_args()

    if args.symbol.upper() in ("ALL", "WATCHLIST", "STOCKS", "PORTFOLIO"):
        run_portfolio_backtest_cli(
            period=args.period,
            interval=args.interval,
            train_ratio=args.train_ratio,
            initial_capital=args.capital,
        )
    else:
        run_backtest_cli(symbol=args.symbol, period=args.period, interval=args.interval)
