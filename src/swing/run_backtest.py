"""
CLI Runner for Deterministic Swing Momentum Backtesting.
Supports:
  1. Single-stock isolated swing backtest (e.g. python trade.py backtest AXISBANK)
  2. Chronological shared-capital multi-symbol portfolio walk-forward backtest across stocks.md
     (e.g. python trade.py backtest or python trade.py backtest ALL)
"""

from pathlib import Path
from typing import Any

import pandas as pd

from src.common import config
from src.common.data_loader import get_historical_candles
from src.intraday.portfolio_backtester import split_watchlist_dfs_by_time
from src.swing.backtester import SwingBacktester, SwingPortfolioBacktester

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "backtest" / "swing"


def run_swing_backtest_cli(
    symbol: str = "AXISBANK",
    period: str = "3y",
    interval: str = "1d",
    initial_capital: float | None = None,
    trail_requires_profit_pct: float | None = None,
    strategy_type: str | None = None,
) -> dict[str, Any] | None:
    """
    Runs single-asset deterministic Swing Momentum backtest on daily candles.
    Supports STAGE2_BREAKOUT, RSI2_MEAN_REVERSION, SECTOR_ROTATION, and MULTI_STRATEGY.
    """
    init_cap = (
        float(initial_capital)
        if initial_capital is not None
        else float(getattr(config, "SWING_CAPITAL_BUDGET", 20000.0))
    )
    strat = (
        str(strategy_type).upper()
        if strategy_type is not None
        else getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT").upper()
    )
    clean_sym = symbol.upper().strip()
    print("\n" + "=" * 95)
    print(
        f"📈 SWING MOMENTUM BACKTEST: [{clean_sym}] | Strategy: {strat} | Period: {period} | Timeframe: {interval}"
    )
    print("   Engine: Cash & Carry (CNC Delivery) | Dynamic Risk Stops & Targets | 20% Flat STCG")
    print(
        "⚠️  LIMITATION NOTICE: Survivorship & Selection Bias Present (Fixed Watchlist Evaluation)"
    )
    print("=" * 95)

    # 1. Fetch benchmark (NIFTY 50) and symbol candles
    try:
        benchmark_df = get_historical_candles("NIFTY 50", period=period, interval=interval)
    except Exception:
        benchmark_df = None

    try:
        df = get_historical_candles(clean_sym, period=period, interval=interval)
        if df is None or len(df) < 230:
            print(
                f"❌ Error: Insufficient daily candle history for {clean_sym} ({len(df) if df is not None else 0} bars). "
                f"Requires at least 230 daily bars (200-day SMA warm-up + 30-day minimum test window). Refusing to run."
            )
            return None
        start_date = pd.Timestamp(str(df.index[0])).strftime("%Y-%m-%d")
        end_date = pd.Timestamp(str(df.index[-1])).strftime("%Y-%m-%d")
        print(f" ✓ Loaded {len(df)} daily candles from {start_date} to {end_date}.")
    except Exception as e:
        print(f"❌ Failed to load historical data for {clean_sym}: {e}")
        return None

    # 2. Run Backtest
    trail_profit_hurdle = (
        float(trail_requires_profit_pct)
        if trail_requires_profit_pct is not None
        else float(getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.05))
    )
    tester = SwingBacktester(
        initial_capital=init_cap,
        trail_ema_period=int(config.SWING_TRAIL_EMA_PERIOD),
        trail_requires_profit_pct=trail_profit_hurdle,
        stop_loss_pct=float(config.SWING_STOP_LOSS_PCT),
        target_1_pct=float(config.SWING_TAKE_PROFIT_TARGET_1),
        target_2_pct=float(config.SWING_TAKE_PROFIT_TARGET_2),
        min_adx=float(config.SWING_MIN_ADX),
        min_rvol=float(config.SWING_MIN_RVOL),
        strategy_type=strat,
    )
    try:
        result = tester.run(clean_sym, df, benchmark_df=benchmark_df)
    except ValueError as ve:
        print(f"❌ Backtest Refused: {ve}")
        return None

    # 3. Print Results Summary
    pnl_sign = "+" if result["net_pnl"] >= 0 else ""
    post_sign = "+" if result["post_tax_pnl"] >= 0 else ""
    print("\n" + "=" * 95)
    print("📊 SWING STRATEGY PERFORMANCE SUMMARY")
    print("=" * 95)
    print(f"Strategy Engine            : {result.get('strategy_type', strat)} (CNC Delivery)")
    print(f"Initial Capital Allocated  : ₹{result['initial_capital']:,.2f}")
    print(f"Ending Equity              : ₹{result['ending_equity']:,.2f}")
    print(f"Gross P&L                  : ₹{result['gross_pnl']:+,.2f}")
    print(
        f"Statutory Delivery Charges : ₹{result['total_charges']:,.2f} (DP + STT + Turnover + GST)"
    )
    print(
        f"Net Pre-Tax P&L            : {pnl_sign}₹{result['net_pnl']:,.2f} ({pnl_sign}{result['roi_pct']:.2f}% ROI)"
    )
    print(f"Net Post-Tax P&L (20% STCG): {post_sign}₹{result['post_tax_pnl']:,.2f}")
    print(f"Total Closed Trades        : {result['total_trades']}")
    print(
        f"Winning Trades / Loss      : {result['winning_trades']} wins / {result['losing_trades']} losses"
    )
    print(f"Win Rate                   : {result['win_rate']:.1f}%")
    print(f"Profit Factor              : {result['profit_factor']:.2f}")
    print(f"Expectancy Per Trade       : ₹{result['expectancy_per_trade']:+,.2f}")
    print(f"Max Peak-to-Trough DD      : {result['max_drawdown_pct']:.2f}%")

    if result.get("benchmark_buy_and_hold_pct") is not None:
        b_ret = result["benchmark_buy_and_hold_pct"]
        b_sign = "+" if b_ret >= 0 else ""
        alpha = result.get("alpha_pct") or 0.0
        a_sign = "+" if alpha >= 0 else ""
        print(f"Benchmark (NIFTY 50 B&H)   : {b_sign}{b_ret:.2f}% ROI")
        print(f"Strategy Alpha vs Benchmark: {a_sign}{alpha:.2f}%")

    reg_break = result.get("regime_breakdown", {})
    if reg_break:
        print("\nMarket Regime Performance Breakdown:")
        for reg, rdata in reg_break.items():
            r_label = (
                "Bull Regime (NIFTY >= 200 SMA)"
                if reg == "BULL"
                else "Bear Regime (NIFTY < 200 SMA)"
            )
            print(
                f"  • {r_label:<32}: {rdata['trades']} trades | {rdata['win_rate']:.1f}% Win Rate | Net P&L: ₹{rdata['net_pnl']:+,.2f}"
            )

    if not result.get("sample_size_sufficient", True):
        print("\n" + "=" * 95)
        print(
            f"⚠️  INSUFFICIENT SAMPLE ({result['total_trades']} closed trades < 30 required hurdle)"
        )
        print(
            "    Statistical significance cannot be established. Profitability & edge verdicts suppressed."
        )
        print("=" * 95)
    else:
        print(f"Sample Size Verdict        : {result.get('sample_verdict', 'SUFFICIENT SAMPLE')}")
        print(f"Strategy Verdict           : {result.get('verdict', 'EVALUATED')}")
        print("=" * 95)

    # 4. Print Recent Completed Trades
    trades = result.get("trades", [])
    if trades:
        print(f"\nCompleted Swing Trades ({len(trades)}):")
        print("-" * 90)
        header = f"{'Entry Date':<11} | {'Exit Date':<11} | {'Qty':<4} | {'Buy':<8} | {'Sell':<8} | {'Days':<4} | {'Net P&L':<14} | {'Exit Reason'}"
        print(header)
        print("-" * 90)
        for t in trades[-10:]:
            e_str = str(t.entry_date)[:10]
            x_str = str(t.exit_date)[:10]
            sign = "+" if t.net_pnl >= 0 else ""
            pnl_str = f"{sign}₹{t.net_pnl:,.1f} ({sign}{t.roi_pct:.1f}%)"
            reason = (t.reason or "")[:28]
            print(
                f"{e_str:<11} | {x_str:<11} | {t.quantity:<4} | ₹{t.entry_price:<7.1f} | ₹{t.exit_price:<7.1f} | {t.holding_days:<4} | {pnl_str:<14} | {reason}"
            )
        print("-" * 90)
    else:
        print("No completed swing trades generated in this historical period.")

    return result


