from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from datetime import time as dtime
from pathlib import Path
from typing import Any

import pytz

from src.common import config
from src.common.agent_logger import log_event
from src.common.alerts.remote_commands import (
    activate_trading_halt,
    clear_trading_halt,
    format_open_positions_with_pnl,
    handle_help_command,
    handle_log_command,
    is_trading_halted,
    send_live_portfolio_reply,
)
from src.common.alerts.telegram_notifier import TelegramNotifier, send_telegram_alert
from src.common.atomic_io import (
    StateFileCorruptError,
    atomic_write_json,
    load_json_state,
    quarantine_corrupt_file,
)
from src.common.auth import TelegramAuthController, get_kite_client, is_token_exception
from src.common.data_loader import get_historical_candles
from src.common.events import (
    EXCHANGE_HOLIDAYS_NSE_BSE,
    NSE_HOLIDAYS_2024_2027,
    get_conglomerate_group,
    is_corporate_action_blackout,
    is_market_open,
)
from src.common.indicators import (
    calculate_adx,
    calculate_atr,
    calculate_bollinger_bands,
    calculate_indian_market_charges,
    calculate_relative_strength,
    calculate_relative_volume,
    calculate_vwap,
)
from src.common.market_regime import MarketRegimeDetector
from src.common.news.news_fetcher import fetch_stock_news
from src.common.order_manager import OrderManager
from src.common.pre_trade import OrderIntent
from src.common.scheduling import (
    bar_minutes_from_interval,
    seconds_until_next_cycle,
    wait_slices,
)
from src.intraday.strategies import (
    EMACrossoverStrategy,
    EnsembleMultiStrategy,
    RSIMeanReversionStrategy,
    SuperTrendStrategy,
)

IST = pytz.timezone("Asia/Kolkata")
MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)
INTRADAY_SQUARE_OFF = dtime(15, 15)
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Re-exported for external imports
NSE_HOLIDAYS_CURRENT = EXCHANGE_HOLIDAYS_NSE_BSE


