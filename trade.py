#!/usr/bin/env python
"""
Zerodha Trading Agent — Simple Human-Friendly Runner (trade.py)
PRIMARY ENGINE: Multi-Day Swing Momentum (CNC Delivery | Daily Timeframe | 20% Flat STCG Tax)
SECONDARY ENGINE: Intraday Scalper (MIS | 15-Minute Timeframe | Max 1 Trade / Day)

Features deterministic idempotent order execution with sha1 client tags, throttled batched quotes,
timeout recovery, pre-trade risk controls, rate-limited order accounting, durable Kite GTT stop-loss orders
for multi-day CNC delivery positions with automatic cycle reconciliation, real order fill price and quantity recording,
realistic tick-snapped paper slippage on swing entries/exits, partial fill/exit portfolio accounting, data-feed failure
protection (fails closed on entries, protects holdings against liquidation on feed error), honest swing backtesting
(3y default, refuses < 230 bars without silently shortening 200 SMA, 30-trade sample size gate, benchmark buy & hold comparison,
market regime performance split, selection/survivorship bias notice), configurable 50-EMA trailing profit hurdle
(`trail_requires_profit_pct`), and swing portfolio guardrails with statutory delivery fee calculation (including DP charges & SEBI GST base).

Usage:
  # ⭐ PRIMARY COMMANDS (Swing Momentum Engine - CNC Delivery | 20% Flat STCG Tax)
  python trade.py                 Scan watchlist for Stage 2 breakouts (Default)
  python trade.py scan            Scan watchlist for Stage 2 breakouts (1d daily candles)
  python trade.py live            Start continuous swing trading loop (Monitors exits & scans buys)
  python trade.py run             Start continuous swing trading loop (Alias for live)
  python trade.py cycle           Run single swing execution cycle and exit (Market hours gated)
  python trade.py test            Run instant swing test cycle (works off-market / weekends)
  python trade.py portfolio       View swing open positions, 50-EMA trailing stops & unrealized PnL
  python trade.py history         View closed swing trade ledger & realized PnL
  python trade.py backtest        Run shared-capital swing portfolio backtest (3y default, honest sample-size gating)
  python trade.py backtest --compare Run head-to-head backtest comparing all swing strategies
  python trade.py backtest AXISBANK Run single-stock swing backtest (3y default, refuses < 230 bars)
  python trade.py backtest ALL 5y Run swing backtest over custom historical period

  # ⚡ SECONDARY COMMANDS (Intraday MIS Engine - 15m Candles | Max 1 Trade / Day)
  python trade.py intraday scan      Scan watchlist (15m ensemble strategy + news)
  python trade.py intraday live      Start continuous intraday trading loop (9:15 AM - 3:30 PM)
  python trade.py intraday test      Run immediate test cycle (works off-market / weekends)
  python trade.py intraday report    Generate 7-day paper trading performance report
  python trade.py intraday portfolio Check intraday active positions & Zerodha margin
  python trade.py intraday backtest  Run intraday walk-forward backtest (e.g. python trade.py intraday backtest M&M)

  # 🌐 SHARED UTILITY & ANALYSIS COMMANDS
  python trade.py login           Authenticate/refresh Zerodha Kite session (via terminal or Telegram /login)
  python trade.py account         View Zerodha account cash, margins & Demat holdings
  python trade.py news            View Indian market news & watchlist sentiment
  python trade.py disclosures     Scan live NSE regulatory filings & flag governance issues
  python trade.py alert           Check Telegram bot connection & send test alert
"""

import sys
from datetime import datetime

import pytz

from src.common import config
from src.intraday.agent import TradingAgent

IST = pytz.timezone("Asia/Kolkata")