def run_swing_portfolio_backtest_cli(
    stocks: list[str] | None = None,
    period: str = "3y",
    interval: str = "1d",
    train_ratio: float = 0.60,
    initial_capital: float | None = None,
    trail_requires_profit_pct: float | None = None,
    strategy_type: str | None = None,
) -> dict[str, Any]:
    """
    Runs the full-portfolio shared-capital chronological walk-forward backtest across stocks.md:
      - Unified capital budget shared across watchlist stocks
      - Supports STAGE2_BREAKOUT, RSI2_MEAN_REVERSION, SECTOR_ROTATION, and MULTI_STRATEGY
      - Identical live pre-trade gate parity (Macro regime, Sector caps, Conglomerate caps, Portfolio risk cap)
      - Out-of-sample evaluation: Freezes parameters on Train (60%), strictly reports on Test (40%)
      - Exports structured reports to data/backtest/swing/
    """
    if stocks is None:
        stocks = config.load_watchlist_from_file()

    init_cap = (
        float(initial_capital)
        if initial_capital is not None
        else float(getattr(config, "SWING_CAPITAL_BUDGET", 20000.0))
    )
    strat = (
        str(strategy_type).upper()
        if strategy_type is not None
        else getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT").upper()
    )

    print("\n" + "=" * 115)
    print(
        f"📊 SHARED-CAPITAL SWING PORTFOLIO WALK-FORWARD BACKTEST ({len(stocks)} Stocks | Strategy: {strat} | Period: {period} | Interval: {interval})"
    )
    print(
        f"   Dedicated Swing Budget: ₹{init_cap:,.0f} | CNC Delivery (₹0 Brokerage) | Split: {int(train_ratio * 100)}% Train / {int((1 - train_ratio) * 100)}% Out-of-Sample Test"
    )
    print(
        f"   Live Gates Replayed: Macro Regime (NIFTY > 200 SMA), Sector Caps (Max {config.SWING_MAX_SECTOR_POSITIONS}), Conglomerate Caps (Max {config.SWING_MAX_CONGLOMERATE_POSITIONS}), {config.SWING_MAX_PORTFOLIO_RISK_PCT * 100:.1f}% Portfolio Risk Cap"
    )
    print(
        "   Tax Arbitrage Modeled: Flat 20.0% STCG under Section 111A vs 31.2% Speculative Business Income"
    )
    print(
        "⚠️  LIMITATION NOTICE: Survivorship & Selection Bias Present (Fixed Watchlist Evaluation without Reconstitution)"
    )
    print("=" * 115)

    # 1. Fetch benchmark (NIFTY 50)
    benchmark_df = None
    try:
        benchmark_df = get_historical_candles("NIFTY 50", period=period, interval=interval)
        print(f" ✓ Benchmark (NIFTY 50): {len(benchmark_df)} daily candles loaded.")
    except Exception as e:
        print(f"⚠️  Could not load NIFTY 50 benchmark: {e}")

    # 2. Fetch candle data for all watchlist symbols
    watchlist_dfs: dict[str, pd.DataFrame] = {}
    print(f"\nLoading historical daily candles for {len(stocks)} watchlist stocks...")
    for sym in stocks:
        try:
            df = get_historical_candles(sym, period=period, interval=interval)
            if df is not None and len(df) >= 230:
                watchlist_dfs[sym] = df
            else:
                print(
                    f"⚠️  {sym:<12} | Skipped: Insufficient candle history ({len(df) if df is not None else 0} bars < 230 required)."
                )
        except Exception as e:
            print(f"❌ Failed to load candles for {sym}: {e}")

    if not watchlist_dfs:
        print("❌ Error: No valid historical candles available for swing portfolio backtest.")
        return {}

    print(f" ✓ Loaded {len(watchlist_dfs)} / {len(stocks)} symbols into swing portfolio pool.")

    # 3. Chronological Train / Out-of-Sample Test Partitioning
    _, out_sample_dfs = split_watchlist_dfs_by_time(watchlist_dfs, train_ratio=train_ratio)

    test_start = str(out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0])[:10]
    test_end = str(out_sample_dfs[list(out_sample_dfs.keys())[0]].index[-1])[:10]
    print(
        f"\n📅 Partitioning: In-Sample Training (to {test_start}) | Out-of-Sample Testing ({test_start} to {test_end})"
    )

    # 4. Run Shared-Capital Simulation on Out-of-Sample Test Data
    trail_profit_hurdle = (
        float(trail_requires_profit_pct)
        if trail_requires_profit_pct is not None
        else float(getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.05))
    )
    tester = SwingPortfolioBacktester(
        initial_capital=init_cap,
        max_open_positions=int(config.SWING_MAX_POSITIONS),
        max_allocation_per_stock=float(config.SWING_MAX_ALLOCATION_PER_STOCK),
        max_sector_allocation=int(config.SWING_MAX_SECTOR_POSITIONS),
        max_conglomerate_allocation=int(config.SWING_MAX_CONGLOMERATE_POSITIONS),
        max_portfolio_risk_pct=float(getattr(config, "SWING_MAX_PORTFOLIO_RISK_PCT", 0.08)),
        max_daily_loss=float(getattr(config, "SWING_MAX_DAILY_LOSS", 1000.0)),
        trail_ema_period=int(config.SWING_TRAIL_EMA_PERIOD),
        trail_requires_profit_pct=trail_profit_hurdle,
        stop_loss_pct=float(config.SWING_STOP_LOSS_PCT),
        target_1_pct=float(config.SWING_TAKE_PROFIT_TARGET_1),
        target_2_pct=float(config.SWING_TAKE_PROFIT_TARGET_2),
        min_adx=float(config.SWING_MIN_ADX),
        min_rvol=float(config.SWING_MIN_RVOL),
        strategy_type=strat,
    )

    try:
        results = tester.run(out_sample_dfs, benchmark_df=benchmark_df)
    except ValueError as ve:
        print(f"❌ Backtest Refused: {ve}")
        return {}

    if "error" in results:
        print(f"❌ Error during simulation: {results['error']}")
        return {}

    # 5. Persist artifacts to data/backtest/swing/
    tester.export_results_to_disk(results, output_dir=DATA_DIR)

    # 6. Print Comprehensive Summary Table
    pnl_sign = "+" if results["net_pnl"] >= 0 else ""
    post_sign = "+" if results["post_tax_pnl"] >= 0 else ""
    print("\n" + "=" * 115)
    print("🏆 OUT-OF-SAMPLE SWING PORTFOLIO PERFORMANCE (SHARED CAPITAL | REALISTIC CNC EXECUTION)")
    print("=" * 115)
    print(f"Strategy Engine              : {results.get('strategy_type', strat)} (CNC Delivery)")
    print(f"Dedicated Portfolio Capital  : ₹{results['initial_capital']:,.2f}")
    print(f"Ending Portfolio Equity      : ₹{results['ending_equity']:,.2f}")
    print(f"Gross P&L                    : ₹{results['gross_pnl']:+,.2f}")
    print(
        f"Total Statutory CNC Charges  : ₹{results['total_charges']:,.2f} (Zero Brokerage, DP, STT, GST)"
    )
    print(
        f"Net Pre-Tax Portfolio P&L    : {pnl_sign}₹{results['net_pnl']:,.2f} ({pnl_sign}{results['roi_pct']:.2f}% ROI)"
    )
    print(f"Net Post-Tax P&L (20% STCG)  : {post_sign}₹{results['post_tax_pnl']:,.2f}")
    print(f"Total Out-of-Sample Trades   : {results['total_trades']}")
    print(
        f"Win Rate / Profit Factor     : {results['win_rate']:.1f}% | Profit Factor: {results['profit_factor']:.2f}"
    )
    print(f"Net Expectancy per Trade     : ₹{results['expectancy_per_trade']:+,.2f}")
    print(f"Annualized Sharpe Ratio      : {results['annualized_sharpe']:.2f}")
    print(f"Maximum Portfolio Drawdown   : {results['max_drawdown_pct']:.2f}%")
    print(f"Average Trade Holding Period : {results['avg_holding_days']:.1f} days")
    print(f"Total Candidate Rejections   : {results['total_rejections']}")

    if results.get("benchmark_buy_and_hold_pct") is not None:
        b_ret = results["benchmark_buy_and_hold_pct"]
        b_sign = "+" if b_ret >= 0 else ""
        alpha = results.get("alpha_pct") or 0.0
        a_sign = "+" if alpha >= 0 else ""
        print(f"Benchmark (NIFTY 50 B&H)     : {b_sign}{b_ret:.2f}% ROI")
        print(f"Strategy Alpha vs Benchmark  : {a_sign}{alpha:.2f}%")

    reg_break = results.get("regime_breakdown", {})
    if reg_break:
        print("\nMarket Regime Performance Breakdown:")
        for reg, rdata in reg_break.items():
            r_label = (
                "Bull Regime (NIFTY >= 200 SMA)"
                if reg == "BULL"
                else "Bear Regime (NIFTY < 200 SMA)"
            )
            print(
                f"  • {r_label:<32}: {rdata['trades']} trades | {rdata['win_rate']:.1f}% Win Rate | Net P&L: ₹{rdata['net_pnl']:+,.2f}"
            )

    strat_break = results.get("strategy_breakdown", {})
    if strat_break and len(strat_break) > 1:
        print("\nMulti-Strategy Performance Breakdown:")
        for st_name, sdata in strat_break.items():
            st_pnl = sdata.get("net_pnl", 0.0)
            st_sign = "+" if st_pnl >= 0 else ""
            print(
                f"  • {st_name:<24}: {sdata.get('trades', 0)} trades | {sdata.get('win_rate', 0.0):.1f}% Win Rate | Net P&L: {st_sign}₹{st_pnl:,.2f}"
            )

    if not results.get("sample_size_sufficient", True):
        print("\n" + "=" * 115)
        print(
            f"⚠️  INSUFFICIENT SAMPLE ({results['total_trades']} closed trades < 30 required hurdle)"
        )
        print(
            "    Statistical significance cannot be established. Strategy profitability / edge verdict suppressed."
        )
        print("=" * 115)
    else:
        print(
            f"Sample Size Verdict          : {results.get('sample_verdict', 'SUFFICIENT SAMPLE')}"
        )
        print(f"Strategy Verdict             : {results.get('verdict', 'EVALUATED')}")
        print("=" * 115)

    # Sector Breakdown
    sec_pnl = results.get("sector_pnl", {})
    if sec_pnl:
        print("\nSector P&L Breakdown:")
        for sec, pnl in sorted(sec_pnl.items(), key=lambda x: x[1], reverse=True):
            s_sign = "+" if pnl >= 0 else ""
            print(f"  • {sec:<35}: {s_sign}₹{pnl:,.2f}")

    # Display Recent Trades
    trades = results.get("trades", [])
    if trades:
        print(
            f"\nOut-of-Sample Completed Swing Trades (Showing last {min(10, len(trades))} of {len(trades)}):"
        )
        print("-" * 115)
        header = f"{'Symbol':<10} | {'Entry Date':<11} | {'Exit Date':<11} | {'Qty':<4} | {'Buy':<8} | {'Sell':<8} | {'Days':<4} | {'Net P&L':<14} | {'Exit Reason'}"
        print(header)
        print("-" * 115)
        for t in trades[-10:]:
            e_str = str(t.entry_date)[:10]
            x_str = str(t.exit_date)[:10]
            sign = "+" if t.net_pnl >= 0 else ""
            pnl_str = f"{sign}₹{t.net_pnl:,.1f} ({sign}{t.roi_pct:.1f}%)"
            reason = (t.reason or "")[:35]
            print(
                f"{t.symbol:<10} | {e_str:<11} | {x_str:<11} | {t.quantity:<4} | ₹{t.entry_price:<7.1f} | ₹{t.exit_price:<7.1f} | {t.holding_days:<4} | {pnl_str:<14} | {reason}"
            )
        print("-" * 115)

    print(f"\nStructured backtest results saved to: {DATA_DIR}")
    return results


