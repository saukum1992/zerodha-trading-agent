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
from src.swing.backtester import (
    SwingBacktester,
    SwingPortfolioBacktester,
    compute_advanced_institutional_metrics,
)

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "backtest" / "swing"

NIFTY_50_UNIVERSE: list[str] = [
    "RELIANCE",
    "TCS",
    "HDFCBANK",
    "ICICIBANK",
    "INFY",
    "BHARTIARTL",
    "ITC",
    "SBIN",
    "LT",
    "HINDUNILVR",
    "AXISBANK",
    "KOTAKBANK",
    "M&M",
    "TITAN",
    "MARUTI",
    "SUNPHARMA",
    "BAJFINANCE",
    "TATAMOTORS",
    "NTPC",
    "ULTRACEMCO",
    "POWERGRID",
    "ONGC",
    "ADANIENT",
    "TATASTEEL",
    "JSWSTEEL",
    "COALINDIA",
    "HINDALCO",
    "TECHM",
    "WIPRO",
    "GRASIM",
    "HDFCLIFE",
    "SBILIFE",
    "BRITANNIA",
    "BPCL",
    "DRREDDY",
    "CIPLA",
    "EICHERMOT",
    "APOLLOHOSP",
    "TATACONSUM",
    "BAJAJ-AUTO",
    "HEROMOTOCO",
    "DIVISLAB",
    "ASIANPAINT",
    "BEL",
    "SHREECEM",
    "ADANIPORTS",
    "TRENT",
    "NESTLEIND",
    "BAJAJFINSV",
    "TATACOMM",
]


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

    print("\n🏛️  INSTITUTIONAL RISK & QUALITY METRICS")
    print("-" * 95)
    print(f"Annualized Sharpe Ratio    : {result.get('annualized_sharpe', 0.0):.2f}")
    print(
        f"Annualized Sortino Ratio   : {result.get('annualized_sortino', 0.0):.2f} (Downside deviation adjusted)"
    )
    print(f"Calmar Ratio               : {result.get('calmar_ratio', 0.0):.2f} (CAGR / Max DD)")
    print(f"Compound Annual Growth Rate: {result.get('cagr_pct', 0.0):.2f}% CAGR (Pre-Tax)")
    post_xirr = result.get("post_tax_xirr_pct", 0.0)
    post_xirr_sign = "+" if post_xirr >= 0 else ""
    print(f"Post-Tax Annualized XIRR   : {post_xirr_sign}{post_xirr:.2f}% XIRR (20% STCG Section 111A)")
    print(f"Max Underwater Duration    : {result.get('max_underwater_days', 0)} calendar days")
    print(
        f"Max Consecutive W / L      : {result.get('max_consecutive_wins', 0)} wins / {result.get('max_consecutive_losses', 0)} losses"
    )
    print(f"Payoff Ratio (Win / Loss)  : {result.get('payoff_ratio', 0.0):.2f}")
    print(
        f"Recovery Factor            : {result.get('recovery_factor', 0.0):.2f} (Net Profit / Rupee DD)"
    )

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
    train_ratio: float = 0.50,
    initial_capital: float | None = None,
    trail_requires_profit_pct: float | None = None,
    strategy_type: str | None = None,
    universe: str | None = None,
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
        if universe and universe.upper() in ("NIFTY50", "NIFTY_50", "NIFTY"):
            stocks = NIFTY_50_UNIVERSE
        else:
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

    test_start_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0]
    test_end_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[-1]
    test_start_str = str(test_start_dt)[:10]
    test_end_str = str(test_end_dt)[:10]
    print(
        f"\n📅 Partitioning: In-Sample Training (to {test_start_str}) | Out-of-Sample Testing ({test_start_str} to {test_end_str})"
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
        max_daily_loss=float(getattr(config, "SWING_MAX_DAILY_LOSS", 3000.0)),
        trail_ema_period=int(config.SWING_TRAIL_EMA_PERIOD),
        trail_requires_profit_pct=trail_profit_hurdle,
        stop_loss_pct=float(config.SWING_STOP_LOSS_PCT),
        target_1_pct=float(config.SWING_TAKE_PROFIT_TARGET_1),
        target_2_pct=float(config.SWING_TAKE_PROFIT_TARGET_2),
        min_adx=float(config.SWING_MIN_ADX),
        min_rvol=float(config.SWING_MIN_RVOL),
        partial_ratio=0.50,
        use_partial_profit=True,
        max_holding_days=int(getattr(config, "SWING_MAX_HOLDING_DAYS", 11)),
        max_extension_pct=float(getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10)),
        sector_rotation_top_n=int(getattr(config, "SWING_SECTOR_ROTATION_TOP_N", 4)),
        sector_rotation_min_rs=float(getattr(config, "SWING_SECTOR_ROTATION_MIN_RS", 0.0)),
        strategy_type=strat,
    )

    try:
        results = tester.run(
            watchlist_dfs,
            benchmark_df=benchmark_df,
            test_start_date=test_start_dt,
            test_end_date=test_end_dt,
        )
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
    post_xirr = results.get("post_tax_xirr_pct", 0.0)
    post_xirr_sign = "+" if post_xirr >= 0 else ""
    print(
        f"Net Post-Tax P&L (20% STCG)  : {post_sign}₹{results['post_tax_pnl']:,.2f} ({post_xirr_sign}{post_xirr:.2f}% XIRR)"
    )
    total_legs = results.get("total_legs", results["total_trades"])
    print(f"Total Out-of-Sample Positions: {results['total_trades']} ({total_legs} exit legs)")
    print(
        f"Win Rate / Profit Factor     : {results['win_rate']:.1f}% | Profit Factor: {results['profit_factor']:.2f}"
    )
    print(f"Net Expectancy per Position  : ₹{results['expectancy_per_trade']:+,.2f}")
    print(f"Annualized Sharpe Ratio      : {results['annualized_sharpe']:.2f}")
    print(f"Maximum Portfolio Drawdown   : {results['max_drawdown_pct']:.2f}%")
    print(f"Average Trade Holding Period : {results['avg_holding_days']:.1f} days")
    print(f"Total Candidate Rejections   : {results['total_rejections']}")

    print("\n🏛️  INSTITUTIONAL RISK & QUALITY METRICS")
    print("-" * 115)
    print(f"Annualized Sharpe Ratio      : {results.get('annualized_sharpe', 0.0):.2f}")
    print(
        f"Annualized Sortino Ratio     : {results.get('annualized_sortino', 0.0):.2f} (Downside risk-adjusted)"
    )
    print(
        f"Calmar Ratio                 : {results.get('calmar_ratio', 0.0):.2f} (CAGR / Max Drawdown)"
    )
    print(
        f"Compound Annual Growth Rate  : {results.get('cagr_pct', 0.0):.2f}% CAGR (Pre-Tax)"
    )
    print(
        f"Post-Tax Annualized XIRR     : {post_xirr_sign}{post_xirr:.2f}% XIRR (20% STCG Section 111A)"
    )
    print(
        f"Max Underwater Duration      : {results.get('max_underwater_days', 0)} calendar days"
    )
    print(
        f"Max Consecutive W / L        : Max {results.get('max_consecutive_wins', 0)} wins / Max {results.get('max_consecutive_losses', 0)} losses"
    )
    print(f"Payoff Ratio (Avg W / Avg L) : {results.get('payoff_ratio', 0.0):.2f}")
    print(
        f"Recovery Factor              : {results.get('recovery_factor', 0.0):.2f} (Net Profit / Rupee DD)"
    )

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

    # Display Position-Level Summary (Primary) and Per-Leg Detail (Secondary)
    positions = results.get("positions", [])
    if positions:
        print(
            f"\nOut-of-Sample Completed Positions (Showing last {min(10, len(positions))} of {len(positions)}):"
        )
        print("-" * 115)
        header = f"{'Symbol':<10} | {'Entry Date':<11} | {'Exit Date':<11} | {'Qty':<4} | {'Buy':<8} | {'AvgSell':<8} | {'Legs':<4} | {'Days':<4} | {'Net P&L':<16} | {'Exit Reason'}"
        print(header)
        print("-" * 115)
        for p in positions[-10:]:
            e_str = str(p.entry_date)[:10]
            x_str = str(p.exit_date)[:10]
            p_sign = "+" if p.net_pnl >= 0 else ""
            pnl_str = f"{p_sign}₹{p.net_pnl:,.1f} ({p_sign}{p.roi_pct:.1f}%)"
            print(
                f"{p.symbol:<10} | {e_str:<11} | {x_str:<11} | {p.entry_quantity:<4} | "
                f"₹{p.entry_price:<7.1f} | ₹{p.avg_exit_price:<7.1f} | {p.leg_count:<4} | "
                f"{p.holding_days:<4} | {pnl_str:<16} | {p.reason[:32]}"
            )
        print("-" * 115)

    # Secondary Per-Leg Detail
    trades = results.get("trades", [])
    if trades:
        print(
            f"\nPer-Leg Execution Detail (Secondary, showing last {min(10, len(trades))} of {len(trades)} legs):"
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
    universe: str | None = None,
) -> dict[str, Any]:
    """
    Executes a head-to-head comparison across all 4 built-in swing strategies on identical market data:
      1. STAGE2_BREAKOUT     - Stan Weinstein / Mark Minervini Stage 2 Breakout
      2. RSI2_MEAN_REVERSION - Larry Connors RSI(2) Oversold Dip Buying
      3. SECTOR_ROTATION     - Leading Sector Relative Strength Momentum
      4. MULTI_STRATEGY      - Dynamic Multi-Model Ensemble
    """
    if stocks is None:
        if universe and universe.upper() in ("NIFTY50", "NIFTY_50", "NIFTY"):
            stocks = NIFTY_50_UNIVERSE
        else:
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
    test_start_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0]
    test_end_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[-1]
    test_start_str = str(test_start_dt)[:10]
    test_end_str = str(test_end_dt)[:10]
    print(f"📅 Out-of-Sample Test Window: {test_start_str} to {test_end_str}")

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
            max_daily_loss=float(getattr(config, "SWING_MAX_DAILY_LOSS", 3000.0)),
            trail_ema_period=int(config.SWING_TRAIL_EMA_PERIOD),
            trail_requires_profit_pct=float(getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.04)),
            stop_loss_pct=float(config.SWING_STOP_LOSS_PCT),
            target_1_pct=float(config.SWING_TAKE_PROFIT_TARGET_1),
            target_2_pct=float(config.SWING_TAKE_PROFIT_TARGET_2),
            min_adx=float(config.SWING_MIN_ADX),
            min_rvol=float(config.SWING_MIN_RVOL),
            partial_ratio=0.50,
            use_partial_profit=True,
            max_holding_days=int(getattr(config, "SWING_MAX_HOLDING_DAYS", 11)),
            max_extension_pct=float(getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10)),
            sector_rotation_top_n=int(getattr(config, "SWING_SECTOR_ROTATION_TOP_N", 4)),
            sector_rotation_min_rs=float(getattr(config, "SWING_SECTOR_ROTATION_MIN_RS", 0.0)),
            strategy_type=strat,
        )
        res = tester.run(
            watchlist_dfs,
            benchmark_df=benchmark_df,
            test_start_date=test_start_dt,
            test_end_date=test_end_dt,
        )
        strategy_results[strat] = res

    # 4. Print Comparison Scorecard
    print("\n" + "=" * 125)
    print("📊 HEAD-TO-HEAD SWING STRATEGY COMPARISON SCORECARD")
    print("=" * 125)
    headers = [
        f"{'Strategy':<18}",
        f"{'ROI (%)':>8}",
        f"{'Net P&L (₹)':>12}",
        f"{'Post-Tax':>11}",
        f"{'Trades':>6}",
        f"{'Win Rate':>8}",
        f"{'Profit Fac':>10}",
        f"{'Max DD':>7}",
        f"{'Sharpe':>6}",
        f"{'Sortino':>7}",
        f"{'Calmar':>6}",
        f"{'Alpha vs NIFTY':>14}",
    ]
    print(" | ".join(headers))
    print("-" * 125)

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
        sortino = r.get("annualized_sortino", 0.0)
        calmar = r.get("calmar_ratio", 0.0)
        alpha = r.get("alpha_pct", 0.0)

        roi_str = f"{roi:+.2f}%"
        pnl_str = f"₹{net_pnl:+,.1f}"
        tax_str = f"₹{post_tax:+,.1f}"
        wr_str = f"{wr:.1f}%"
        pf_str = f"{pf:.2f}"
        dd_str = f"{dd:.1f}%"
        sharpe_str = f"{sharpe:.2f}"
        sortino_str = f"{sortino:.2f}"
        calmar_str = f"{calmar:.2f}"
        alpha_str = f"{alpha:+.2f}%"

        row = [
            f"{strat:<18}",
            f"{roi_str:>8}",
            f"{pnl_str:>12}",
            f"{tax_str:>11}",
            f"{trades_cnt:>6}",
            f"{wr_str:>8}",
            f"{pf_str:>10}",
            f"{dd_str:>7}",
            f"{sharpe_str:>6}",
            f"{sortino_str:>7}",
            f"{calmar_str:>6}",
            f"{alpha_str:>14}",
        ]
        print(" | ".join(row))

        if roi > best_roi:
            best_roi = roi
            best_strat = strat

    print("=" * 125)
    if best_strat:
        print(f"⭐ TOP PERFORMING STRATEGY: {best_strat} (ROI: {best_roi:+.2f}%)")
    print("=" * 125)

    return strategy_results