def show_help():
    primary = getattr(config, "PRIMARY_ENGINE", "swing").upper()
    print(f"""
=============================================================================
🤖 ZERODHA TRADING AGENT — SIMPLE COMMAND RUNNER
   ⭐ PRIMARY ENGINE   : {primary} (Stage 2 Momentum | CNC Delivery | 20% Flat STCG Tax)
   ⚡ SECONDARY ENGINE : INTRADAY (15m Ensemble Scalper | MIS | Max 1 Trade / Day)
=============================================================================
All settings are configured in: config.toml

⭐ PRIMARY COMMANDS (Swing Momentum Engine - CNC Delivery | 20% Flat STCG Tax):
  python trade.py                  Scan watchlist for Stage 2 breakouts (Default)
  python trade.py live             Start continuous swing trading loop (Monitors exits & scans buys)
  python trade.py run              Start continuous swing trading loop (Alias for live)
  python trade.py cycle            Run single swing execution cycle and exit
  python trade.py scan             Scan watchlist for Stage 2 breakouts (1d daily candles)
  python trade.py test             Run instant swing test cycle (works off-market / weekends)
  python trade.py portfolio        View open swing positions, 50-EMA trailing stops & PnL
  python trade.py history          View closed swing trade ledger & realized PnL
  python trade.py backtest         Run shared-capital walk-forward swing portfolio backtest (3y default, honest gating)
  python trade.py backtest --wfo   Run Rolling Walk-Forward Optimization across multi-cycle out-of-sample folds
  python trade.py backtest --compare Run head-to-head backtest comparing all 4 swing strategies
  python trade.py backtest --universe nifty50 Run backtest across expanded Nifty 50 universe
  python trade.py backtest AXISBANK Run single-stock swing backtest on historical daily candles (3y default)
  python trade.py backtest ALL 5y  Run swing portfolio backtest over custom historical period

⚡ SECONDARY COMMANDS (Intraday MIS Engine - 15m Candles | Max 1 Trade / Day):
  python trade.py intraday scan       Scan watchlist stocks (15m Ensemble + News)
  python trade.py intraday live       Start continuous intraday trading loop
  python trade.py intraday test       Instant test trade cycle (works anytime/weekends)
  python trade.py intraday report     View 7-day intraday paper performance report
  python trade.py intraday portfolio  Check intraday active positions & Zerodha margin
  python trade.py intraday backtest   Run intraday walk-forward portfolio backtest

🌐 SHARED UTILITY & ANALYSIS COMMANDS:
  python trade.py login            Authenticate/refresh Zerodha session (terminal or Telegram /login)
  python trade.py account          Check Zerodha cash, margins & Demat stock holdings
  python trade.py news             View live macroeconomic market news & sentiment
  python trade.py disclosures      Scan live NSE regulatory filings & flag governance issues
  python trade.py alert            Check Telegram connection & send a test alert
=============================================================================
""")


def cmd_scan():
    print(
        f"\n[Config] Mode: {config.TRADING_MODE} | Strategy: {config.STRATEGY.upper()} | Timeframe: {config.CANDLE_INTERVAL} | News Gate: {config.USE_NEWS_FILTER}"
    )
    stocks = config.load_watchlist_from_file()
    agent = TradingAgent(
        strategy_name=config.STRATEGY,
        watchlist=stocks,
        mode=config.TRADING_MODE,
        interval=config.CANDLE_INTERVAL,
        period=config.LOOKBACK_PERIOD,
        use_news_filter=config.USE_NEWS_FILTER,
    )
    agent.scan_watchlist(with_news=config.USE_NEWS_FILTER)


def cmd_live():
    primary = getattr(config, "PRIMARY_ENGINE", "swing").lower()
    if primary == "swing":
        from src.swing.swing_engine import SwingTradingEngine

        engine = SwingTradingEngine(mode=config.LONGTERM_MODE)
        engine.run_continuous_loop(
            poll_interval_seconds=config.POLL_INTERVAL_SEC, ignore_hours=False
        )
    else:
        print(
            f"\n[Config] Starting LIVE LOOP in {config.TRADING_MODE} mode with {config.STRATEGY.upper()} strategy."
        )
        print(
            f"         Timeframe: {config.CANDLE_INTERVAL} | Poll: {config.POLL_INTERVAL_SEC}s | News Gate: {config.USE_NEWS_FILTER}"
        )
        stocks = config.load_watchlist_from_file()
        agent = TradingAgent(
            strategy_name=config.STRATEGY,
            watchlist=stocks,
            mode=config.TRADING_MODE,
            interval=config.CANDLE_INTERVAL,
            period=config.LOOKBACK_PERIOD,
            use_news_filter=config.USE_NEWS_FILTER,
        )
        agent.run_continuous_loop(
            poll_interval_seconds=config.POLL_INTERVAL_SEC, ignore_hours=False
        )