def run_swing_strategy_comparison_cli(
    period: str = "3y",
    interval: str = "1d",
    stocks: list[str] | None = None,
    initial_capital: float | None = None,
    train_ratio: float = 0.60,
) -> dict[str, Any]:
    """
    Executes a head-to-head comparison across all 4 built-in swing strategies on identical market data:
      1. STAGE2_BREAKOUT     - Stan Weinstein / Mark Minervini Stage 2 Breakout
      2. RSI2_MEAN_REVERSION - Larry Connors RSI(2) Oversold Dip Buying
      3. SECTOR_ROTATION     - Leading Sector Relative Strength Momentum
      4. MULTI_STRATEGY      - Dynamic Multi-Model Ensemble
    """
    if stocks is None:
        stocks = config.load_watchlist_from_file()

    init_cap = (
        float(initial_capital)
        if initial_capital is not None
        else float(getattr(config, "SWING_CAPITAL_BUDGET", 20000.0))
    )

    print("\n" + "=" * 115)
    print(
        f"🏆 SWING MULTI-STRATEGY HEAD-TO-HEAD COMPARISON ({len(stocks)} Stocks | Dedicated Budget: ₹{init_cap:,.0f} | Period: {period})"
    )
    print(
        f"   Out-of-Sample Evaluation: Train {int(train_ratio * 100)}% / Test {int((1 - train_ratio) * 100)}% | CNC Delivery | 20% Flat STCG Tax"
    )
    print("=" * 115)

    # 1. Fetch benchmark (NIFTY 50)
    benchmark_df = None
    try:
        benchmark_df = get_historical_candles("NIFTY 50", period=period, interval=interval)
        print(f" ✓ Benchmark (NIFTY 50): {len(benchmark_df)} daily candles loaded.")
    except Exception as e:
        print(f"⚠️  Could not load NIFTY 50 benchmark: {e}")

    # 2. Fetch candle data for all watchlist symbols
    watchlist_dfs: dict[str, pd.DataFrame] = {}
    print(f"\nLoading historical daily candles for {len(stocks)} watchlist stocks...")
    for sym in stocks:
        try:
            df = get_historical_candles(sym, period=period, interval=interval)
            if df is not None and len(df) >= 230:
                watchlist_dfs[sym] = df
        except Exception:
            pass

    if not watchlist_dfs:
        print("❌ Error: No valid historical candles available for swing strategy comparison.")
        return {}

    print(f" ✓ Loaded {len(watchlist_dfs)} / {len(stocks)} symbols into swing portfolio pool.")

    # 3. Partition Out-of-Sample
    _, out_sample_dfs = split_watchlist_dfs_by_time(watchlist_dfs, train_ratio=train_ratio)
    test_start = str(out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0])[:10]
    test_end = str(out_sample_dfs[list(out_sample_dfs.keys())[0]].index[-1])[:10]
    print(f"📅 Out-of-Sample Test Window: {test_start} to {test_end}")

    strategies = ["STAGE2_BREAKOUT", "RSI2_MEAN_REVERSION", "SECTOR_ROTATION", "MULTI_STRATEGY"]
    strategy_results: dict[str, dict[str, Any]] = {}

    print("\nExecuting backtest across all 4 strategies on identical out-of-sample candles...")
    for strat in strategies:
        tester = SwingPortfolioBacktester(
            initial_capital=init_cap,
            max_open_positions=int(config.SWING_MAX_POSITIONS),
            max_allocation_per_stock=float(config.SWING_MAX_ALLOCATION_PER_STOCK),
            max_sector_allocation=int(config.SWING_MAX_SECTOR_POSITIONS),
            max_conglomerate_allocation=int(config.SWING_MAX_CONGLOMERATE_POSITIONS),
            max_portfolio_risk_pct=float(getattr(config, "SWING_MAX_PORTFOLIO_RISK_PCT", 0.08)),
            max_daily_loss=float(getattr(config, "SWING_MAX_DAILY_LOSS", 1000.0)),
            trail_ema_period=int(config.SWING_TRAIL_EMA_PERIOD),
            trail_requires_profit_pct=float(getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.05)),
            stop_loss_pct=float(config.SWING_STOP_LOSS_PCT),
            target_1_pct=float(config.SWING_TAKE_PROFIT_TARGET_1),
            target_2_pct=float(config.SWING_TAKE_PROFIT_TARGET_2),
            min_adx=float(config.SWING_MIN_ADX),
            min_rvol=float(config.SWING_MIN_RVOL),
            max_holding_days=int(getattr(config, "SWING_MAX_HOLDING_DAYS", 15)),
            max_extension_pct=float(getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10)),
            strategy_type=strat,
        )
        res = tester.run(out_sample_dfs, benchmark_df=benchmark_df)
        strategy_results[strat] = res

    # 4. Print Comparison Scorecard
    print("\n" + "=" * 115)
    print("📊 HEAD-TO-HEAD SWING STRATEGY COMPARISON SCORECARD")
    print("=" * 115)
    headers = [
        f"{'Strategy':<20}",
        f"{'ROI (%)':>9}",
        f"{'Net P&L (₹)':>13}",
        f"{'Post-Tax (₹)':>13}",
        f"{'Trades':>7}",
        f"{'Win Rate':>9}",
        f"{'Profit Fac':>11}",
        f"{'Max DD':>8}",
        f"{'Sharpe':>7}",
        f"{'Alpha vs NIFTY':>15}",
    ]
    print(" | ".join(headers))
    print("-" * 115)

    best_strat = None
    best_roi = -float("inf")

    for strat in strategies:
        r = strategy_results[strat]
        roi = r.get("roi_pct", 0.0)
        net_pnl = r.get("net_pnl", 0.0)
        post_tax = r.get("post_tax_pnl", 0.0)
        trades_cnt = r.get("total_trades", 0)
        wr = r.get("win_rate", 0.0)
        pf = r.get("profit_factor", 0.0)
        dd = r.get("max_drawdown_pct", 0.0)
        sharpe = r.get("annualized_sharpe", 0.0)
        alpha = r.get("alpha_pct", 0.0)

        roi_str = f"{roi:+.2f}%"
        pnl_str = f"₹{net_pnl:+,.2f}"
        tax_str = f"₹{post_tax:+,.2f}"
        wr_str = f"{wr:.1f}%"
        pf_str = f"{pf:.2f}"
        dd_str = f"{dd:.2f}%"
        sharpe_str = f"{sharpe:.2f}"
        alpha_str = f"{alpha:+.2f}%"

        row = [
            f"{strat:<20}",
            f"{roi_str:>9}",
            f"{pnl_str:>13}",
            f"{tax_str:>13}",
            f"{trades_cnt:>7}",
            f"{wr_str:>9}",
            f"{pf_str:>11}",
            f"{dd_str:>8}",
            f"{sharpe_str:>7}",
            f"{alpha_str:>15}",
        ]
        print(" | ".join(row))

        if roi > best_roi:
            best_roi = roi
            best_strat = strat

    print("=" * 115)
    if best_strat:
        print(f"⭐ TOP PERFORMING STRATEGY: {best_strat} (ROI: {best_roi:+.2f}%)")
    print("=" * 115)

    return strategy_results