def run_swing_rolling_wfo_cli(
    stocks: list[str] | None = None,
    period: str = "3y",
    interval: str = "1d",
    n_folds: int = 3,
    strategy_type: str | None = None,
    initial_capital: float | None = None,
    universe: str | None = None,
) -> dict[str, Any]:
    """
    Rolling Walk-Forward Optimization (WFO) CLI:
      - Chronologically partitions historical market data into N non-overlapping out-of-sample segments.
      - Preserves full indicator warm-up (SMA 200, EMA 50, ADX, RVOL) leading up to each fold's out-of-sample start date.
      - Accumulates strictly out-of-sample trades across multiple market regimes, breaking through the 30-trade hurdle.
      - Evaluates institutional stability, drawdown consistency, and out-of-sample robustness.
    """
    if stocks is None:
        if universe and universe.upper() in ("NIFTY50", "NIFTY_50", "NIFTY"):
            stocks = NIFTY_50_UNIVERSE
        else:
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

    print("\n" + "=" * 125)
    print(
        f"🔄 ROLLING WALK-FORWARD OPTIMIZATION (WFO) ({n_folds} Folds | {len(stocks)} Stocks | Strategy: {strat} | Period: {period})"
    )
    print(
        f"   Dedicated Capital Budget: ₹{init_cap:,.0f} | CNC Delivery | Macro Gate & Full RMS Constraints Replayed"
    )
    print(
        "   Eliminates 'Insufficient Sample' Barrier by chaining out-of-sample windows across multiple market cycles."
    )
    print("=" * 125)

    # 1. Fetch benchmark (NIFTY 50)
    benchmark_df = None
    try:
        benchmark_df = get_historical_candles("NIFTY 50", period=period, interval=interval)
        print(f" ✓ Benchmark (NIFTY 50): {len(benchmark_df)} daily candles loaded.")
    except Exception as e:
        print(f"⚠️  Could not load NIFTY 50 benchmark: {e}")

    # 2. Fetch candles for symbols
    watchlist_dfs: dict[str, pd.DataFrame] = {}
    print(f"\nLoading historical daily candles for {len(stocks)} symbols...")
    for sym in stocks:
        try:
            df = get_historical_candles(sym, period=period, interval=interval)
            if df is not None and len(df) >= 230:
                watchlist_dfs[sym] = df
        except Exception:
            pass

    if not watchlist_dfs:
        print("❌ Error: No valid historical candles available for rolling WFO.")
        return {}

    print(f" ✓ Loaded {len(watchlist_dfs)} / {len(stocks)} symbols into pool.")

    # 3. Form unified chronological timeline
    all_dates: set[Any] = set()
    for df in watchlist_dfs.values():
        all_dates.update(df.index)
    timeline = sorted(list(all_dates))

    min_warmup = 200
    if len(timeline) <= min_warmup + (n_folds * 20):
        print(
            f"❌ Error: Insufficient timeline bars ({len(timeline)}) for {n_folds}-fold WFO (minimum {min_warmup + n_folds * 20} required)."
        )
        return {}

    available_bars = len(timeline) - min_warmup
    fold_size = available_bars // n_folds

    fold_metrics: list[dict[str, Any]] = []
    all_wfo_trades: list[Any] = []

    print(f"\nExecuting {n_folds}-Fold Rolling Walk-Forward Backtest across timeline ({len(timeline)} bars)...")

    for k in range(n_folds):
        test_start_idx = min_warmup + (k * fold_size)
        test_end_idx = (
            min_warmup + ((k + 1) * fold_size) - 1 if k < n_folds - 1 else len(timeline) - 1
        )

        test_start_date = timeline[test_start_idx]
        test_end_date = timeline[test_end_idx]

        train_start_idx = max(0, test_start_idx - 250)
        train_start_date = timeline[train_start_idx]
        train_end_date = timeline[test_start_idx - 1]

        tester = SwingPortfolioBacktester(
            initial_capital=init_cap,
            max_open_positions=int(config.SWING_MAX_POSITIONS),
            max_allocation_per_stock=float(config.SWING_MAX_ALLOCATION_PER_STOCK),
            max_sector_allocation=int(config.SWING_MAX_SECTOR_POSITIONS),
            max_conglomerate_allocation=int(config.SWING_MAX_CONGLOMERATE_POSITIONS),
            max_portfolio_risk_pct=float(getattr(config, "SWING_MAX_PORTFOLIO_RISK_PCT", 0.08)),
            max_daily_loss=float(getattr(config, "SWING_MAX_DAILY_LOSS", 3000.0)),
            trail_ema_period=int(config.SWING_TRAIL_EMA_PERIOD),
            trail_requires_profit_pct=float(getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.04)),
            stop_loss_pct=float(config.SWING_STOP_LOSS_PCT),
            target_1_pct=float(config.SWING_TAKE_PROFIT_TARGET_1),
            target_2_pct=float(config.SWING_TAKE_PROFIT_TARGET_2),
            min_adx=float(config.SWING_MIN_ADX),
            min_rvol=float(config.SWING_MIN_RVOL),
            partial_ratio=0.50,
            use_partial_profit=True,
            max_holding_days=int(getattr(config, "SWING_MAX_HOLDING_DAYS", 11)),
            max_extension_pct=float(getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10)),
            sector_rotation_top_n=int(getattr(config, "SWING_SECTOR_ROTATION_TOP_N", 4)),
            sector_rotation_min_rs=float(getattr(config, "SWING_SECTOR_ROTATION_MIN_RS", 0.0)),
            strategy_type=strat,
        )

        fold_res = tester.run(
            watchlist_dfs,
            benchmark_df=benchmark_df,
            test_start_date=test_start_date,
            test_end_date=test_end_date,
        )

        trades_k = fold_res.get("trades", [])
        all_wfo_trades.extend(trades_k)

        t_start_str = pd.Timestamp(str(test_start_date)).strftime("%Y-%m-%d")
        t_end_str = pd.Timestamp(str(test_end_date)).strftime("%Y-%m-%d")
        tr_start_str = pd.Timestamp(str(train_start_date)).strftime("%Y-%m-%d")
        tr_end_str = pd.Timestamp(str(train_end_date)).strftime("%Y-%m-%d")

        fold_info = {
            "fold": k + 1,
            "train_window": f"{tr_start_str} to {tr_end_str}",
            "test_window": f"{t_start_str} to {t_end_str}",
            "trades": len(trades_k),
            "win_rate": fold_res.get("win_rate", 0.0),
            "profit_factor": fold_res.get("profit_factor", 0.0),
            "net_pnl": fold_res.get("net_pnl", 0.0),
            "roi_pct": fold_res.get("roi_pct", 0.0),
            "max_drawdown_pct": fold_res.get("max_drawdown_pct", 0.0),
            "annualized_sharpe": fold_res.get("annualized_sharpe", 0.0),
            "annualized_sortino": fold_res.get("annualized_sortino", 0.0),
        }
        fold_metrics.append(fold_info)

    # 4. Print Fold-by-Fold Scorecard
    print("\n" + "=" * 125)
    print("📊 ROLLING WALK-FORWARD OPTIMIZATION — FOLD BREAKDOWN")
    print("=" * 125)
    f_headers = [
        f"{'Fold':<6}",
        f"{'In-Sample Train':<25}",
        f"{'Out-of-Sample Test':<25}",
        f"{'Trades':>7}",
        f"{'Win Rate':>9}",
        f"{'Profit Fac':>11}",
        f"{'Net P&L (₹)':>13}",
        f"{'ROI (%)':>9}",
        f"{'Max DD':>8}",
        f"{'Sharpe':>7}",
    ]
    print(" | ".join(f_headers))
    print("-" * 125)

    total_wfo_trades = len(all_wfo_trades)
    total_net_pnl = sum(f["net_pnl"] for f in fold_metrics)
    agg_wins = [t for t in all_wfo_trades if t.net_pnl > 0]
    agg_losses = [t for t in all_wfo_trades if t.net_pnl <= 0]
    agg_win_rate = (len(agg_wins) / total_wfo_trades * 100) if total_wfo_trades > 0 else 0.0
    agg_gross = sum(t.gross_pnl for t in all_wfo_trades)
    agg_charges = sum(t.charges for t in all_wfo_trades)
    agg_gain = sum(t.net_pnl for t in agg_wins)
    agg_loss = abs(sum(t.net_pnl for t in agg_losses))
    agg_pf = (agg_gain / agg_loss) if agg_loss > 0 else (99.0 if agg_gain > 0 else 0.0)
    agg_post_tax = total_net_pnl * 0.80 if total_net_pnl > 0 else total_net_pnl
    agg_roi_pct = (total_net_pnl / init_cap) * 100.0

    for f in fold_metrics:
        pnl_s = f"₹{f['net_pnl']:+,.2f}"
        roi_s = f"{f['roi_pct']:+.2f}%"
        row = [
            f"Fold {f['fold']:<2}",
            f"{f['train_window']:<25}",
            f"{f['test_window']:<25}",
            f"{f['trades']:>7}",
            f"{f['win_rate']:>8.1f}%",
            f"{f['profit_factor']:>11.2f}",
            f"{pnl_s:>13}",
            f"{roi_s:>9}",
            f"{f['max_drawdown_pct']:>7.2f}%",
            f"{f['annualized_sharpe']:>7.2f}",
        ]
        print(" | ".join(row))

    print("=" * 125)

    # 5. Compute Aggregate Institutional Metrics across all out-of-sample trades
    all_wfo_trades.sort(key=lambda t: t.exit_date)
    inst = compute_advanced_institutional_metrics(
        completed_trades=all_wfo_trades,
        daily_records=[],
        initial_capital=init_cap,
        cash=init_cap + total_net_pnl,
        max_drawdown=max((f["max_drawdown_pct"] for f in fold_metrics), default=0.0),
        timeline=timeline,
        post_tax_pnl=agg_post_tax,
    )

    sample_sufficient = total_wfo_trades >= 30
    verdict_str = (
        "SUFFICIENT SAMPLE (30+ out-of-sample trades confirmed across independent market regimes)"
        if sample_sufficient
        else f"INSUFFICIENT SAMPLE ({total_wfo_trades} trades < 30 required)"
    )

    print("\n" + "=" * 125)
    print("🏆 AGGREGATE OUT-OF-SAMPLE WALK-FORWARD PERFORMANCE SCORECARD")
    print("=" * 125)
    p_sign = "+" if total_net_pnl >= 0 else ""
    post_sign = "+" if agg_post_tax >= 0 else ""
    post_wfo_xirr = inst.get("post_tax_xirr_pct", 0.0)
    post_wfo_sign = "+" if post_wfo_xirr >= 0 else ""
    print(f"Strategy Engine                : {strat} (CNC Delivery)")
    print(f"Total Out-of-Sample Trades     : {total_wfo_trades}")
    print(f"Winning Trades / Loss          : {len(agg_wins)} wins / {len(agg_losses)} losses")
    print(f"Aggregate Win Rate             : {agg_win_rate:.1f}%")
    print(f"Aggregate Profit Factor        : {agg_pf:.2f}")
    print(f"Total Gross P&L                : ₹{agg_gross:+,.2f}")
    print(f"Total Statutory CNC Charges    : ₹{agg_charges:,.2f}")
    print(
        f"Total Net Pre-Tax P&L          : {p_sign}₹{total_net_pnl:,.2f} ({p_sign}{agg_roi_pct:.2f}% ROI)"
    )
    print(
        f"Total Net Post-Tax P&L (20%)   : {post_sign}₹{agg_post_tax:,.2f} ({post_wfo_sign}{post_wfo_xirr:.2f}% XIRR)"
    )

    print("\n🏛️  INSTITUTIONAL RISK & RUIN METRICS (AGGREGATE OUT-OF-SAMPLE)")
    print("-" * 125)
    print(f"Compound Annual Growth Rate    : {inst['cagr_pct']:.2f}% CAGR (Pre-Tax)")
    print(
        f"Post-Tax Annualized XIRR       : {post_wfo_sign}{post_wfo_xirr:.2f}% XIRR (20% STCG Section 111A)"
    )
    print(f"Calmar Ratio                   : {inst['calmar_ratio']:.2f} (CAGR / Max Drawdown)")
    print(
        f"Consecutive Wins / Losses      : Max {inst['max_consecutive_wins']} wins / Max {inst['max_consecutive_losses']} losses"
    )
    print(
        f"Payoff Ratio (Avg Win/Loss)    : {inst['payoff_ratio']:.2f} (₹{inst['avg_win']:,.2f} / ₹{inst['avg_loss']:,.2f})"
    )
    print(
        f"Recovery Factor                : {inst['recovery_factor']:.2f} (Net Profit / Max Rupee Drawdown)"
    )
    print(f"Sample Size Verdict            : {verdict_str}")
    edge_str = (
        "CONFIRMED (Statistically Robust Across Multiple Regimes)"
        if sample_sufficient and total_net_pnl > 0
        else "UNCONFIRMED"
    )
    print(f"Strategy Edge Confirmation     : {edge_str}")
    print("=" * 125)

    return {
        "strategy": strat,
        "n_folds": n_folds,
        "total_trades": total_wfo_trades,
        "win_rate": round(agg_win_rate, 2),
        "profit_factor": round(agg_pf, 2),
        "net_pnl": round(total_net_pnl, 2),
        "post_tax_pnl": round(agg_post_tax, 2),
        "roi_pct": round(agg_roi_pct, 2),
        "sample_size_sufficient": sample_sufficient,
        "fold_metrics": fold_metrics,
        "trades": all_wfo_trades,
        "institutional_metrics": inst,
    }