def cmd_test():
    primary = getattr(config, "PRIMARY_ENGINE", "swing").lower()
    if primary == "swing":
        from src.swing.swing_engine import SwingTradingEngine

        print(
            f"\n[Config] Running instant SWING evaluation cycle in TEST mode (CNC Delivery | ₹{config.SWING_CAPITAL_BUDGET:,.2f} budget | max {config.SWING_MAX_POSITIONS} slots)..."
        )
        engine = SwingTradingEngine(mode="TEST")
        engine.run_cycle(ignore_hours=True)
    else:
        print(
            "\n[Config] Running instant INTRADAY evaluation cycle in TEST mode (bypasses market hours, writes to isolated test ledger)..."
        )
        stocks = config.load_watchlist_from_file()
        agent = TradingAgent(
            strategy_name=config.STRATEGY,
            watchlist=stocks,
            mode="TEST",
            interval=config.CANDLE_INTERVAL,
            period=config.LOOKBACK_PERIOD,
            use_news_filter=config.USE_NEWS_FILTER,
        )
        agent.run_cycle(ignore_hours=True)


def cmd_report():
    from report import generate_report

    generate_report()


def cmd_portfolio():
    from src.common.fetch_holdings import fetch_account_and_holdings

    fetch_account_and_holdings()


def cmd_news():
    from src.common.news.run_news import display_market_news, display_watchlist_news

    display_market_news()
    stocks = config.load_watchlist_from_file()
    display_watchlist_news(stocks)


def cmd_login():
    """Authenticates or refreshes the daily Zerodha Kite session (supports Telegram /login)."""
    from src.common.auth import get_kite_client

    get_kite_client(force_refresh=True)