class TradingAgent:
    """
    Autonomous Trading Agent that monitors a watchlist, runs strategy analysis,
    and executes trades according to risk limits.
    """

    def __init__(
        self,
        strategy_name: str = "ensemble",
        watchlist: list[str] | None = None,
        mode: str = config.TRADING_MODE,
        interval: str = "15m",
        period: str = "1mo",
        use_news_filter: bool = config.USE_NEWS_FILTER,
    ):
        self.mode = mode.upper()
        self.watchlist = watchlist or config.load_watchlist_from_file()
        self.interval = interval
        self.period = period
        self.use_news_filter = use_news_filter
        self.order_manager = OrderManager(mode=self.mode)
        self.notifier = TelegramNotifier()
        self.auth_controller = TelegramAuthController(
            mode=self.mode,
            on_authenticated=lambda new_kite: setattr(self.order_manager, "kite", new_kite),
        )
        halted, halt_reason = is_trading_halted(self.mode)
        if halted and self.order_manager.risk_manager is not None:
            self.order_manager.risk_manager.kill_switch_triggered = True
            self.order_manager.risk_manager.kill_reason = halt_reason
        self.stock_sectors = config.load_watchlist_sectors()
        self.max_open_positions = config.MAX_OPEN_POSITIONS
        self.min_conviction_score = config.MIN_CONVICTION_SCORE
        self.max_sector_allocation = config.MAX_SECTOR_ALLOCATION
        self.rank_by_conviction = config.RANK_BY_CONVICTION
        self.use_live_portfolio_margin = config.USE_LIVE_PORTFOLIO_MARGIN
        self.margin_utilization_pct = config.MARGIN_UTILIZATION_PCT
        self.mis_leverage_multiplier = config.MIS_LEVERAGE_MULTIPLIER
        self.fallback_daily_budget = config.DAILY_BUDGET
        self.base_daily_budget = self.fallback_daily_budget
        self.daily_budget = self.base_daily_budget
        self.use_vix_governor = config.USE_VIX_GOVERNOR
        self.vix_threshold = config.VIX_THRESHOLD
        self.vix_budget_reduction_pct = config.VIX_BUDGET_REDUCTION_PCT
        self.regime_detector = MarketRegimeDetector(benchmark_symbol=config.BENCHMARK_INDEX)
        self.use_market_regime = config.USE_MARKET_REGIME
        self.use_vwap_filter = config.USE_VWAP_FILTER
        self.use_adx_filter = config.USE_ADX_FILTER
        self.adx_threshold = config.ADX_THRESHOLD
        self.use_volume_filter = config.USE_VOLUME_FILTER
        self.volume_multiplier = config.VOLUME_MULTIPLIER
        self.use_atr_volatility_sizing = config.USE_ATR_VOLATILITY_SIZING
        self.atr_sl_multiplier = config.ATR_SL_MULTIPLIER
        self.atr_tp_multiplier = config.ATR_TP_MULTIPLIER
        self.use_closed_candles = config.USE_CLOSED_CANDLES
        self.use_relative_strength = config.USE_RELATIVE_STRENGTH
        self.use_time_window_filter = config.USE_TIME_WINDOW_FILTER
        self.entry_start_time = config.ENTRY_START_TIME
        self.entry_end_time = config.ENTRY_END_TIME
        self.use_midday_blackout = config.USE_MIDDAY_BLACKOUT
        self.midday_blackout_start = config.MIDDAY_BLACKOUT_START
        self.midday_blackout_end = config.MIDDAY_BLACKOUT_END

        # Flush stale offline Telegram messages on startup so only fresh live commands execute
        self.notifier.poll_commands()

        # Select strategy
        strat_key = strategy_name.lower().strip()
        if strat_key == "supertrend":
            self.strategy = SuperTrendStrategy(period=10, multiplier=3.0)
        elif strat_key == "ema":
            self.strategy = EMACrossoverStrategy(fast_period=9, slow_period=21)
        elif strat_key == "rsi":
            self.strategy = RSIMeanReversionStrategy(period=14, oversold=30.0, overbought=70.0)
        else:
            # Default: Run all strategies together in consensus
            self.strategy = EnsembleMultiStrategy()

        # Holiday Calendar Startup Verification: Fail closed if calendar circular is expired
        max_holiday = max(NSE_HOLIDAYS_2024_2027.keys())
        if datetime.now(IST).date() > max_holiday:
            raise RuntimeError(
                f"NSE Holiday Calendar circular expired (covered through {max_holiday}). "
                f"Update NSE holiday circular in src/agent.py before trading."
            )

        # Mode-specific state file separation (Blocker #2 & Test Isolation)
        if self.mode == "TEST":
            mode_suffix = "test"
        elif self.mode == "PAPER":
            mode_suffix = "paper"
        else:
            mode_suffix = "live"

        self.positions_log_file = DATA_DIR / f"active_positions_{mode_suffix}.json"
        self.trades_log_file = DATA_DIR / f"{mode_suffix}_trades.json"

        # Persistent tracking of active positions opened by this agent
        self.active_positions: dict[str, dict[str, Any]] = self._load_active_positions()

        # Broker State Reconciliation on startup (Broker is single source of truth in LIVE mode)
        self.active_positions, _ = self.order_manager.reconcile_with_broker(self.active_positions)
        self._save_active_positions()

    def _load_active_positions(self) -> dict[str, Any]:
        """
        Loads persisted open positions. A missing file is a fresh start; a corrupt file
        raises ``StateFileCorruptError`` (fail closed) instead of pretending there are no
        positions while the broker may still hold some.
        """
        return load_json_state(self.positions_log_file, expected_type=dict, default_factory=dict)

    def _save_active_positions(self):
        try:
            atomic_write_json(self.positions_log_file, self.active_positions)
        except Exception as e:
            print(f"[Warning] Failed to save active positions: {e}")

    def _record_closed_trade(self, trade_record: dict[str, Any]):
        """Persists completed roundtrip trade into mode-specific trades ledger."""
        try:
            trades = load_json_state(self.trades_log_file, expected_type=list, default_factory=list)
        except StateFileCorruptError as e:
            # Preserve the unreadable ledger for manual recovery instead of overwriting it.
            moved = quarantine_corrupt_file(self.trades_log_file)
            print(f"[Warning] Trade ledger corrupt ({e}); quarantined to {moved}. Starting new.")
            trades = []
        trades.append(trade_record)
        try:
            atomic_write_json(self.trades_log_file, trades)
        except Exception as e:
            print(f"[Warning] Failed to record closed trade: {e}")
        print(
            f"💾 [Trade Logged] PnL: INR {trade_record['pnl']:+,.2f} ({trade_record['return_pct']:+,.2f}%) [{self.mode}]"
        )

    def is_market_open(self) -> tuple[bool, str]:
        """Checks if current time in IST is within trading hours, not a weekend, and not an official NSE/BSE holiday."""
        return is_market_open()

    def square_off_all_positions(self, reason: str = "3:15 PM Intraday Cutoff"):
        """
        Closes all active open positions (both in PAPER and LIVE modes):
        1. Cancels registered exchange Stop-Loss orders before placing exits.
        2. Executes market SELL orders.
        3. Computes exact gross and net PnL after Indian statutory taxes & Zerodha fees.
        4. Logs completed trades to paper_trades.json or live_trades.json.
        5. Updates RiskManager realized PnL.
        6. Clears and saves active_positions dictionary.
        """
        if not self.active_positions:
            print(f"[{self.mode}] No active open positions to square off.")
            return

        print(f"\n⏰ [{self.mode} SQUARE-OFF TRIGGERED] Reason: {reason}")
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")

        # Cancel all open/pending exchange orders first to eliminate resting risk
        self.order_manager.cancel_all_pending_orders(product="MIS")

        symbols_to_close = list(self.active_positions.keys())
        from src.common.data_loader import SYMBOL_ALIASES

        tsym_map = {s: SYMBOL_ALIASES.get(s.upper(), s.upper()) for s in symbols_to_close}
        quotes = self.order_manager.get_quotes(list(tsym_map.values())) if tsym_map else {}

        for symbol in symbols_to_close:
            pos = self.active_positions.get(symbol)
            if not pos:
                continue

            qty = pos.get("quantity", 0)
            entry = pos.get("entry_price", 0.0)
            sl_order_id = pos.get("sl_order_id")

            # Blocker #9 Fix: Cancel open exchange SL order BEFORE sending exit order
            if sl_order_id:
                self.order_manager.cancel_order(sl_order_id)

            # Get current market price
            exit_price = entry
            try:
                trading_symbol = tsym_map.get(symbol, symbol.upper())
                q = quotes.get(f"NSE:{trading_symbol}") or quotes.get(trading_symbol, {})
                exit_price = float(q.get("last_price", entry))
            except Exception:
                exit_price = entry

            exit_result = self.order_manager.place_order(
                symbol=symbol,
                transaction_type="SELL",
                quantity=qty,
                order_type="MARKET",
                price=exit_price,
                product="MIS",
            )

            # Phantom Exit Guard: Only record trade and delete position IF exit confirmed by order manager
            if exit_result.get("status") == "partial":
                part_qty = int(exit_result.get("quantity", 0))
                rem_qty = int(exit_result.get("remaining_quantity", qty - part_qty))
                actual_exit_price = float(exit_result.get("price", exit_price))
                gross_pnl = round((actual_exit_price - entry) * part_qty, 2)
                ret_pct = (
                    round(((actual_exit_price - entry) / entry) * 100, 2) if entry > 0 else 0.0
                )
                charges_info = calculate_indian_market_charges(entry, actual_exit_price, part_qty)
                total_charges = charges_info["total_charges"]
                net_pnl = round(gross_pnl - total_charges, 2)

                partial_trade = {
                    "symbol": symbol,
                    "entry_time": pos.get("entry_time", now_str),
                    "exit_time": now_str,
                    "quantity": part_qty,
                    "entry_price": entry,
                    "exit_price": actual_exit_price,
                    "gross_pnl": gross_pnl,
                    "charges": total_charges,
                    "charges_breakdown": charges_info,
                    "pnl": net_pnl,
                    "net_pnl": net_pnl,
                    "return_pct": ret_pct,
                    "exit_reason": f"Partial Square-Off: {reason}",
                    "mode": self.mode,
                }
                self._record_closed_trade(partial_trade)
                self.order_manager.risk_manager.record_trade_result(net_pnl)
                pos["quantity"] = rem_qty
                if self.mode == "LIVE" and rem_qty > 0 and pos.get("stop_loss"):
                    new_sl_id = self.order_manager.place_stop_loss_order(
                        symbol=symbol,
                        quantity=rem_qty,
                        trigger_price=float(pos["stop_loss"]),
                        product="MIS",
                    )
                    pos["sl_order_id"] = new_sl_id
                continue
            elif exit_result.get("status") != "success":
                print(
                    f"❌ [{self.mode} Square-Off Failed] Exit order for {symbol} failed: {exit_result.get('reason')}. Retaining position in state."
                )
                continue

            actual_exit_price = exit_result.get("price", exit_price)
            gross_pnl = round((actual_exit_price - entry) * qty, 2)
            ret_pct = round(((actual_exit_price - entry) / entry) * 100, 2) if entry > 0 else 0.0

            # Calculate exact Indian statutory fees & Zerodha brokerage
            charges_info = calculate_indian_market_charges(entry, actual_exit_price, qty)
            total_charges = charges_info["total_charges"]
            net_pnl = round(gross_pnl - total_charges, 2)

            raw_planned_r = pos.get("planned_risk")
            planned_risk = (
                float(raw_planned_r)
                if raw_planned_r is not None
                else round(abs(entry - float(pos.get("stop_loss", entry))) * qty, 2)
            )
            r_multiple = round(net_pnl / planned_risk, 2) if planned_risk > 0 else 0.0

            trade_record = {
                "symbol": symbol,
                "entry_time": pos.get("entry_time", now_str),
                "exit_time": now_str,
                "quantity": qty,
                "entry_price": entry,
                "exit_price": actual_exit_price,
                "gross_pnl": gross_pnl,
                "charges": total_charges,
                "charges_breakdown": charges_info,
                "pnl": net_pnl,
                "net_pnl": net_pnl,
                "planned_risk": planned_risk,
                "r_multiple": r_multiple,
                "conviction_score": pos.get("conviction_score", 0.0),
                "return_pct": ret_pct,
                "exit_reason": f"Square-Off ({reason})",
                "mode": self.mode,
            }

            self._record_closed_trade(trade_record)
            self.order_manager.risk_manager.record_trade_result(net_pnl)

            self.notifier.alert_trade_closed(
                self.mode,
                symbol,
                f"Square-Off ({reason})",
                gross_pnl,
                ret_pct,
                actual_exit_price,
                net_pnl=net_pnl,
                charges=total_charges,
                remaining_budget=self.daily_budget,
            )

            del self.active_positions[symbol]

        self._save_active_positions()
        print(f"✅ [{self.mode} Square-Off Completed] All open positions squared off and logged.")

    def get_live_portfolio_margin(self) -> tuple[float, str]:
        """
        Fetches live available equity margin (cash + collateral) directly from Zerodha Kite Connect.
        Dynamically adjusts the trading budget to scale position sizing with live portfolio equity.
        """
        try:
            kite = get_kite_client()
            margins = kite.margins(segment="equity")
            net_margin = float(margins.get("net", 0.0))
            avail = margins.get("available", {})
            live_bal = float(avail.get("live_balance", 0.0))
            collateral = float(avail.get("collateral", 0.0))

            target_margin = net_margin if net_margin > 0 else (live_bal + collateral)
            if target_margin > 0:
                base_budget = target_margin * self.margin_utilization_pct
                effective_budget = round(base_budget * self.mis_leverage_multiplier, 2)
                desc = (
                    f"Zerodha Live Net Margin: ₹{target_margin:,.2f} "
                    f"({int(self.margin_utilization_pct * 100)}% deployed x {self.mis_leverage_multiplier:.1f}x MIS Leverage = ₹{effective_budget:,.2f})"
                )
                return effective_budget, desc
        except Exception:
            pass
        fallback_with_leverage = round(self.fallback_daily_budget * self.mis_leverage_multiplier, 2)
        return (
            fallback_with_leverage,
            f"Fallback Static Config: ₹{fallback_with_leverage:,.2f} ({self.mis_leverage_multiplier:.1f}x Leverage)",
        )

    def should_square_off(self) -> bool:
        """Checks if it is past intraday cutoff (3:15 PM IST)."""
        now = datetime.now(IST)
        return now.time() >= INTRADAY_SQUARE_OFF

    def is_within_entry_window(self) -> tuple[bool, str]:
        """
        Validates if current time is within allowed entry window (e.g. 09:45 - 14:15 IST).
        Filters morning opening auction/gap volatility, midday lunch consolidation chop,
        and late intraday time-decay.
        """
        if not self.use_time_window_filter:
            return True, "Time window filter disabled"
        now_t = datetime.now(IST).time()
        try:
            sh, sm = map(int, self.entry_start_time.split(":"))
            eh, em = map(int, self.entry_end_time.split(":"))
            start_t = dtime(sh, sm)
            end_t = dtime(eh, em)
        except Exception:
            start_t = dtime(9, 45)
            end_t = dtime(14, 15)

        if now_t < start_t:
            return (
                False,
                f"Morning volatility buffer (09:15 - {self.entry_start_time} IST)",
            )
        if now_t > end_t:
            return False, f"Late intraday decay window (post-{self.entry_end_time} IST)"

        # Midday lunch consolidation blackout (11:30 - 13:15 IST)
        if self.use_midday_blackout:
            try:
                b_sh, b_sm = map(int, self.midday_blackout_start.split(":"))
                b_eh, b_em = map(int, self.midday_blackout_end.split(":"))
                blackout_start = dtime(b_sh, b_sm)
                blackout_end = dtime(b_eh, b_em)
                if blackout_start <= now_t <= blackout_end:
                    return (
                        False,
                        f"Midday lunch consolidation blackout ({self.midday_blackout_start} - {self.midday_blackout_end} IST)",
                    )
            except Exception:
                pass

        return True, "Within allowed intraday entry window"

    def _scan_symbol_worker(
        self, symbol: str, with_news: bool, benchmark_df: Any | None = None
    ) -> dict[str, Any] | None:
        """Worker thread to fetch candles, compute strategy consensus, indicators, and news for one stock."""
        try:
            df = get_historical_candles(symbol, period=self.period, interval=self.interval)
            analyzed_df = self.strategy.generate_signals(df)

            # Institutional Indicators: Intraday VWAP, ATR Volatility & Trend Strength (ADX)
            analyzed_df["vwap"] = calculate_vwap(analyzed_df)
            analyzed_df["atr"] = calculate_atr(analyzed_df, period=14)
            analyzed_df["adx"] = calculate_adx(analyzed_df, period=14)
            upper_bb, mid_bb, lower_bb = calculate_bollinger_bands(
                analyzed_df, period=20, num_std=2.0
            )
            analyzed_df["upper_bb"] = upper_bb
            rvol = calculate_relative_volume(analyzed_df, window=20)

            # Closed-Candle Signal Integrity:
            # When use_closed_candles is True, evaluate strategy signal on the last fully closed candle (iloc[-2]).
            # This completely eliminates mid-bar repainting and false breakout whipsaws on 15m intervals.
            # Latest execution price is still taken from the current forming tick (iloc[-1]).
            if self.use_closed_candles and len(analyzed_df) >= 2:
                signal_candle = analyzed_df.iloc[-2]
            else:
                signal_candle = analyzed_df.iloc[-1]

            latest_candle = analyzed_df.iloc[-1]
            latest_close = float(latest_candle["Close"])
            latest_signal = int(signal_candle["signal"])
            latest_vwap = round(float(latest_candle.get("vwap", latest_close)), 2)
            latest_atr = round(float(latest_candle.get("atr", latest_close * 0.015)), 2)
            latest_adx = round(float(signal_candle.get("adx", 25.0)), 1)
            above_vwap = bool(latest_close >= latest_vwap)

            # Relative Strength vs Benchmark (NIFTY 50)
            relative_strength = 0.0
            if self.use_relative_strength and benchmark_df is not None:
                relative_strength = calculate_relative_strength(df, benchmark_df, window=10)

            action = "HOLD"
            if latest_signal == 1:
                action = "BUY (Bullish)"
            elif latest_signal == -1:
                action = "SELL / EXIT (Bearish)"

            votes_tag = ""
            if "buy_votes" in signal_candle:
                bv = int(signal_candle["buy_votes"])
                sv = int(signal_candle["sell_votes"])
                if latest_signal == 1:
                    votes_tag = f"[{bv}/3 Strategies: BUY]"
                elif latest_signal == -1:
                    votes_tag = f"[{sv}/3 Strategies: SELL]"
                else:
                    votes_tag = f"[{bv} Buy, {sv} Sell: HOLD]"

            news_sentiment = "UNKNOWN"
            news_headline = ""
            news_score = 0.0
            if with_news:
                try:
                    news_data = fetch_stock_news(symbol, limit=2)
                    summary = news_data.get("sentiment_summary", {})
                    news_sentiment = summary.get("overall_label", "UNKNOWN")
                    news_score = float(
                        summary.get("overall_score", summary.get("average_score", 0.0))
                    )
                    articles = news_data.get("articles", [])
                    if articles:
                        news_headline = articles[0].get("title", "")
                except Exception:
                    news_sentiment = "UNKNOWN"

            buy_votes = (
                int(signal_candle.get("buy_votes", 0)) if "buy_votes" in signal_candle else 0
            )
            sell_votes = (
                int(signal_candle.get("sell_votes", 0)) if "sell_votes" in signal_candle else 0
            )
            rsi_val = (
                round(float(signal_candle.get("rsi", 50.0)), 1) if "rsi" in signal_candle else None
            )
            sector = self.stock_sectors.get(symbol, "General")
            vol_val = float(signal_candle.get("Volume", signal_candle.get("volume", 0.0)))
            turnover_15m = round(vol_val * latest_close, 2)

            return {
                "symbol": symbol,
                "price": round(latest_close, 2),
                "signal": latest_signal,
                "action": action,
                "candle_timestamp": str(
                    signal_candle.name
                    if hasattr(signal_candle, "name")
                    else signal_candle.get("date", "")
                ),
                "news_sentiment": news_sentiment,
                "news_headline": news_headline,
                "news_score": news_score,
                "votes_tag": votes_tag,
                "buy_votes": buy_votes,
                "sell_votes": sell_votes,
                "rsi": rsi_val,
                "vwap": latest_vwap,
                "atr": latest_atr,
                "upper_bb": round(float(latest_candle.get("upper_bb", latest_close * 1.05)), 2),
                "above_vwap": above_vwap,
                "relative_strength": relative_strength,
                "adx": latest_adx,
                "rvol": rvol,
                "volume": vol_val,
                "turnover_15m": turnover_15m,
                "sector": sector,
                "df": df,
            }
        except Exception as e:
            return {"symbol": symbol, "error": str(e)}

    def scan_watchlist(self, with_news: bool = True) -> list[dict[str, Any]]:
        """
        Scans all symbols in the watchlist in parallel using ThreadPoolExecutor.
        Achieves ~10x speedup across 40+ stocks.
        """
        signals = []
        print("\n" + "=" * 65)
        print(f"🔍 PARALLEL SCAN ({len(self.watchlist)} stocks) | Strategy: {self.strategy.name}")
        print("=" * 65)

        # Pre-fetch Benchmark (NIFTY 50) data once for Relative Strength calculations
        benchmark_df = None
        if self.use_relative_strength:
            try:
                benchmark_df = get_historical_candles(
                    config.BENCHMARK_INDEX, period="5d", interval=self.interval
                )
            except Exception as e:
                print(
                    f"[Warning] Could not fetch benchmark {config.BENCHMARK_INDEX} for Relative Strength: {e}"
                )

        # Run concurrent workers across watchlist
        results = {}
        with ThreadPoolExecutor(max_workers=8) as executor:
            future_to_symbol = {
                executor.submit(self._scan_symbol_worker, sym, with_news, benchmark_df): sym
                for sym in self.watchlist
            }
            for future in as_completed(future_to_symbol):
                sym = future_to_symbol[future]
                try:
                    res = future.result()
                    results[sym] = res
                except Exception as e:
                    results[sym] = {"symbol": sym, "error": str(e)}

        # Data integrity check: abort cycle if too many symbols fail data retrieval
        error_count = sum(1 for r in results.values() if "error" in r)
        if error_count > 5:
            print(
                f"\n🚨 [DATA FEED INTEGRITY HALT] {error_count} symbols failed data retrieval (Threshold: 5)."
            )
            print("   Aborting cycle to prevent trading on a corrupted or disrupted exchange feed.")
            return []

        # Output results in original watchlist order
        for symbol in self.watchlist:
            res = results.get(symbol)
            if not res:
                continue

            if "error" in res:
                print(f" • {symbol:<12} | Error fetching data: {res['error']}")
            else:
                signals.append(res)
                price = res["price"]
                action = res["action"]
                votes_tag = res["votes_tag"]
                news_sentiment = res["news_sentiment"]

                if with_news:
                    if votes_tag:
                        print(
                            f" • {symbol:<12} | Price: ₹{price:>8.2f} | Consensus: {action:<18} {votes_tag:<24} | News: {news_sentiment}"
                        )
                    else:
                        print(
                            f" • {symbol:<12} | Price: ₹{price:>8.2f} | Signal: {action:<20} | News: {news_sentiment}"
                        )
                else:
                    print(f" • {symbol:<12} | Price: ₹{price:>8.2f} | Signal: {action} {votes_tag}")

        return signals

    def calculate_conviction_score(self, item: dict[str, Any]) -> float:
        """
        Calculates Quantitative Multi-Factor Conviction Score (0 to 100):
        1. Strategy Consensus (up to 25 pts): 3/3 = 25 pts, 2/3 = 18 pts
        2. Relative Strength vs NIFTY 50 (up to 20 pts):
            * RS >= +1.0% outperformance: 20 pts
            * RS > 0.0% outperformance: 14 pts
            * RS <= 0.0% (lagging market): 0 pts
        3. Institutional VWAP Support (15 pts): Price >= VWAP = +15 pts, Price < VWAP = 0 pts
        4. ADX Trend Strength (up to 15 pts):
            * ADX >= 25.0 (Strong trend): 15 pts
            * ADX 22.0 - 25.0 (Moderate trend): 10 pts
            * ADX < 22.0 (Chop / consolidation): 0 pts
        5. Relative Volume (RVol) Confirmation (up to 10 pts):
            * RVol >= 1.50x (Heavy institutional volume): 10 pts
            * RVol >= 1.25x (Above-average volume): 7 pts
            * RVol >= 1.00x (Average volume): 4 pts
            * RVol < 1.00x (Thin retail volume): 0 pts
        6. News Sentiment (up to 10 pts): BULLISH = 10 pts, NEUTRAL = 7 pts, BEARISH = 0 pts
        7. RSI Momentum Runway (up to 5 pts):
            * RSI 40-60 (optimal breakout headroom): 5 pts
            * RSI < 40 or 60-68: 2 pts
            * RSI >= 68 (near overbought): 0 pts
        """
        score = 0.0

        # 1. Consensus Agreement (25 pts max)
        buy_votes = item.get("buy_votes", 2)
        if buy_votes >= 3:
            score += 25.0
        elif buy_votes == 2:
            score += 20.0
        else:
            score += 8.0

        # 2. Relative Strength vs Benchmark (20 pts max)
        rs = item.get("relative_strength", 0.0)
        if rs >= 1.0:
            score += 20.0
        elif rs > 0.0:
            score += 14.0
        else:
            score += 0.0

        # 3. Institutional VWAP Support (15 pts) - Fail closed: 0 pts if missing
        if item.get("above_vwap", False):
            score += 15.0

        # 4. ADX Trend Strength (15 pts max) - Fail closed: default 0.0 if missing
        adx = item.get("adx") or 0.0
        if adx >= 25.0:
            score += 15.0
        elif adx >= 22.0:
            score += 10.0
        else:
            score += 0.0

        # 5. Relative Volume (RVol) Confirmation (10 pts max) - Fail closed: default 0.0 if missing
        rvol = item.get("rvol") or 0.0
        if rvol >= 1.5:
            score += 10.0
        elif rvol >= 1.25:
            score += 7.0
        elif rvol >= 1.0:
            score += 4.0
        else:
            score += 0.0

        # 6. News Sentiment (10 pts max) - Only verified news receives points!
        news = str(item.get("news_sentiment", "UNKNOWN")).upper()
        if news == "BULLISH":
            score += 10.0
        elif news == "NEUTRAL":
            score += 5.0
        else:
            # UNKNOWN, ERROR, BEARISH get strictly 0 points
            score += 0.0

        # 7. RSI Momentum Runway (5 pts max)
        rsi = item.get("rsi")
        if rsi is not None:
            if 40.0 <= rsi <= 60.0:
                score += 5.0
            elif rsi < 40.0 or (60.0 < rsi <= 68.0):
                score += 2.0
            else:
                score += 0.0
        else:
            score += 0.0

        return round(score, 1)

    def monitor_active_positions(self, signals: list[dict[str, Any]] | None = None) -> int:
        """
        PHASE 1: Monitors active positions independently of watchlist scanner results.
        Evaluates dynamic ATR trailing stops, time stops, gap-down SL watchdog, and target exits.
        Returns the number of remaining open positions.
        """
        if not self.active_positions:
            return 0

        signal_map = {}
        if signals:
            signal_map = {item["symbol"]: item for item in signals if "error" not in item}

        active_symbols = list(self.active_positions.keys())
        for symbol in active_symbols:
            pos = self.active_positions.get(symbol)
            if not pos:
                continue

            # Sourcing price and signal: prefer scan result if fresh, otherwise fetch live
            price = None
            signal = 0
            if signal_map and symbol in signal_map:
                price = signal_map[symbol].get("price")
                signal = signal_map[symbol].get("signal", 0)

            if price is None:
                try:
                    from src.common.data_loader import SYMBOL_ALIASES

                    trading_symbol = SYMBOL_ALIASES.get(symbol, symbol)
                    q = self.order_manager.get_quotes([trading_symbol])
                    price = float(
                        (q.get(f"NSE:{trading_symbol}") or q.get(trading_symbol, {})).get(
                            "last_price", 0.0
                        )
                    )
                except Exception as e:
                    print(
                        f"⚠️ [MONITOR WARNING] Failed to fetch live quote for active position {symbol}: {e}"
                    )
                    price = None

            # Fallback signal calculation for active holding if not present in scan
            if signal == 0:
                try:
                    from src.common.data_loader import get_historical_candles

                    df_sym = get_historical_candles(symbol, period="5d", interval=self.interval)
                    if df_sym is not None and len(df_sym) >= 5:
                        df_sym = self.strategy.generate_signals(df_sym)
                        last_c = df_sym.iloc[-2] if len(df_sym) >= 2 else df_sym.iloc[-1]
                        signal = int(last_c.get("signal", last_c.get("Signal", 0)))
                except Exception:
                    signal = 0

            # Guard against unverified prices: do not fake price = entry_price
            if price is None or price <= 0:
                sl_order_id = pos.get("sl_order_id")
                if self.mode == "LIVE" and sl_order_id:
                    sl_status, sl_details = self.order_manager._poll_order_status(
                        sl_order_id, max_retries=1
                    )
                    if sl_status == "COMPLETE":
                        price = float(sl_details.get("average_price", pos.get("entry_price", 0.0)))
                    else:
                        print(
                            f"⚠️ [PRICE FEED WARNING] Real-time price unavailable for active position {symbol}. Skipping cycle."
                        )
                        continue
                else:
                    print(
                        f"⚠️ [PRICE FEED WARNING] Real-time price unavailable for active position {symbol}. Skipping cycle."
                    )
                    continue

            qty = pos.get("quantity", 0)
            entry = pos.get("entry_price", 0.0)
            sl = pos.get("stop_loss", 0.0)
            tp = pos.get("target", 0.0)
            peak_price = pos.get("peak_price", entry)
            sl_order_id = pos.get("sl_order_id")

            # Track peak price reached since entry
            if price > peak_price:
                pos["peak_price"] = price
                peak_price = price

            atr_val = pos.get("atr", entry * 0.008)
            is_runner = pos.get("is_runner", False)

            # Lever #1: ATR-Based Trailing Stop & Breakeven Lock
            profit_in_atr = (peak_price - entry) / atr_val if atr_val > 0 else 0.0
            if (
                config.USE_BREAKEVEN_LOCK
                and not pos.get("breakeven_locked", False)
                and profit_in_atr >= config.BREAKEVEN_TRIGGER_ATR
            ):
                be_sl = max(sl, round(entry * (1.0 + config.BREAKEVEN_BUFFER_PCT), 2))
                if be_sl > sl:
                    pos["stop_loss"] = be_sl
                    pos["breakeven_locked"] = True
                    self._save_active_positions()
                    print(
                        f"🔒 [Dynamic Breakeven Lock Active] {symbol}: Locked SL to ₹{be_sl:,.2f} (+{profit_in_atr:.1f}x ATR reached)"
                    )
                    self.notifier.alert_trailing_sl(symbol, be_sl, peak_price)
                    if sl_order_id:
                        self.order_manager.modify_stop_loss(sl_order_id, be_sl)
                    sl = be_sl

            # Partial Profit Taking at Target 1 (50% scale out)
            target_1 = pos.get("target_1", 0.0)
            if (
                config.USE_PARTIAL_PROFIT
                and not pos.get("partial_taken", False)
                and target_1 > 0
                and price >= target_1
            ):
                part_qty = max(1, int(qty * config.PARTIAL_TP_RATIO))
                if part_qty < qty:
                    print(
                        f"\n🎯 [Target 1 Hit — Partial Profit] {symbol}: Scaling out {part_qty}/{qty} shares @ ₹{price:,.2f} (Target 1: ₹{target_1:,.2f})"
                    )
                    part_result = self.order_manager.place_order(
                        symbol=symbol,
                        transaction_type="SELL",
                        quantity=part_qty,
                        order_type="MARKET",
                        price=price,
                        product="MIS",
                    )
                    if part_result.get("status") in ("success", "complete", "partial"):
                        filled_part_qty = int(part_result.get("quantity", part_qty))
                        rem_qty = qty - filled_part_qty
                        pos["quantity"] = rem_qty
                        pos["partial_taken"] = True
                        be_sl = max(sl, round(entry * (1.0 + config.BREAKEVEN_BUFFER_PCT), 2))
                        pos["stop_loss"] = be_sl
                        pos["breakeven_locked"] = True
                        self._save_active_positions()
                        if sl_order_id:
                            self.order_manager.modify_stop_loss(sl_order_id, be_sl)
                        qty = rem_qty
                        sl = be_sl

            if config.TRAILING_STOP_LOSS and profit_in_atr >= 1.0:
                trailed_sl = max(entry, round(peak_price - (1.0 * atr_val), 2))
                if trailed_sl > sl:
                    pos["stop_loss"] = trailed_sl
                    self._save_active_positions()
                    print(
                        f"📈 [ATR Trailing SL Active] {symbol}: Moved SL upwards to ₹{trailed_sl:,.2f} (Peak: ₹{peak_price:,.2f} | +{profit_in_atr:.1f}x ATR)"
                    )
                    self.notifier.alert_trailing_sl(symbol, trailed_sl, peak_price)
                    if sl_order_id:
                        self.order_manager.modify_stop_loss(sl_order_id, trailed_sl)
                    sl = trailed_sl

            should_exit = False
            exit_reason = ""
            exchange_sl_already_filled = False
            actual_fill_price = price

            # Lever #2: Time Stop (Stagnation Exit: 6 bars / 90 mins without +0.4x ATR progress)
            entry_time_str = pos.get("entry_time")
            if entry_time_str:
                try:
                    entry_dt = datetime.strptime(entry_time_str, "%Y-%m-%d %H:%M:%S")
                    if entry_dt.tzinfo is None:
                        entry_dt = IST.localize(entry_dt)
                    elapsed_mins = (datetime.now(IST) - entry_dt).total_seconds() / 60.0
                    if elapsed_mins >= 90.0 and (peak_price - entry) < (0.4 * atr_val):
                        should_exit = True
                        exit_reason = f"Time Stop (Stagnation: {int(elapsed_mins)}m without +0.4x ATR progress)"
                except Exception:
                    pass

            if not should_exit:
                if price <= sl:
                    should_exit = True
                    exit_reason = f"Stop-Loss Hit (Price: ₹{price:,.2f} ≤ SL: ₹{sl:,.2f})"

                    # Gap-Down Watchdog: In LIVE mode, check if exchange SL-Limit already filled
                    if self.mode == "LIVE" and sl_order_id:
                        sl_status, sl_details = self.order_manager._poll_order_status(
                            sl_order_id, max_retries=1
                        )
                        if sl_status == "COMPLETE":
                            exchange_sl_already_filled = True
                            actual_fill_price = float(sl_details.get("average_price", sl))
                            print(
                                f"🛡️ [Exchange SL Confirmed Complete] SL order {sl_order_id} filled @ ₹{actual_fill_price:,.2f}."
                            )
                        else:
                            # Price gapped below SL trigger/limit; cancel pending SL to avoid duplicate sell
                            print(
                                f"⚠️ [Gap-Down Watchdog] Price ₹{price:,.2f} <= SL ₹{sl:,.2f} but SL order is {sl_status}. Cancelling exchange SL and executing market exit..."
                            )
                            self.order_manager.cancel_order(sl_order_id)
                elif not is_runner and price >= tp:
                    should_exit = True
                    exit_reason = f"Target Hit (Price: ₹{price:,.2f} ≥ TP: ₹{tp:,.2f})"
                elif signal == -1:
                    should_exit = True
                    exit_reason = "Strategy Exit Signal (Bearish)"

            if should_exit:
                print(f"\n[Agent Action] Exiting {symbol}: {exit_reason}")
                exit_price_used = actual_fill_price

                if not exchange_sl_already_filled:
                    if sl_order_id:
                        self.order_manager.cancel_order(sl_order_id)

                    exit_result = self.order_manager.place_order(
                        symbol=symbol,
                        transaction_type="SELL",
                        quantity=qty,
                        order_type="MARKET",
                        price=price,
                        product="MIS",
                    )
                    if exit_result.get("status") == "partial":
                        part_qty = int(exit_result.get("quantity", 0))
                        rem_qty = int(exit_result.get("remaining_quantity", qty - part_qty))
                        part_price = float(exit_result.get("price", price))
                        print(
                            f"⚠️ [Partial Exit] {symbol}: Filled {part_qty}/{qty} shares @ ₹{part_price:,.2f}. Retaining {rem_qty} shares."
                        )
                        entry_date = pos.get(
                            "entry_time", datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
                        )
                        gross_pnl = round((part_price - entry) * part_qty, 2)
                        ret_pct = (
                            round(((part_price - entry) / entry) * 100, 2) if entry > 0 else 0.0
                        )
                        charges_info = calculate_indian_market_charges(entry, part_price, part_qty)
                        total_charges = charges_info["total_charges"]
                        net_pnl = round(gross_pnl - total_charges, 2)

                        partial_record = {
                            "symbol": symbol,
                            "entry_time": entry_date,
                            "exit_time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                            "quantity": part_qty,
                            "entry_price": entry,
                            "exit_price": part_price,
                            "gross_pnl": gross_pnl,
                            "charges": total_charges,
                            "charges_breakdown": charges_info,
                            "pnl": net_pnl,
                            "net_pnl": net_pnl,
                            "return_pct": ret_pct,
                            "exit_reason": f"Partial Exit: {exit_reason}",
                            "mode": self.mode,
                        }
                        self._record_closed_trade(partial_record)
                        self.order_manager.risk_manager.record_trade_result(net_pnl)

                        pos["quantity"] = rem_qty
                        if self.mode == "LIVE" and rem_qty > 0 and pos.get("stop_loss"):
                            new_sl_id = self.order_manager.place_stop_loss_order(
                                symbol=symbol,
                                quantity=rem_qty,
                                trigger_price=float(pos["stop_loss"]),
                                product="MIS",
                            )
                            pos["sl_order_id"] = new_sl_id
                        self._save_active_positions()
                        continue
                    elif exit_result.get("status") != "success":
                        print(
                            f"❌ [Exit Order Failed] Could not exit {symbol}: {exit_result.get('reason')}. Retaining in state."
                        )
                        continue
                    exit_price_used = exit_result.get("price", price)

                entry_date = pos.get("entry_time", datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"))
                gross_pnl = round((exit_price_used - entry) * qty, 2)
                ret_pct = round(((exit_price_used - entry) / entry) * 100, 2) if entry > 0 else 0.0

                charges_info = calculate_indian_market_charges(entry, exit_price_used, qty)
                total_charges = charges_info["total_charges"]
                net_pnl = round(gross_pnl - total_charges, 2)

                raw_planned_r = pos.get("planned_risk")
                planned_risk = (
                    float(raw_planned_r)
                    if raw_planned_r is not None
                    else round(abs(entry - float(pos.get("stop_loss", entry))) * qty, 2)
                )
                r_multiple = round(net_pnl / planned_risk, 2) if planned_risk > 0 else 0.0

                trade_record = {
                    "symbol": symbol,
                    "entry_time": entry_date,
                    "exit_time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                    "quantity": qty,
                    "entry_price": entry,
                    "exit_price": exit_price_used,
                    "gross_pnl": gross_pnl,
                    "charges": total_charges,
                    "charges_breakdown": charges_info,
                    "pnl": net_pnl,
                    "net_pnl": net_pnl,
                    "planned_risk": planned_risk,
                    "r_multiple": r_multiple,
                    "conviction_score": pos.get("conviction_score", 0.0),
                    "return_pct": ret_pct,
                    "exit_reason": exit_reason,
                    "mode": self.mode,
                }
                del self.active_positions[symbol]
                self._save_active_positions()
                self._record_closed_trade(trade_record)

                self.order_manager.risk_manager.record_trade_result(net_pnl)
                self.order_manager.set_cooldown(symbol)

                deployed = sum(
                    p.get("quantity", 0) * p.get("entry_price", 0.0)
                    for p in self.active_positions.values()
                )
                pending_budget = max(0.0, self.daily_budget - deployed)

                self.notifier.alert_trade_closed(
                    self.mode,
                    symbol,
                    exit_reason,
                    gross_pnl,
                    ret_pct,
                    exit_price_used,
                    net_pnl=net_pnl,
                    charges=total_charges,
                    remaining_budget=pending_budget,
                )

        return len(self.active_positions)

    def execute_new_entries(self, signals: list[dict[str, Any]], ignore_hours: bool = False):
        """
        PHASE 2: Evaluates candidates, enforces hard fail-closed risk controls,
        conviction ranking, and executes new buy orders.
        """
        available_slots = self.max_open_positions - len(self.active_positions)
        if available_slots <= 0:
            print(
                f"\n💼 [Portfolio Full] Reached maximum {self.max_open_positions} concurrent positions."
            )
            return

        buy_candidates = []
        for item in signals:
            symbol = item.get("symbol")
            if not symbol or item.get("signal") != 1:
                continue

            # Skip if already holding this stock
            if symbol in self.active_positions:
                continue

            # Post-Exit Cooldown Gate (prevents immediate whipsaw re-entry)
            in_cd, cd_msg = self.order_manager.is_in_cooldown(symbol)
            if in_cd:
                print(f"🚫 [COOLDOWN VETO] Skipping #{symbol}: {cd_msg}.")
                continue

            # News sentiment filter gate (Logs exact headline and score behind veto)
            news_sentiment = item.get("news_sentiment", "UNKNOWN")
            if self.use_news_filter and news_sentiment == "BEARISH":
                headline = item.get("news_headline", "Negative market sentiment")
                score_val = item.get("news_score", 0.0)
                print(
                    f"\n🚫 [NEWS FILTER VETO] Technical BUY for {symbol} BLOCKED: Bearish news (Score: {score_val:.2f} | Headline: '{headline}')."
                )
                continue

            # Corporate Actions & Earnings Blackout Check (T-1 to T+1) — Fail Closed

            is_corp_blackout, corp_status, corp_reason = is_corporate_action_blackout(
                symbol, mode=self.mode
            )
            if corp_status == "FAILED" or is_corp_blackout:
                print(f"\n🚫 [EVENT BLACKOUT] Technical BUY for {symbol} BLOCKED: {corp_reason}.")
                continue

            # Institutional VWAP Filter Gate (Fail-closed)
            if self.use_vwap_filter:
                above_vwap = item.get("above_vwap")
                if above_vwap is not True:
                    vwap_val = item.get("vwap", item["price"])
                    print(
                        f"🚫 [VWAP VETO] Technical BUY for {symbol} BLOCKED: ₹{item['price']:.2f} < VWAP ₹{vwap_val:.2f} or VWAP data missing (Failing closed)."
                    )
                    continue

            # Trend Strength Gate (ADX Filter) (Fail-closed)
            if self.use_adx_filter:
                adx_val = item.get("adx")
                if adx_val is None or adx_val < self.adx_threshold:
                    print(
                        f"🚫 [ADX CHOP VETO] Technical BUY for {symbol} BLOCKED: ADX {adx_val} < {self.adx_threshold} or missing (Range-bound/Chop Regime)."
                    )
                    continue

            # Institutional Volume Confirmation Gate (Fail-closed)
            if self.use_volume_filter:
                rvol_val = item.get("rvol")
                if rvol_val is None or rvol_val < self.volume_multiplier:
                    print(
                        f"🚫 [VOLUME VETO] Technical BUY for {symbol} BLOCKED: RVol {rvol_val} < {self.volume_multiplier}x or missing (Lack of Institutional Volume)."
                    )
                    continue

            # Thin-Liquidity Filter: Fails closed if 15-min turnover is missing, zero, or < ₹5 Lakhs
            turnover_15m = item.get("turnover_15m", 0.0)
            if turnover_15m < 500000.0:
                print(
                    f"🚫 [LIQUIDITY VETO] Technical BUY for {symbol} BLOCKED: 15-min turnover ₹{turnover_15m:,.2f} < ₹5,00,000 threshold."
                )
                continue

            # Surveillance / Trade-for-Trade Series Veto (Not MIS-eligible on NSE)
            from src.common.data_loader import (
                SYMBOL_ALIASES,
                check_unexplained_corporate_action_gap,
            )

            trading_sym = str(SYMBOL_ALIASES.get(symbol, symbol) or "")
            if any(trading_sym.endswith(sfx) for sfx in ("-BE", "-BZ", "-SM")):
                print(
                    f"🚫 [SURVEILLANCE VETO] Technical BUY for {symbol} BLOCKED: Trade-for-Trade series ({trading_sym}) is not MIS-eligible."
                )
                continue

            # Corporate Action Unadjusted Gap Veto (Detects 10%+ bar jumps from splits/bonuses)
            if item.get("df") is not None:
                has_gap, gap_msg = check_unexplained_corporate_action_gap(item["df"])
                if has_gap:
                    print(
                        f"🚫 [CORPORATE ACTION GAP VETO] Technical BUY for {symbol} BLOCKED: {gap_msg}."
                    )
                    continue

            # Direct NSE Regulatory Disclosure / Red-Flag Veto (SEBI summons, raids, auditor resignations, CIRP)
            try:
                from src.common.news.nse_disclosures import check_symbol_regulatory_flags

                reg_check = check_symbol_regulatory_flags(symbol, lookback_hours=48)
                if reg_check.get("status") == "FAILED":
                    print(
                        f"🚫 [REGULATORY VETO] Technical BUY for {symbol} BLOCKED: Regulatory feed unavailable/failed ({reg_check.get('reason')}). Failing closed."
                    )
                    continue
                if reg_check.get("has_critical_issue"):
                    print(
                        f"🚫 [REGULATORY FILING VETO] Technical BUY for {symbol} BLOCKED: {reg_check.get('reason')} (Filing detected on NSE within last 48h)."
                    )
                    continue
            except Exception as e:
                print(
                    f"🚫 [REGULATORY VETO] Technical BUY for {symbol} BLOCKED: Regulatory check encountered exception ({e}). Failing closed."
                )
                continue

            score = self.calculate_conviction_score(item)

            # If news is UNKNOWN, require setup to score >= 75 on technicals alone
            if news_sentiment == "UNKNOWN" and score < max(self.min_conviction_score, 75.0):
                print(
                    f"🚫 [CONVICTION GATE] Technical BUY for {symbol} BLOCKED: Unconfirmed news (UNKNOWN) requires score >= {max(self.min_conviction_score, 75.0):.1f} (got {score:.1f})."
                )
                continue

            if score < self.min_conviction_score:
                print(
                    f"🚫 [CONVICTION GATE] Technical BUY for {symbol} BLOCKED: Score {score:.1f} < {self.min_conviction_score} hurdle."
                )
                continue

            item["conviction_score"] = score
            buy_candidates.append(item)

        if not buy_candidates:
            return

        # Sort candidates by conviction score (highest conviction first)
        if self.rank_by_conviction:
            buy_candidates.sort(key=lambda x: x.get("conviction_score", 0), reverse=True)

        print("\n" + "=" * 115)
        print(
            f"🏆 CONVICTION RANKING ENGINE ({len(buy_candidates)} Setups Evaluated | {available_slots} Slots Available | Hurdle: {self.min_conviction_score})"
        )
        print("=" * 115)
        print(
            f" {'Rank':<5} | {'Symbol':<12} | {'Score':<7} | {'Consensus':<8} | {'RS (Nifty)':<11} | {'ADX':<6} | {'RVol':<6} | {'News':<9} | {'VWAP':<9} | {'Sector':<18}"
        )
        print("-" * 115)
        for idx, cand in enumerate(buy_candidates, 1):
            sym = cand["symbol"]
            sc = cand.get("conviction_score", 0)
            bv = f"{cand.get('buy_votes', 2)}/3"
            rs_val = cand.get("relative_strength", 0.0)
            rs_str = f"{rs_val:+.2f}%"
            adx_str = f"{cand.get('adx', 0.0):.1f}"
            rvol_str = f"{cand.get('rvol', 1.0):.2f}x"
            nw = cand.get("news_sentiment", "NEUTRAL")
            vwap_tag = "Above ✅" if cand.get("above_vwap") else "Below ❌"
            sec = cand.get("sector", "General")
            print(
                f" #{idx:<4} | {sym:<12} | {sc:>5.1f}   | {bv:<8} | {rs_str:<11} | {adx_str:<6} | {rvol_str:<6} | {nw:<9} | {vwap_tag:<9} | {sec:<18}"
            )
        print("=" * 115)

        # Calculate current sector exposure in open positions
        current_sector_counts = {}
        for pos_data in self.active_positions.values():
            s_symbol = pos_data.get("symbol")
            sec = self.stock_sectors.get(s_symbol, "General")
            current_sector_counts[sec] = current_sector_counts.get(sec, 0) + 1

        # Execute top-ranked candidates
        if self.order_manager.trades_today_count >= self.order_manager.max_daily_trades:
            print(
                f"\n🔒 [DAILY TRADE LIMIT REACHED] Today's limit of {self.order_manager.max_daily_trades} trade(s) already executed ({self.order_manager.trades_today_count}/{self.order_manager.max_daily_trades}). Preserving capital and locking trading until tomorrow."
            )
            return

        for cand in buy_candidates:
            if available_slots <= 0:
                print(
                    f"\n💼 [Portfolio Full] Reached maximum {self.max_open_positions} concurrent positions."
                )
                break

            symbol = cand["symbol"]
            if self.order_manager.is_pending_reconcile(symbol):
                print(
                    f"\n🚫 [RECONCILE LOCK] Skipping #{symbol}: Order status is unknown pending broker reconciliation."
                )
                continue

            price = cand["price"]
            sector = cand.get("sector")
            if not sector or sector == "General":
                print(
                    f"\n🚫 [SECTOR VETO] Skipping #{symbol}: Unmapped sector classification. Complete sector mapping is required before entry."
                )
                continue
            score = cand.get("conviction_score", 0)
            news_sentiment = cand.get("news_sentiment", "UNKNOWN")

            # Sector Whitelist / Blacklist Governance Check
            if sector in config.SECTOR_BLACKLIST:
                print(
                    f"\n🚫 [SECTOR BLACKLIST] Skipping #{symbol}: Sector '{sector}' is blacklisted from intraday trading."
                )
                continue
            if config.SECTOR_WHITELIST and sector not in config.SECTOR_WHITELIST:
                print(
                    f"\n🚫 [SECTOR WHITELIST] Skipping #{symbol}: Sector '{sector}' is not in allowed sector whitelist."
                )
                continue

            # Sector Concentration Check
            sec_count = current_sector_counts.get(sector, 0)
            if sec_count >= self.max_sector_allocation:
                print(
                    f"\n🚫 [SECTOR LIMIT] Skipping #{symbol}: Sector '{sector}' already has {sec_count} active trades (Max: {self.max_sector_allocation})."
                )
                continue

            # Conglomerate Correlation Cluster Check (Max 1 Tata, Max 1 Reliance)
            group_name = get_conglomerate_group(symbol)
            if group_name:
                active_group_count = sum(
                    1
                    for p in self.active_positions.values()
                    if get_conglomerate_group(p.get("symbol", "")) == group_name
                )
                if active_group_count >= 1:
                    print(
                        f"\n🚫 [GROUP CORRELATION CAP] Skipping #{symbol}: Conglomerate '{group_name}' already has an active trade (Max 1 per group)."
                    )
                    continue

            # Market Depth, Price Band & Circuit Breaker Check (FAIL-CLOSED)
            try:
                from src.common.data_loader import SYMBOL_ALIASES

                trading_symbol = SYMBOL_ALIASES.get(symbol, symbol)
                quote_data = self.order_manager.get_quotes([trading_symbol])
                q_info = quote_data.get(f"NSE:{trading_symbol}") or quote_data.get(
                    trading_symbol, {}
                )
                if not q_info:
                    raise RuntimeError(f"Unable to retrieve live quote data for {trading_symbol}")

                lower_circuit = float(q_info.get("lower_circuit_limit", 0.0))
                upper_circuit = float(q_info.get("upper_circuit_limit", 0.0))
                depth = q_info.get("depth", {})
                buy_depth = depth.get("buy", [])
                sell_depth = depth.get("sell", [])

                # Circuit Limit Proximity Veto (Within 2% of price band limits)
                if lower_circuit > 0 and price <= lower_circuit * 1.02:
                    print(
                        f"\n🚫 [CIRCUIT VETO] Skipping #{symbol}: Price ₹{price:,.2f} is within 2% of Lower Circuit ₹{lower_circuit:,.2f} (Lockup exit risk)."
                    )
                    continue
                if upper_circuit > 0 and price >= upper_circuit * 0.98:
                    print(
                        f"\n🚫 [CIRCUIT VETO] Skipping #{symbol}: Price ₹{price:,.2f} is within 2% of Upper Circuit ₹{upper_circuit:,.2f} (Overextended band risk)."
                    )
                    continue

                # Bid-Ask Spread Veto (Skip if spread > 0.15% of price)
                if buy_depth and sell_depth:
                    best_bid = float(buy_depth[0].get("price", 0.0))
                    best_ask = float(sell_depth[0].get("price", 0.0))
                    if best_bid > 0 and best_ask > 0:
                        spread_pct = ((best_ask - best_bid) / price) * 100
                        if spread_pct > 0.15:
                            print(
                                f"\n🚫 [SPREAD VETO] Skipping #{symbol}: Bid-Ask Spread {spread_pct:.2f}% > 0.15% limit (Bid: ₹{best_bid:,.2f}, Ask: ₹{best_ask:,.2f})."
                            )
                            continue
            except Exception as e:
                print(
                    f"\n🚫 [MECHANICS VETO] Skipping #{symbol}: Unable to verify circuit limits/spread from quote ({e}). Failing closed."
                )
                continue

            # Direct NSE Regulatory Disclosure / Red-Flag Veto (Pre-trade execution check)
            try:
                from src.common.news.nse_disclosures import check_symbol_regulatory_flags

                reg_check = check_symbol_regulatory_flags(symbol, lookback_hours=48)
                if reg_check.get("status") == "FAILED":
                    print(
                        f"\n🚫 [REGULATORY VETO] Skipping #{symbol}: Regulatory feed failed ({reg_check.get('reason')}). Failing closed."
                    )
                    continue
                if reg_check.get("has_critical_issue"):
                    print(
                        f"\n🚫 [REGULATORY FILING VETO] Skipping #{symbol}: {reg_check.get('reason')} (Filing detected on NSE within last 48h)."
                    )
                    continue
            except Exception as e:
                print(
                    f"\n🚫 [REGULATORY VETO] Skipping #{symbol}: Regulatory check exception ({e}). Failing closed."
                )
                continue

            # Volatility Parity Stop-Loss & Target calculation
            if self.use_atr_volatility_sizing and cand.get("atr"):
                atr_val = cand["atr"]
                sl_dist = max(0.5, round(atr_val * self.atr_sl_multiplier, 2))

                # Volatility-Adjusted Target Sizing
                # 1. Target 1 (Partial scale-out): 1.0x ATR
                tp1_dist = max(0.5, round(atr_val * config.ATR_PARTIAL_TP_MULTIPLIER, 2))
                target_1 = round(price + tp1_dist, 2)

                # 2. Target 2 (Runner target):
                tp_mult = self.atr_tp_multiplier
                if score >= 80.0:
                    tp_mult = round(
                        self.atr_tp_multiplier * 1.3, 1
                    )  # 2.0x -> 2.6x ATR on A+ momentum

                # Time-of-day runway decay multiplier:
                now_time = datetime.now(IST).time()
                runway_mult = (
                    0.75 if (config.TIME_OF_DAY_TARGET_DECAY and now_time >= dtime(13, 0)) else 1.00
                )
                tp2_dist = max(1.0, round(atr_val * tp_mult * runway_mult, 2))
                target = round(price + tp2_dist, 2)

                # Upper Volatility Band Cap (Upper Bollinger Band 20, 2.0 sigma):
                if config.VOLATILITY_TARGET_BAND_CAP and cand.get("upper_bb"):
                    upper_bb = float(cand["upper_bb"])
                    if upper_bb > target_1:
                        target = min(target, round(upper_bb, 2))

                stop_loss = round(price - sl_dist, 2)
                risk_per_share = sl_dist
                sizing_label = f"ATR Volatility (SL: -{self.atr_sl_multiplier}x ATR = ₹{sl_dist:,.2f}, TP1: +{config.ATR_PARTIAL_TP_MULTIPLIER}x ATR = ₹{tp1_dist:,.2f}, TP2: ₹{target:,.2f})"
            else:
                target_1 = round(price * (1 + config.TARGET_PCT * 0.5), 2)
                stop_loss = round(price * (1 - config.STOP_LOSS_PCT), 2)
                target = round(price * (1 + config.TARGET_PCT), 2)
                risk_per_share = max(0.01, price - stop_loss)
                sizing_label = f"Fixed Stop-Loss ({config.STOP_LOSS_PCT * 100:.1f}%)"

            # Lever #5: Sizing by Edge (Scale allocation by conviction score)
            base_slot_budget = self.daily_budget / self.max_open_positions
            if self.max_open_positions == 1:
                # If only one stock is traded, deploy the whole available margin budget
                conviction_mult = 1.00
                max_capital_per_slot = round(base_slot_budget, 2)
                effective_risk_cap = max(config.MAX_RISK_PER_TRADE, 1000.0)
                qty_by_risk = int(effective_risk_cap / risk_per_share) if risk_per_share > 0 else 0
                qty_by_capital = int(max_capital_per_slot / price) if price > 0 else 0
                qty = min(qty_by_risk, qty_by_capital)
            else:
                if score >= 85.0:
                    conviction_mult = 1.00  # A+ Prime Momentum Setup
                elif score >= 80.0:
                    conviction_mult = 0.85  # Strong Setup
                else:
                    conviction_mult = 0.70  # Baseline Setup (Score 70-80)

                # Unconfirmed News Haircut: Reduce size by 20% if news sentiment is UNKNOWN
                if news_sentiment == "UNKNOWN":
                    conviction_mult = round(conviction_mult * 0.80, 2)

                max_capital_per_slot = round(base_slot_budget * conviction_mult, 2)

                # Dual-Constraint Position Sizing:
                qty_by_risk = (
                    int(config.MAX_RISK_PER_TRADE / risk_per_share) if risk_per_share > 0 else 0
                )
                qty_by_capital = int(max_capital_per_slot / price) if price > 0 else 0
                qty = min(qty_by_risk, qty_by_capital)

            if qty_by_risk <= 0 or qty_by_capital <= 0:
                print(
                    f"🚫 [SIZING VETO] Skipping #{symbol}: Sized quantity is 0 (Slot budget ₹{max_capital_per_slot:,.2f} or risk cap ₹{config.MAX_RISK_PER_TRADE:,.2f} cannot support 1 share @ ₹{price:,.2f})."
                )
                continue
            qty = min(qty_by_risk, qty_by_capital)
            order_cost = round(price * qty, 2)

            # Lever #4: Minimum Target vs Roundtrip Cost Ratio Check (Friction Gate)
            expected_profit = round((target - price) * qty, 2)
            statutory_charges = calculate_indian_market_charges(price, target, qty)["total_charges"]
            est_slippage = price * qty * 2.0 * config.PAPER_SLIPPAGE_PCT
            est_friction = round(statutory_charges + est_slippage, 2)
            if expected_profit < (5.0 * est_friction):
                print(
                    f"🚫 [FRICTION VETO] Skipping #{symbol}: Expected profit ₹{expected_profit:,.2f} is < 5x roundtrip friction ₹{est_friction:,.2f} (Charges: ₹{statutory_charges:,.2f} + Slippage: ₹{est_slippage:,.2f})."
                )
                continue

            print(
                f"\n[Agent Action] Executing Top-Ranked #{symbol} (Score: {score:.1f} | Sector: {sector})..."
            )
            print(f"               Risk Model : {sizing_label}")
            print(
                f"               Allocating : {qty} shares @ ₹{price:,.2f} = ₹{order_cost:,.2f} (Slot Limit: ₹{max_capital_per_slot:,.2f} [{int(conviction_mult * 100)}% Conviction Scaling])"
            )

            # Unified Pre-Trade Validation Service (Enforces atomic validation of all limits)
            intent = OrderIntent(
                symbol=symbol,
                transaction_type="BUY",
                quantity=qty,
                price=price,
                stop_loss_price=stop_loss,
                target_price=target,
                product="MIS",
                sector=sector,
                conviction_score=score,
                reason=f"Top-Ranked Consensus Setup (Score: {score:.1f})",
            )
            cand_group = get_conglomerate_group(symbol)
            active_conglomerates = {
                get_conglomerate_group(p.get("symbol", ""))
                for p in self.active_positions.values()
                if get_conglomerate_group(p.get("symbol", "")) is not None
            }

            # Fetch verified available live equity margin immediately before pre-trade validation
            verified_margin = self.order_manager.get_available_margin()

            intent_approved, intent_reason = self.order_manager.pre_trade_validator.validate_intent(
                intent=intent,
                active_positions=self.active_positions,
                sector_counts=current_sector_counts,
                active_conglomerates=active_conglomerates,
                conglomerate_group=cand_group,
                available_margin=verified_margin,
                deployed_capital=sum(
                    p.get("quantity", 0) * p.get("entry_price", 0.0)
                    for p in self.active_positions.values()
                ),
            )
            if not intent_approved:
                print(f"🚫 [PRE-TRADE VETO] Skipping #{symbol}: {intent_reason}")
                continue

            order_result = self.order_manager.place_order(
                symbol=symbol,
                transaction_type="BUY",
                quantity=qty,
                order_type="MARKET",
                price=price,
                product="MIS",
                stop_loss_price=stop_loss,
                target_price=target,
                sector=sector,
                conviction_score=score,
                reason=intent.reason,
                idempotency_key=str(cand.get("candle_timestamp", "")),
            )

            if order_result.get("status") == "success":
                filled_qty = order_result.get("quantity", qty)
                actual_price = order_result.get("price", price)
                planned_risk = round(risk_per_share * filled_qty, 2)
                self.active_positions[symbol] = {
                    "symbol": symbol,
                    "entry_time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                    "entry_price": actual_price,
                    "quantity": filled_qty,
                    "stop_loss": stop_loss,
                    "target": target,
                    "target_1": target_1,
                    "initial_quantity": filled_qty,
                    "partial_taken": False,
                    "breakeven_locked": False,
                    "peak_price": actual_price,
                    "sector": sector,
                    "atr": cand.get("atr", risk_per_share),
                    "conviction_score": score,
                    "planned_risk": planned_risk,
                    "is_runner": bool(score >= 85.0),
                    "order_id": order_result.get("order_id"),
                    "sl_order_id": order_result.get("sl_order_id"),
                }
                self._save_active_positions()

                deployed = sum(
                    p.get("quantity", 0) * p.get("entry_price", 0.0)
                    for p in self.active_positions.values()
                )
                pending_budget = max(0.0, self.daily_budget - deployed)

                live_bal = None
                if self.mode == "LIVE":
                    try:
                        kite = get_kite_client()
                        live_bal = float(
                            kite.margins()
                            .get("equity", {})
                            .get("available", {})
                            .get("live_balance", 0.0)
                        )
                    except Exception:
                        pass

                self.notifier.alert_order_placed(
                    self.mode,
                    symbol,
                    "BUY",
                    filled_qty,
                    actual_price,
                    stop_loss,
                    target,
                    remaining_budget=pending_budget,
                    available_balance=live_bal,
                )

                current_sector_counts[sector] = current_sector_counts.get(sector, 0) + 1
                available_slots -= 1
            elif order_result.get("status") == "unknown":
                print(
                    f"⚠️ [EXECUTION UNCERTAIN] Order for {symbol} returned UNKNOWN status. Blocked pending broker reconciliation."
                )
                self.order_manager.pending_reconcile_symbols.add(symbol)

    def evaluate_and_trade(
        self,
        signals: list[dict[str, Any]],
        allow_longs: bool = True,
        ignore_hours: bool = False,
    ):
        """
        Backward-compatible orchestrator: monitors active positions first, then executes new entries.
        """
        # PHASE 1: Always monitor and protect active positions
        self.monitor_active_positions(signals)

        # PHASE 2: Check macro regime & entry windows before evaluating new risk
        if not allow_longs:
            print(
                f"\n🚨 [MACRO REGIME HALT] Broad index ({config.BENCHMARK_INDEX}) is BEARISH. New long buying paused."
            )
            return

        if not ignore_hours:
            within_window, window_reason = self.is_within_entry_window()
            if not within_window:
                print(
                    f"\n⏰ [TIME WINDOW RESTRICTION] New entries paused: {window_reason}. Monitoring open positions only."
                )
                return

        available_slots = self.max_open_positions - len(self.active_positions)
        if available_slots <= 0:
            print(
                f"\n💼 [Portfolio Allocation] All {self.max_open_positions} position slots currently active. Monitoring open positions."
            )
            return

        if signals:
            self.execute_new_entries(signals, ignore_hours=ignore_hours)

    def emergency_kill_and_square_off(self, reason: str = "Telegram Remote Command"):
        """
        Emergency Kill-Switch & Immediate Square-Off:
        1. Exits all open active positions immediately at Market.
        2. Cancels all open exchange Stop-Loss orders.
        3. Locks RMS kill-switch (kill_switch_triggered = True).
        4. Sends immediate confirmation alert back to Telegram.
        """
        print(f"\n🚨 [EMERGENCY KILL-SWITCH] Triggered via {reason}!")
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

        closed_count = 0
        active_items = list(self.active_positions.items())
        for symbol, pos in active_items:
            qty = pos.get("quantity", 0)
            entry = pos.get("entry_price", 0.0)
            sl_order_id = pos.get("sl_order_id")

            if sl_order_id:
                self.order_manager.cancel_order(sl_order_id)

            exit_res = self.order_manager.place_order(
                symbol=symbol,
                transaction_type="SELL",
                quantity=qty,
                order_type="MARKET",
                price=entry,
                product="MIS",
            )

            if exit_res.get("status") == "success":
                closed_count += 1
                if symbol in self.active_positions:
                    del self.active_positions[symbol]
            elif exit_res.get("status") == "partial":
                part_qty = int(exit_res.get("quantity", 0))
                rem_qty = int(exit_res.get("remaining_quantity", qty - part_qty))
                pos["quantity"] = rem_qty
                print(
                    f"⚠️ [Emergency Kill Partial] {symbol}: Exited {part_qty}/{qty}. Retaining remaining {rem_qty} shares."
                )
            else:
                print(
                    f"❌ [Emergency Kill Failed] Could not exit {symbol}: {exit_res.get('reason')}. Retaining position in state."
                )

        self._save_active_positions()
        self.order_manager.risk_manager.kill_switch_triggered = True
        self.order_manager.risk_manager.kill_reason = f"Emergency Kill-Switch ({reason})"
        self.order_manager.risk_manager._save_daily_state()

        msg = (
            f"🚨 <b>[EMERGENCY KILL-SWITCH ACTIVATED]</b>\n\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n"
            f"• <b>Triggered By</b>: {reason}\n"
            f"• <b>Positions Squared Off</b>: <code>{closed_count}</code>\n"
            f"• <b>Status</b>: 🛑 Trading Halted. Kill-Switch Locked.\n"
            f"• <b>Pending Orders</b>: All Cancelled\n\n"
            f"<i>All positions have been exited. The agent is locked and will not place new orders today.</i>"
        )
        self.notifier.send_message(msg)

    def send_status_reply(self):
        """
        Replies to Telegram /status command with portfolio summary and agent state.
        """
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        deployed = sum(
            p.get("quantity", 0) * p.get("entry_price", 0.0) for p in self.active_positions.values()
        )
        pending_budget = max(0.0, self.daily_budget - deployed)
        is_killed = self.order_manager.risk_manager.kill_switch_triggered

        status_text = "🛑 HALTED (Kill-Switch Active)" if is_killed else "🟢 ACTIVE & MONITORING"
        slot_limit = self.daily_budget / self.max_open_positions
        lines = [
            "📊 <b>[TRADING AGENT STATUS]</b>\n",
            f"• <b>Time</b>: <code>{now_str}</code>",
            f"• <b>Agent State</b>: <code>{status_text}</code>",
            f"• <b>Trading Mode</b>: <code>{self.mode}</code>",
            f"• <b>Active Positions</b>: <code>{len(self.active_positions)} / {self.max_open_positions}</code>",
            f"• <b>Portfolio Margin Budget</b>: <code>₹{self.daily_budget:,.2f}</code>",
            f"• <b>Per-Slot Capital Cap</b>: <code>₹{slot_limit:,.2f}</code>",
            f"• <b>Deployed Capital</b>: <code>₹{deployed:,.2f}</code>",
            f"• <b>Pending Available Budget</b>: <code>₹{pending_budget:,.2f}</code>",
        ]
        if self.active_positions:
            pos_lines, total_pnl, total_cost, has_live_pnl = format_open_positions_with_pnl(
                self.active_positions,
                order_manager=self.order_manager,
                sl_keys=("stop_loss",),
            )
            if has_live_pnl and total_cost > 0:
                total_pct = (total_pnl / total_cost) * 100.0
                lines.append(
                    f"• <b>Open Unrealized P&amp;L</b>: <code>₹{total_pnl:+,.2f} ({total_pct:+.2f}%)</code>"
                )
            lines.append("\n<b>Open Positions:</b>")
            lines.extend(pos_lines)
        else:
            lines.append(
                "\n<i>No open positions. Monitoring watchlist for high-conviction setups.</i>"
            )

        lines.append("\n<i>Send /help for available commands.</i>")

        self.notifier.send_message("\n".join(lines))

    def _handle_telegram_command(self, cmd: str) -> bool:
        """
        Handles a single incoming Telegram command.
        Returns True if an emergency kill/square-off halted the current cycle, False otherwise.
        Replies with an error notice on unrecognized commands/messages.
        """
        if self.auth_controller.handle_telegram_command(cmd, self.notifier):
            return False

        if handle_help_command(cmd, self.notifier):
            return False

        if handle_log_command(cmd, self.notifier):
            return False

        parts = cmd.strip().split()
        if not parts:
            return False
        clean_cmd = parts[0].lower().split("@", 1)[0]

        if clean_cmd in (
            "/kill",
            "kill",
            "/squareoff",
            "squareoff",
            "/stop",
            "stop",
            "/halt",
            "halt",
        ):
            activate_trading_halt(self.mode, reason=f"Telegram command: {cmd}")
            log_event(f"HALT | reason=telegram_command:{cmd}", mode=self.mode)
            self.emergency_kill_and_square_off(reason=f"Telegram Command ('{cmd}')")
            self.notifier.send_message(
                "🔒 <b>[PERSISTENT HALT ACTIVE]</b>\n"
                "• Halt persists across restarts. Send <code>/resume</code> to resume trading.\n"
                "• <code>/portfolio</code>, <code>/log</code>, and <code>/status</code> remain active."
            )
            return True

        if clean_cmd in ("/resume", "resume", "/unhalt", "unhalt"):
            rm = self.order_manager.risk_manager
            if rm is not None and "daily" in str(getattr(rm, "kill_reason", "")).lower():
                self.notifier.send_message(
                    "⚠️ <b>[RESUME BLOCKED]</b>\n"
                    f"• Intraday RMS daily loss lock is active: <code>{rm.kill_reason}</code>"
                )
                return False
            clear_trading_halt(self.mode)
            if rm is not None:
                rm.kill_switch_triggered = False
                rm.kill_reason = ""
                rm._save_daily_state()
            log_event(f"RESUME | reason=telegram_command:{cmd}", mode=self.mode)
            self.notifier.send_message("▶️ <b>[TRADING RESUMED]</b>\n• Persistent halt cleared.")
            return False

        if clean_cmd in ("/portfolio", "portfolio"):
            send_live_portfolio_reply(
                self.order_manager.kite,
                self.auth_controller,
                self.notifier,
                mode=self.mode,
            )
            return False

        if clean_cmd in ("/status", "status"):
            self.send_status_reply()
            return False

        self.notifier.send_unrecognized_command_error(cmd)
        return False

    def run_cycle(self, ignore_hours: bool = False):
        """Runs a single decision cycle."""
        # 1. Check incoming Telegram commands & any pending OAuth redirect callback
        self.auth_controller.poll_callback(self.notifier)
        cmds = self.notifier.poll_commands()
        for cmd in cmds:
            if self._handle_telegram_command(cmd):
                return

        halted, halt_reason = is_trading_halted(self.mode)
        if halted and self.order_manager.risk_manager is not None:
            self.order_manager.risk_manager.kill_switch_triggered = True
            self.order_manager.risk_manager.kill_reason = halt_reason

        # If kill-switch is active, ensure all open positions are flattened first, then halt
        if self.order_manager.risk_manager.kill_switch_triggered:
            if self.active_positions:
                print(
                    f"[Agent] RMS Kill-Switch is ACTIVE with {len(self.active_positions)} open position(s). Squaring off all positions immediately..."
                )
                self.square_off_all_positions(
                    reason="Kill-Switch Active - Flattening Orphaned Positions"
                )
            print("[Agent] RMS Kill-Switch is ACTIVE. Trading halted for the day.")
            return

        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        print(f"\n[{now_str}] Agent Cycle Started (Mode: {self.mode})")

        # Check market hours unless overridden
        market_open, market_reason = self.is_market_open()
        if not ignore_hours and not market_open:
            print(f"[Clock] Indian Stock Market is currently CLOSED ({market_reason}).")
            print("        Operating Hours: Monday-Friday 9:15 AM to 3:30 PM IST.")
            return

        # Broker State Reconciliation every cycle (Broker is source of truth in LIVE mode)
        self.active_positions, closed_detected = self.order_manager.reconcile_with_broker(
            self.active_positions
        )
        self._save_active_positions()

        # Log and alert any positions closed on broker by exchange SL
        for c_pos in closed_detected:
            c_sym = str(c_pos.get("symbol") or "")
            if not c_sym:
                continue
            c_entry = float(c_pos.get("entry_price", 0.0))
            c_exit = float(c_pos.get("exit_price", c_entry))
            c_qty = int(c_pos.get("quantity", 0))
            gross_pnl = round((c_exit - c_entry) * c_qty, 2)
            ret_pct = round(((c_exit - c_entry) / c_entry) * 100, 2) if c_entry > 0 else 0.0
            charges_info = calculate_indian_market_charges(c_entry, c_exit, c_qty)
            total_charges = charges_info["total_charges"]
            net_pnl = round(gross_pnl - total_charges, 2)
            raw_planned_r = c_pos.get("planned_risk")
            planned_risk = (
                float(raw_planned_r)
                if raw_planned_r is not None
                else round(abs(c_entry - float(c_pos.get("stop_loss", c_entry))) * c_qty, 2)
            )
            r_multiple = round(net_pnl / planned_risk, 2) if planned_risk > 0 else 0.0

            t_record = {
                "symbol": c_sym,
                "entry_time": c_pos.get("entry_time", now_str),
                "exit_time": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                "quantity": c_qty,
                "entry_price": c_entry,
                "exit_price": c_exit,
                "gross_pnl": gross_pnl,
                "charges": total_charges,
                "charges_breakdown": charges_info,
                "pnl": net_pnl,
                "net_pnl": net_pnl,
                "planned_risk": planned_risk,
                "r_multiple": r_multiple,
                "conviction_score": c_pos.get("conviction_score", 0.0),
                "return_pct": ret_pct,
                "exit_reason": c_pos.get("exit_reason", "Closed by Broker / Exchange SL"),
                "mode": self.mode,
            }
            self._record_closed_trade(t_record)
            self.order_manager.risk_manager.record_trade_result(net_pnl)
            self.order_manager.set_cooldown(c_sym)
            self.notifier.alert_trade_closed(
                self.mode,
                c_sym,
                t_record["exit_reason"],
                gross_pnl,
                ret_pct,
                c_exit,
                net_pnl=net_pnl,
                charges=total_charges,
                remaining_budget=self.daily_budget,
            )

        # Blocker #1: Check intraday square-off time (3:15 PM IST cutoff)
        if not ignore_hours and self.should_square_off():
            print("[Clock] 3:15 PM reached. Squaring off all open intraday positions...")
            self.square_off_all_positions(reason="3:15 PM Intraday Cutoff")
            return

        # Blocker #4: Check persistent daily MTM loss before processing new cycles
        # Collect live quotes for MTM calculation so PAPER mode is not blind
        current_prices = {}
        from src.common.data_loader import SYMBOL_ALIASES

        active_syms = list(self.active_positions.keys())
        if active_syms:
            tsym_map = {sym: SYMBOL_ALIASES.get(sym, sym) for sym in active_syms}
            quotes = self.order_manager.get_quotes(list(tsym_map.values()))
            for sym, pos in self.active_positions.items():
                tsym = tsym_map.get(sym, sym)
                q = quotes.get(f"NSE:{tsym}") or quotes.get(tsym, {})
                lp = float(q.get("last_price", 0.0)) if q else 0.0
                if lp > 0.0:
                    current_prices[sym] = lp
                else:
                    fallback_sl = float(pos.get("stop_loss", 0.0))
                    print(
                        f"⚠️ [FAIL-CONSERVATIVE MTM] Live quote unavailable for active position {sym}. "
                        f"Falling back to worst-case stop-loss mark price: ₹{fallback_sl:,.2f} (NEVER entry price)."
                    )
                    current_prices[sym] = fallback_sl

        kite_client = self.order_manager.kite if self.mode == "LIVE" else None
        loss_ok, loss_msg = self.order_manager.risk_manager.check_daily_loss(
            active_positions=self.active_positions,
            current_prices=current_prices,
            kite_client=kite_client,
        )
        if not loss_ok:
            print(
                f"[Agent] RMS Daily Loss Limit Breached: {loss_msg}. Squaring off and halting trading..."
            )
            self.square_off_all_positions(reason="Daily Loss Limit Breached")
            return

        # 1. Dynamic Portfolio Margin Evaluation
        margin_status_desc = ""
        if self.use_live_portfolio_margin:
            live_budget, margin_status_desc = self.get_live_portfolio_margin()
            self.base_daily_budget = live_budget
        else:
            self.base_daily_budget = self.fallback_daily_budget
            margin_status_desc = f"Static Budget: ₹{self.base_daily_budget:,.2f}"

        # Macro Market Regime & Volatility Governor Check
        allow_longs = True
        if self.use_market_regime:
            regime_info = self.regime_detector.detect_regime(mode=self.mode)
            regime = regime_info.get("regime", "NEUTRAL")
            nifty_p = regime_info.get("price", 0.0)
            nifty_chg = regime_info.get("change_pct", 0.0)
            gap_pct = regime_info.get("gap_pct", 0.0)
            allow_longs = regime_info.get("allow_longs", False)
            reason = regime_info.get("reason", "")
            chg_sign = "+" if nifty_chg >= 0 else ""
            gap_note = f" | Gap: {gap_pct:+.2f}%" if gap_pct != 0.0 else ""

            # Event / Volatility Sizing Governor (RBI, Budget, Monthly Expiry)
            ev_mult = regime_info.get("event_multiplier", 1.0)
            if ev_mult < 1.0:
                self.base_daily_budget = round(self.base_daily_budget * ev_mult, 2)
                margin_status_desc += f" [Event Sizing: {int(ev_mult * 100)}%]"

            # India VIX Volatility Governor (Fail-closed on unknown VIX in LIVE mode)
            vix_val = regime_info.get("vix", 0.0)
            vix_high = regime_info.get("vix_high", False)
            vix_unknown = regime_info.get("vix_unknown", False)
            if self.use_vix_governor and vix_unknown:
                if self.mode == "LIVE":
                    allow_longs = False
                    vix_note = (
                        "🛑 UNKNOWN (VIX = 0 / Feed Error) ➔ FAIL-CLOSED: New BUY entries BLOCKED"
                    )
                else:
                    self.daily_budget = self.base_daily_budget * (
                        1.0 - self.vix_budget_reduction_pct
                    )
                    self.order_manager.risk_manager.daily_budget = self.daily_budget
                    vix_note = f"⚡ UNKNOWN (VIX = 0 / Simulation) ➔ Defensive Mode: Daily Budget Cut by {int(self.vix_budget_reduction_pct * 100)}%"
            elif self.use_vix_governor and vix_high:
                self.daily_budget = self.base_daily_budget * (1.0 - self.vix_budget_reduction_pct)
                self.order_manager.risk_manager.daily_budget = self.daily_budget
                vix_note = f"⚡ HIGH ({vix_val:.2f} > {self.vix_threshold:.1f}) ➔ Defensive Mode: Daily Budget Cut by {int(self.vix_budget_reduction_pct * 100)}% (₹{self.base_daily_budget:,.2f} ➔ ₹{self.daily_budget:,.2f})"
            else:
                self.daily_budget = self.base_daily_budget
                self.order_manager.risk_manager.daily_budget = self.daily_budget
                vix_str = f"{vix_val:.2f}" if vix_val > 0 else "N/A"
                vix_note = f"Normal ({vix_str} <= {self.vix_threshold:.1f}) ➔ Full Budget (₹{self.daily_budget:,.2f})"

            print("\n" + "-" * 80)
            print(
                f"🌐 MACRO MARKET REGIME: NIFTY 50 is {regime} (₹{nifty_p:,.2f} | {chg_sign}{nifty_chg:.2f}%{gap_note})"
            )
            print(f"   Trend Context     : {reason}")
            print(f"   Portfolio Margin  : {margin_status_desc}")
            print(f"   India VIX Governor: {vix_note}")
            print("-" * 80)

        # -------------------------------------------------------------------------
        # Watchlist Scanner & Single Pipeline Execution
        # -------------------------------------------------------------------------
        # Scans watchlist; evaluate_and_trade will monitor active positions with fresh signals first,
        # then evaluate new candidate setups
        signals = self.scan_watchlist(with_news=self.use_news_filter)
        self.evaluate_and_trade(signals, allow_longs=allow_longs, ignore_hours=ignore_hours)

    def run_continuous_loop(
        self,
        poll_interval_seconds: int = 60,
        ignore_hours: bool = False,
        max_cycles: int | None = None,
    ):
        """Runs the agent in a continuous automated loop with real-time Telegram command listener and loop supervision."""
        print("\n🚀 STARTING TRADING AGENT IN CONTINUOUS MODE")
        print(
            f"Mode: {self.mode} | Poll Interval: {poll_interval_seconds}s | Strategy: {self.strategy.name}"
        )
        print(
            "Telegram Remote Controls Active: Send /status, /portfolio, /log, /login, /kill, /resume, or /help."
        )
        print("Press Ctrl+C to stop.\n")

        consecutive_errors = 0
        cycles_run = 0
        halted_notice_printed = False
        try:
            while True:
                cycle_start = datetime.now(IST)
                self.auth_controller.check_premarket_reminder(self.notifier)
                self.auth_controller.poll_callback(self.notifier)

                halted, halt_reason = is_trading_halted(self.mode)
                if halted or (
                    self.order_manager.risk_manager is not None
                    and self.order_manager.risk_manager.kill_switch_triggered
                ):
                    if self.active_positions:
                        self.square_off_all_positions(
                            reason=halt_reason or "Persistent Kill-Switch Active"
                        )
                    if not halted_notice_printed:
                        print(
                            f"🛑 [Agent] Trading HALTED ({halt_reason or 'Kill-Switch'}). "
                            "Waiting for Telegram /resume..."
                        )
                        halted_notice_printed = True
                elif self.auth_controller.awaiting_auth:
                    print("[Auth] Waiting for Telegram /login <url_or_token> to resume cycles...")
                else:
                    halted_notice_printed = False
                    try:
                        self.run_cycle(ignore_hours=ignore_hours)
                        consecutive_errors = 0
                    except Exception as e:
                        if is_token_exception(e):
                            print(f"\n🔐 [AUTH] Zerodha token expired/rejected: {e}")
                            self.auth_controller.handle_token_exception(
                                self.notifier, detail=str(e)
                            )
                        else:
                            consecutive_errors += 1
                            err_msg = (
                                f"⚠️ [Supervisor Alert] Exception in agent cycle ({consecutive_errors}/3):\n"
                                f"{e}"
                            )
                            print(
                                f"\n🚨 [LOOP SUPERVISOR] Cycle exception ({consecutive_errors}/3): {e}"
                            )
                            send_telegram_alert(err_msg)
                            if consecutive_errors >= 3:
                                print(
                                    "🔥 [LOOP SUPERVISOR FATAL] 3 consecutive cycle exceptions encountered! Initiating emergency kill-switch..."
                                )
                                self.emergency_kill_and_square_off(
                                    reason="Supervisor: 3 consecutive loop exceptions"
                                )
                                return

                cycles_run += 1
                if max_cycles is not None and cycles_run >= max_cycles:
                    break

                # Fixed-rate cadence anchored to cycle start (no drift), with an extra wake-up
                # shortly after each bar close so a fresh candle is acted on promptly.
                wait_sec = seconds_until_next_cycle(
                    cycle_start,
                    datetime.now(IST),
                    poll_interval_seconds,
                    bar_minutes_from_interval(self.interval),
                    align_to_bar_close=config.ALIGN_TO_BAR_CLOSE,
                )
                # Check for Telegram remote commands every 2 seconds during the interval
                for _ in wait_slices(max(wait_sec, 1.0)):
                    self.auth_controller.check_premarket_reminder(self.notifier)
                    self.auth_controller.poll_callback(self.notifier)
                    cmds = self.notifier.poll_commands()
                    for cmd in cmds:
                        self._handle_telegram_command(cmd)
        except KeyboardInterrupt:
            print("\n[Agent] Stopped by user.")
        finally:
            self.auth_controller.stop_callback_listener()


# Alias for explicit domain naming
IntradayTradingAgent = TradingAgent