def cmd_alert():
    """
    Validates Telegram bot setup and sends a test alert.
    """
    import os

    from src.common.alerts.telegram_notifier import TelegramNotifier

    notifier = TelegramNotifier()
    diag = notifier.check_diagnostics()

    print("\n" + "=" * 65)
    print("📢 TELEGRAM ALERT DIAGNOSTICS & SETUP")
    print("=" * 65)
    print(f"• Config Setting (config.toml) : telegram_enabled = {config.TELEGRAM_ENABLED}")

    if not diag["token_valid"]:
        print(f"❌ Bot Token Error: {diag.get('error')}")
        print("  Please check TELEGRAM_BOT_TOKEN in .env")
        return

    print(f"✅ Bot Token Status            : VALID (Connected to @{diag['bot_username']})")

    current_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    is_invalid_format = (
        not current_chat
        or current_chat == "ZeroTradeStockBot"
        or (current_chat.startswith("@") and not diag["chat_valid"])
    )

    if is_invalid_format:
        if current_chat.startswith("@"):
            print(f"\n⚠️  TELEGRAM_CHAT_ID is set to '{current_chat}'.")
            print("   In Telegram Bot API, '@username' only works for public channels.")
            print(
                "   For your personal Telegram account, Telegram strictly requires your numeric user ID (e.g. 518294012)."
            )
        else:
            print(f"\n⚠️  TELEGRAM_CHAT_ID in .env is currently '{current_chat}'.")
            print(
                "   In Telegram, chat_id must be your numeric personal user ID, NOT the bot's username."
            )

        detected = diag.get("detected_chats", [])
        if detected:
            first_chat_id = str(detected[0][0])
            first_chat_name = detected[0][1]
            print("\n🎉 Auto-detected incoming message from your Telegram account!")
            print(f"   👉 User: {first_chat_name} | Your Numeric Chat ID: {first_chat_id}")

            # Automatically update .env
            env_path = os.path.join(os.path.dirname(__file__), ".env")
            if os.path.exists(env_path):
                with open(env_path, encoding="utf-8") as f:
                    env_content = f.read()

                import re

                new_env = re.sub(
                    r"TELEGRAM_CHAT_ID=.*",
                    f"TELEGRAM_CHAT_ID={first_chat_id}",
                    env_content,
                )
                with open(env_path, "w", encoding="utf-8") as f:
                    f.write(new_env)

                print(f"✅ Automatically updated .env with TELEGRAM_CHAT_ID={first_chat_id}!")
                os.environ["TELEGRAM_CHAT_ID"] = first_chat_id
                notifier.chat_id = first_chat_id
                notifier.is_configured = True
                current_chat = first_chat_id
        else:
            print("\n👉 How to link your account in 10 seconds:")
            print("   Method 1 (Instant auto-detection):")
            print(f"   1. Open: https://t.me/{diag['bot_username']}")
            print("   2. Press the blue 'START' button (or send any text like 'hi').")
            print(
                "   3. Re-run 'python trade.py alert' — it will grab your numeric ID and auto-save it to .env!"
            )
            print("\n   Method 2 (Manual):")
            print("   1. Open @userinfobot on Telegram — it replies with your numeric Id.")
            print("   2. Put TELEGRAM_CHAT_ID=<numeric_id> in .env")
            return

    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    print(f"• Configured Chat ID           : {current_chat}")
    print("\n🚀 Sending test trade notification to Telegram...")
    success = notifier.send_message(
        "🔔 <b>[ZERODHA TRADING AGENT ALERT TEST]</b>\n\n"
        f"• <b>Time</b>: <code>{now_str}</code>\n"
        "• <b>Status</b>: ✅ Connected & Operational\n"
        f"• <b>Trading Mode</b>: <code>{config.TRADING_MODE}</code>\n"
        f"• <b>Max Daily Loss Cap</b>: ₹{config.MAX_DAILY_LOSS:,.2f}\n"
        f"• <b>Total Daily Budget</b>: ₹{config.DAILY_BUDGET:,.2f}\n"
        f"• <b>Pending Daily Budget</b>: ₹{config.DAILY_BUDGET:,.2f}\n"
        f"• <b>Max Risk Per Trade</b>: ₹{config.MAX_RISK_PER_TRADE:,.2f}\n\n"
        "<i>You will receive real-time notifications with execution timestamps and remaining balance!</i>"
    )
    if success:
        print("✅ SUCCESS! Test notification delivered to your Telegram app.")
    else:
        print("❌ Failed to deliver message. Please verify your TELEGRAM_CHAT_ID in .env.")


def cmd_disclosures(symbol: str | None = None):
    from src.common.news.nse_disclosures import (
        NSEDisclosureFetcher,
        check_symbol_regulatory_flags,
        scan_recent_market_disclosures,
    )

    if symbol:
        clean_sym = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
        print("\n" + "=" * 80)
        print(f"📑 NSE REGULATORY DISCLOSURES & RISK ANALYSIS: [{clean_sym}]")
        print("=" * 80)
        analysis = check_symbol_regulatory_flags(clean_sym, lookback_hours=72)
        print(f"Risk Rating      : {analysis['risk_level']}")
        print(f"Assessment       : {analysis['reason']}")
        if analysis["flags"]:
            print(f"Active Flags     : {', '.join(analysis['flags'])}")

        fetcher = NSEDisclosureFetcher()
        filings = fetcher.fetch_disclosures(symbol=clean_sym, limit=5)
        print(f"\nRecent Exchange Filings ({len(filings)}):")
        print("-" * 80)
        for idx, f in enumerate(filings, 1):
            print(f"{idx}. [{f['disseminated_time']}] {f['category']}")
            print(f"   Subject: {f['headline']}")
            if f["summary"]:
                print(f"   Summary: {f['summary'][:160]}...")
            if f["pdf_url"]:
                print(f"   Filing Doc: {f['pdf_url']}")
            print("-" * 80)
    else:
        print("\n" + "=" * 80)
        print("📑 LIVE NSE REGULATORY DISCLOSURES STREAM (Watchlist & Market Filings)")
        print("=" * 80)
        stocks = config.load_watchlist_from_file()
        disclosures = scan_recent_market_disclosures(watchlist=stocks, limit=25)
        print(f"{'Time (IST)':<20} | {'Symbol':<12} | {'Risk':<10} | {'Filing Subject'}")
        print("-" * 80)
        for d in disclosures:
            sym_tag = f"⭐ {d['symbol']}" if d.get("in_watchlist") else f"  {d['symbol']}"
            risk_icon = (
                "🚨"
                if d["risk_level"] == "CRITICAL"
                else (
                    "⚠️"
                    if d["risk_level"] == "CAUTION"
                    else ("🎯" if d["risk_level"] == "POSITIVE" else "ℹ️")
                )
            )
            headline_snippet = (d.get("headline") or "")[:42]
            print(
                f"{d.get('time', ''):<20} | {sym_tag:<12} | {risk_icon} {d['risk_level']:<7} | {headline_snippet}"
            )
        print("-" * 80)


def cmd_backtest(
    symbol: str = "ALL",
    period: str | None = None,
    interval: str | None = None,
    strategy_type: str | None = None,
    compare: bool = False,
    wfo: bool = False,
    universe: str | None = None,
    folds: int = 3,
):
    primary = getattr(config, "PRIMARY_ENGINE", "swing").lower()

    clean_sym = symbol.strip()
    if clean_sym.startswith("-"):
        clean_sym = "ALL"

    is_compare = (
        compare
        or clean_sym.upper() in ("--COMPARE", "-COMPARE", "COMPARE", "--ALL-STRATEGIES")
        or "--compare" in sys.argv
        or "compare" in sys.argv
    )
    is_wfo = (
        wfo
        or clean_sym.upper() in ("--WFO", "-WFO", "WFO", "--WALK-FORWARD")
        or "--wfo" in sys.argv
        or "wfo" in sys.argv
        or "--folds" in sys.argv
        or "-f" in sys.argv
    )

    univ = universe
    if not univ:
        for idx, arg in enumerate(sys.argv):
            if arg.lower() in ("--universe", "-u"):
                if idx + 1 < len(sys.argv) and not sys.argv[idx + 1].startswith("-"):
                    univ = sys.argv[idx + 1]
                else:
                    univ = "NIFTY50"
                break

    n_folds = folds
    for idx, arg in enumerate(sys.argv):
        if arg.lower() in ("--folds", "-f") and idx + 1 < len(sys.argv):
            try:
                n_folds = int(sys.argv[idx + 1])
            except ValueError:
                pass
            break

    if primary == "swing":
        from src.swing.run_backtest import (
            run_swing_backtest_cli,
            run_swing_portfolio_backtest_cli,
            run_swing_rolling_wfo_cli,
            run_swing_strategy_comparison_cli,
        )

        p = period or "3y"
        itv = interval or config.SWING_CANDLE_INTERVAL  # "1d"
        st = strategy_type or getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT")

        if is_wfo:
            run_swing_rolling_wfo_cli(
                period=p, interval=itv, n_folds=n_folds, strategy_type=st, universe=univ
            )
        elif is_compare:
            run_swing_strategy_comparison_cli(period=p, interval=itv, universe=univ)
        elif clean_sym.upper() in ("ALL", "WATCHLIST", "STOCKS"):
            run_swing_portfolio_backtest_cli(
                period=p, interval=itv, strategy_type=st, universe=univ
            )
        else:
            run_swing_backtest_cli(symbol=clean_sym, period=p, interval=itv, strategy_type=st)
    else:
        from src.intraday.run_backtest import run_backtest_cli, run_batch_backtest_cli

        p = period or "60d"
        itv = interval or "15m"

        if symbol.upper() in ("ALL", "WATCHLIST", "STOCKS"):
            print(
                f"\nRunning 15-minute intraday backtest across all stocks in stocks.md ({p}, {itv})..."
            )
            run_batch_backtest_cli(period=p, interval=itv)
        else:
            print(f"\nRunning 15-minute intraday backtest on {symbol} across {p}...")
            run_backtest_cli(symbol=symbol, period=p, interval=itv)


def cmd_swing(subcommand: str = "run", arg: str | None = None):
    """
    Swing / Long-Term Momentum Command Handler.
    Operates with dedicated capital and CNC delivery orders.
    """
    from src.swing.portfolio_manager import SwingPortfolioManager
    from src.swing.swing_engine import SwingTradingEngine

    sub = subcommand.lower().strip()

    if sub in ("scan", "screener"):
        engine = SwingTradingEngine(mode=config.LONGTERM_MODE)
        engine.scan_watchlist()

    elif sub in ("live", "start", "loop", "run"):
        engine = SwingTradingEngine(mode=config.LONGTERM_MODE)
        engine.run_continuous_loop(
            poll_interval_seconds=config.POLL_INTERVAL_SEC, ignore_hours=False
        )

    elif sub in ("cycle", "once", "exec"):
        engine = SwingTradingEngine(mode=config.LONGTERM_MODE)
        engine.run_cycle(ignore_hours=False)

    elif sub in ("portfolio", "holdings", "status"):
        mgr = SwingPortfolioManager(mode=config.LONGTERM_MODE)
        portfolio = mgr.load_portfolio()
        print(f"\n{'=' * 85}")
        print(f"💼 [SWING PORTFOLIO] Open Long-Term Holdings ({mgr.mode} Mode — CNC Delivery)")
        print(f"{'=' * 85}")
        print(
            f"Dedicated Swing Capital Budget : ₹{mgr.capital_budget:,.2f}\n"
            f"Capital Currently Deployed     : ₹{mgr.get_deployed_capital():,.2f}\n"
            f"Available Swing Budget         : ₹{mgr.get_available_budget():,.2f}\n"
            f"Open Positions                 : {len(portfolio)} / {mgr.max_positions}"
        )
        print("-" * 85)

        if not portfolio:
            print("No active swing positions currently held.")
            print(
                "Run 'python trade.py swing scan' or 'python trade.py swing run' to screen and enter."
            )
            print(f"{'=' * 85}\n")
            return

        from src.common.data_loader import get_historical_candles

        prices = {}
        for sym in portfolio:
            try:
                df = get_historical_candles(
                    sym,
                    period=config.SWING_LOOKBACK_PERIOD,
                    interval=config.SWING_CANDLE_INTERVAL,
                )
                if df is not None and not df.empty:
                    prices[sym] = float(df["Close"].iloc[-1])
            except Exception:
                pass

        summary = mgr.get_portfolio_summary(current_prices=prices)

        header = f"{'Symbol':<12} | {'Qty':<5} | {'Buy Price':<11} | {'CMP':<11} | {'50-EMA Trail':<12} | {'Unrealized PnL':<16} | {'Target 1'}"
        print(header)
        print("-" * 85)
        for p in summary["positions"]:
            pnl_val = p["unrealized_pnl"]
            pnl_pct = p["unrealized_pnl_pct"]
            pnl_sign = "+" if pnl_val >= 0 else ""
            pnl_str = f"{pnl_sign}₹{pnl_val:,.2f} ({pnl_sign}{pnl_pct:.1f}%)"
            print(
                f"{p['symbol']:<12} | {p['quantity']:<5} | ₹{p['entry_price']:<9,.2f} | ₹{p['current_price']:<9,.2f} | ₹{p['trail_ema']:<10,.2f} | {pnl_str:<16} | ₹{p['target_1']:,.2f}"
            )
        print("-" * 85)
        total_pnl = summary["total_unrealized_pnl"]
        sign = "+" if total_pnl >= 0 else ""
        print(
            f"Total Market Value: ₹{summary['total_market_value']:,.2f} | Net Unrealized PnL: {sign}₹{total_pnl:,.2f}"
        )
        print(f"{'=' * 85}\n")

    elif sub in ("history", "trades", "ledger"):
        mgr = SwingPortfolioManager(mode=config.LONGTERM_MODE)
        history = mgr.load_trade_history()
        print(f"\n{'=' * 90}")
        print(f"📜 [SWING TRADE HISTORY] Closed Trades Ledger ({mgr.mode} Mode — CNC Delivery)")
        print(f"{'=' * 90}")
        if not history:
            print("No closed swing trades recorded yet.")
            print(f"{'=' * 90}\n")
            return

        header = f"{'Date':<11} | {'Symbol':<10} | {'Qty':<4} | {'Buy':<9} | {'Sell':<9} | {'Days':<4} | {'Net PnL':<16} | {'Exit Reason'}"
        print(header)
        print("-" * 90)
        total_net = 0.0
        for t in history:
            net = t["net_pnl"]
            total_net += net
            sign = "+" if net >= 0 else ""
            pnl_str = f"{sign}₹{net:,.2f} ({sign}{t['roi_pct']:.1f}%)"
            reason = (t.get("exit_reason") or "")[:24]
            print(
                f"{t['exit_date']:<11} | {t['symbol']:<10} | {t['quantity']:<4} | ₹{t['entry_price']:<7,.1f} | ₹{t['exit_price']:<7,.1f} | {t['holding_days']:<4} | {pnl_str:<16} | {reason}"
            )
        print("-" * 90)
        total_sign = "+" if total_net >= 0 else ""
        print(
            f"Total Closed Trades: {len(history)} | Realized Net Swing PnL: {total_sign}₹{total_net:,.2f}"
        )
        print(f"{'=' * 90}\n")
    elif sub in ("test", "now"):
        print(
            f"\n[Config] Running instant SWING evaluation cycle in TEST mode (CNC Delivery | ₹{config.SWING_CAPITAL_BUDGET:,.2f} budget | max {config.SWING_MAX_POSITIONS} slots)..."
        )
        engine = SwingTradingEngine(mode="TEST")
        engine.run_cycle(ignore_hours=True)
    elif sub in ("backtest", "bt"):
        from src.swing.run_backtest import (
            run_swing_backtest_cli,
            run_swing_portfolio_backtest_cli,
            run_swing_strategy_comparison_cli,
        )

        sym = arg or "ALL"
        period = sys.argv[4] if len(sys.argv) > 4 else "3y"
        st = getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT")
        if sym.lower() in ("--compare", "-compare", "compare") or "--compare" in sys.argv:
            run_swing_strategy_comparison_cli(period=period, interval="1d")
        elif sym.upper() in ("ALL", "WATCHLIST", "STOCKS"):
            run_swing_portfolio_backtest_cli(period=period, interval="1d", strategy_type=st)
        else:
            run_swing_backtest_cli(symbol=sym, period=period, interval="1d", strategy_type=st)
    else:
        print(f"\nUnknown swing command: '{sub}'")
        print("Available swing subcommands:")
        print("  python trade.py swing scan       - Scan watchlist for Stage 2 breakouts")
        print("  python trade.py swing run        - Run swing cycle (manage exits + new buys)")
        print("  python trade.py swing portfolio  - View open swing holdings & trailing stops")
        print("  python trade.py swing history    - View closed swing trades history")
        print(
            "  python trade.py swing backtest   - Run swing portfolio walk-forward backtest (3y default)"
        )


def main():
    primary = getattr(config, "PRIMARY_ENGINE", "swing").lower()

    if len(sys.argv) < 2:
        # Default action when run without arguments
        if primary == "swing":
            cmd_swing(subcommand="scan")
        else:
            cmd_scan()
        return

    command = sys.argv[1].lower().strip()

    # PRIMARY / TOP-LEVEL SHORTCUTS
    if command in ("scan", "check"):
        if primary == "swing":
            cmd_swing(subcommand="scan")
        else:
            cmd_scan()
    elif command in ("run", "live", "start", "loop"):
        if primary == "swing":
            cmd_swing(subcommand="live")
        else:
            cmd_live()
    elif command in ("cycle", "once", "exec"):
        if primary == "swing":
            cmd_swing(subcommand="cycle")
        else:
            cmd_test()
    elif command in ("portfolio", "holdings", "status"):
        if primary == "swing":
            cmd_swing(subcommand="portfolio")
        else:
            cmd_portfolio()
    elif command in ("history", "trades", "ledger"):
        cmd_swing(subcommand="history")
    elif command in ("account", "funds", "margin", "cash", "demat"):
        cmd_portfolio()
    elif command in ("test", "now"):
        cmd_test()
    elif command in ("report", "stats", "performance"):
        cmd_report()
    elif command in ("news", "sentiment"):
        cmd_news()
    elif command in ("disclosures", "filings", "nse"):
        symbol = sys.argv[2] if len(sys.argv) > 2 else None
        cmd_disclosures(symbol)
    elif command in ("login", "auth", "reauth"):
        cmd_login()
    elif command in ("alert", "alerts", "telegram"):
        cmd_alert()
    elif command in ("backtest", "bt"):
        args = sys.argv[2:]
        symbol = "ALL"
        period = "3y"
        wfo = False
        compare = False
        universe = None
        folds = 3
        strategy = None

        idx = 0
        while idx < len(args):
            arg = args[idx]
            arg_lower = arg.lower()

            if arg_lower in ("--wfo", "-wfo", "wfo", "--walk-forward"):
                wfo = True
                idx += 1
            elif arg_lower in ("--compare", "-compare", "compare", "--all-strategies"):
                compare = True
                idx += 1
            elif arg_lower in ("--folds", "-f"):
                wfo = True  # Specifying folds implies walk-forward optimization
                if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
                    try:
                        folds = int(args[idx + 1])
                        idx += 2
                        continue
                    except ValueError:
                        pass
                idx += 1
            elif arg_lower in ("--universe", "-u"):
                if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
                    universe = args[idx + 1]
                    idx += 2
                else:
                    universe = "NIFTY50"
                    idx += 1
            elif arg_lower in ("--strategy", "-s"):
                if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
                    strategy = args[idx + 1]
                    idx += 2
                else:
                    idx += 1
            elif arg_lower.endswith(("y", "mo", "d")) and (
                arg_lower[:-1].isdigit() or arg_lower[:-2].isdigit()
            ):
                period = arg
                idx += 1
            elif not arg.startswith("-"):
                symbol = arg
                idx += 1
            else:
                idx += 1

        cmd_backtest(
            symbol=symbol,
            period=period,
            strategy_type=strategy,
            compare=compare,
            wfo=wfo,
            universe=universe,
            folds=folds,
        )
    elif command in ("swing", "longterm", "cnc"):
        subcommand = sys.argv[2] if len(sys.argv) > 2 else "scan"
        arg = sys.argv[3] if len(sys.argv) > 3 else None
        cmd_swing(subcommand=subcommand, arg=arg)
    elif command in ("intraday", "mis"):
        subcommand = sys.argv[2].lower().strip() if len(sys.argv) > 2 else "scan"
        arg = sys.argv[3] if len(sys.argv) > 3 else None
        if subcommand in ("scan", "check"):
            cmd_scan()
        elif subcommand in ("live", "run", "start"):
            cmd_live()
        elif subcommand in ("test", "now"):
            cmd_test()
        elif subcommand in ("report", "stats"):
            cmd_report()
        elif subcommand in ("portfolio", "holdings", "funds"):
            cmd_portfolio()
        elif subcommand in ("backtest", "bt"):
            from src.intraday.run_backtest import (
                run_backtest_cli,
                run_batch_backtest_cli,
            )

            sym = arg or "ALL"
            if sym.upper() in ("ALL", "WATCHLIST", "STOCKS"):
                print(
                    "\nRunning 15-minute intraday backtest across all stocks in stocks.md (60d, 15m)..."
                )
                run_batch_backtest_cli(period="60d", interval="15m")
            else:
                print(f"\nRunning 15-minute intraday backtest on {sym} across 60d...")
                run_backtest_cli(symbol=sym, period="60d", interval="15m")
        else:
            print(f"\nUnknown intraday subcommand: '{subcommand}'")
            print("Available intraday subcommands: scan, live, test, report, portfolio, backtest")
    elif command in ("help", "-h", "--help"):
        show_help()
    elif command in ("eod", "eod-summary"):
        from src.common.eod_summary import generate_eod_summary

        target_dt = sys.argv[2] if len(sys.argv) > 2 else None
        print(generate_eod_summary(target_date=target_dt))
    else:
        print(f"\nUnknown command: '{command}'")
        show_help()


if __name__ == "__main__":
    main()
