"""
Zerodha Trading Agent — Long-Term / Swing Momentum Trend-Following Engine.

Executes a Stan Weinstein / Mark Minervini inspired Stage 2 Momentum Trend-Following
system on daily candles ('1d') using delivery equity (CNC) orders and a strictly
segregated capital budget.
"""

import logging
import sys
import time
from datetime import datetime, timedelta
from typing import Any

import pandas as pd
import pytz

from src.common import config
from src.common.agent_logger import (
    get_git_commit,
    install_crash_and_signal_handlers,
    log_event,
)
from src.common.alerts.remote_commands import (
    activate_trading_halt,
    clear_trading_halt,
    format_open_positions_with_pnl,
    handle_help_command,
    handle_log_command,
    is_trading_halted,
    send_live_portfolio_reply,
)
from src.common.alerts.telegram_notifier import get_telegram_notifier, send_telegram_alert
from src.common.auth import TelegramAuthController, is_token_exception
from src.common.data_loader import get_historical_candles
from src.common.events import is_exchange_holiday, is_market_open
from src.common.indicators import (
    calculate_adx,
    calculate_clenow_momentum,
    calculate_relative_strength,
    calculate_rsi,
)
from src.common.market_regime import MarketRegimeDetector
from src.common.news.nse_disclosures import check_symbol_regulatory_flags
from src.common.order_manager import OrderManager, snap_to_tick
from src.common.pre_trade import OrderIntent
from src.common.scheduling import seconds_until_next_cycle, wait_slices
from src.swing.portfolio_manager import SwingPortfolioManager
from src.swing.position_review import evaluate_daily_position_health

IST = pytz.timezone("Asia/Kolkata")


class SwingTradingEngine:
    """
    Long-Term / Swing Momentum Trend-Following Strategy Engine.

    Key Strategy Pillars:
      1. Stage 2 Filter: Daily Close > 50 EMA > 200 SMA
      2. 20-Day Momentum Breakout: Price breaking out to fresh 20-day high
      3. Institutional Volume Confirmation: RVol >= 1.3x 50-day Volume SMA
      4. Trend Strength Gate: Daily ADX(14) >= 20.0
      5. Relative Strength: Positive Alpha vs NIFTY 50 over 3 months
      6. Clean Governance: Zero Critical Red Flags in direct NSE regulatory filings
      7. Dynamic Exits: Initial 8% SL, 50 EMA dynamic trailing stop, +15% / +25% profit targets
    """

    def __init__(
        self,
        mode: str = config.SWING_MODE,
        watchlist: list[str] | None = None,
        capital_budget: float | None = None,
        kite_client: Any = None,
        order_manager: OrderManager | None = None,
    ):
        self.mode = mode.upper()
        self.compound_sizing = bool(getattr(config, "SWING_COMPOUND_SIZING", False))
        self.portfolio_mgr = SwingPortfolioManager(
            mode=self.mode, compound_sizing=self.compound_sizing
        )
        if capital_budget is not None:
            self.portfolio_mgr.capital_budget = float(capital_budget)
        self.max_allocation_per_stock = float(
            getattr(config, "SWING_MAX_ALLOCATION_PER_STOCK", 0.50)
        )

        self.watchlist = watchlist or config.load_watchlist_from_file()
        self.order_mgr = order_manager or OrderManager(mode=self.mode, kite_client=kite_client)
        self.auth_controller = TelegramAuthController(
            mode=self.mode,
            on_authenticated=lambda new_kite: setattr(self.order_mgr, "kite", new_kite),
        )

        self.trail_ema_period = int(config.SWING_TRAIL_EMA_PERIOD)
        self.trail_requires_profit_pct = float(
            getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.05)
        )
        self.stop_loss_pct = float(config.SWING_STOP_LOSS_PCT)
        self.target_1_pct = float(config.SWING_TAKE_PROFIT_TARGET_1)
        self.target_2_pct = float(config.SWING_TAKE_PROFIT_TARGET_2)
        self.min_adx = float(config.SWING_MIN_ADX)
        self.min_rvol = float(config.SWING_MIN_RVOL)
        self.lookback_period = str(config.SWING_LOOKBACK_PERIOD)
        self.candle_interval = str(config.SWING_CANDLE_INTERVAL)
        self.max_portfolio_risk_pct = float(getattr(config, "SWING_MAX_PORTFOLIO_RISK_PCT", 0.03))
        self.max_daily_loss = float(getattr(config, "SWING_MAX_DAILY_LOSS", 3000.0))
        self.min_dist_to_52w_high_pct = float(
            getattr(config, "SWING_MIN_DIST_TO_52W_HIGH_PCT", 0.80)
        )
        self.min_dist_from_52w_low_pct = float(
            getattr(config, "SWING_MIN_DIST_FROM_52W_LOW_PCT", 0.15)
        )
        self.sma_200_slope_positive = bool(getattr(config, "SWING_SMA_200_SLOPE_POSITIVE", True))
        self.min_daily_turnover_cr = float(getattr(config, "SWING_MIN_DAILY_TURNOVER_CR", 1.0))
        self.max_holding_days = int(getattr(config, "SWING_MAX_HOLDING_DAYS", 30))
        self.time_stop_mode = str(getattr(config, "SWING_TIME_STOP_MODE", "fixed")).lower()
        self.review_grace_bars = int(getattr(config, "SWING_REVIEW_GRACE_BARS", 3))
        self.review_structure_ema = int(getattr(config, "SWING_REVIEW_STRUCTURE_EMA", 20))
        self.review_atr_pace_mult = float(getattr(config, "SWING_REVIEW_ATR_PACE_MULT", 0.5))
        self.review_exit_score_threshold = float(
            getattr(config, "SWING_REVIEW_EXIT_SCORE_THRESHOLD", 60.0)
        )
        self.review_exit_confirm_days = int(getattr(config, "SWING_REVIEW_EXIT_CONFIRM_DAYS", 2))
        self.max_extension_pct = float(getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10))
        self.strategy_type = str(getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT")).upper()
        self.rsi2_entry_threshold = float(getattr(config, "SWING_RSI2_ENTRY_THRESHOLD", 10.0))
        self.rsi2_exit_threshold = float(getattr(config, "SWING_RSI2_EXIT_THRESHOLD", 70.0))
        self.rsi2_sma_exit_period = int(getattr(config, "SWING_RSI2_SMA_EXIT_PERIOD", 5))
        self.rsi2_max_holding_days = int(getattr(config, "SWING_RSI2_MAX_HOLDING_DAYS", 7))
        self.sector_rotation_top_n = int(getattr(config, "SWING_SECTOR_ROTATION_TOP_N", 2))
        self.sector_rotation_min_rs = float(getattr(config, "SWING_SECTOR_ROTATION_MIN_RS", 0.0))
        self.sector_map = config.load_watchlist_sectors()
        self.kill_switch_triggered = False
        self.kill_reason = ""
        halted, halt_reason = is_trading_halted(self.mode)
        if halted:
            self.kill_switch_triggered = True
            self.kill_reason = halt_reason
        self._reg_feed_alert_timestamps: dict[str, float] = {}
        self._foreign_gtt_alert_dates: dict[str, str] = {}

        self._benchmark_df: pd.DataFrame | None = None

        from src.swing.liquid_cash import LiquidCashSweepManager

        self.liquid_cash = LiquidCashSweepManager(
            mode=self.mode,
            enabled=bool(getattr(config, "SWING_ENABLE_LIQUID_CASH_SWEEP", True)),
            symbol=str(getattr(config, "SWING_LIQUID_CASH_SYMBOL", "LIQUIDCASE")),
            min_park_amount=float(getattr(config, "SWING_LIQUID_CASH_MIN_PARK", 15000.0)),
            cash_buffer=float(getattr(config, "SWING_LIQUID_CASH_BUFFER", 2000.0)),
            order_manager=self.order_mgr,
            price_fetcher=self._fetch_liquid_cash_price,
        )

    def _fetch_liquid_cash_price(self, symbol: str) -> float | None:
        """Fetches live LTP for the idle-cash ETF via OrderManager (fails closed)."""
        try:
            quotes = self.order_mgr.fetch_live_quotes([symbol])
            val = quotes.get(symbol) or quotes.get(f"NSE:{symbol}")
            if val is not None and float(val) > 0:
                return float(val)
        except Exception:
            pass
        return None

    def get_symbol_sector(self, symbol: str) -> str:
        """Returns verified industry sector from watchlist sector map or KNOWN_SECTOR_MAP."""
        clean = symbol.upper().strip()
        return self.sector_map.get(clean) or config.KNOWN_SECTOR_MAP.get(clean) or ""

    def check_swing_daily_loss(
        self, current_prices: dict[str, float] | None = None
    ) -> tuple[bool, str]:
        """
        Calculates cumulative daily loss for swing trades (realized today + unrealized MTM).
        Triggers swing kill-switch if threshold breached.
        """
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        history = self.portfolio_mgr.load_trade_history()
        realized_today = sum(
            float(t.get("net_pnl", 0.0)) for t in history if t.get("exit_date") == today_str
        )
        portfolio = self.portfolio_mgr.load_portfolio()
        unrealized = 0.0
        prices = current_prices or {}
        for sym, pos in portfolio.items():
            qty = int(pos.get("quantity", 0))
            entry = float(pos.get("entry_price", 0.0))
            cmp_p = prices.get(sym, entry)
            unrealized += (cmp_p - entry) * qty

        total_day_pnl = round(realized_today + unrealized, 2)
        if total_day_pnl <= -self.max_daily_loss:
            self.kill_switch_triggered = True
            self.kill_reason = f"Swing daily loss limit breached ({total_day_pnl:+,.2f} <= -{self.max_daily_loss:,.2f})"
            print(f"\n🚨 [SWING KILL-SWITCH ACTIVATED] {self.kill_reason}!")
            return False, self.kill_reason
        return True, f"Swing daily PnL OK ({total_day_pnl:+,.2f})"

    def _get_benchmark_candles(self) -> pd.DataFrame | None:
        """Fetches daily candles for NIFTY 50 benchmark."""
        if self._benchmark_df is not None and not self._benchmark_df.empty:
            return self._benchmark_df

        try:
            bench_df = get_historical_candles(
                symbol="NIFTY 50", period=self.lookback_period, interval=self.candle_interval
            )
            if not bench_df.empty:
                self._benchmark_df = bench_df
                return self._benchmark_df
        except Exception as e:
            print(f"[Warning] Could not fetch NIFTY 50 daily candles for swing RS: {e}")
        return None

    def fetch_daily_candles(self, symbol: str) -> pd.DataFrame | None:
        """
        Fetches daily candles for a stock.
        Drops forming bar during active market hours to prevent repainting.
        Applies unexplained corporate action gap detection (splits/bonuses).
        """
        from datetime import time as dtime

        from src.common.data_loader import check_unexplained_corporate_action_gap

        try:
            df = get_historical_candles(
                symbol=symbol, period=self.lookback_period, interval=self.candle_interval
            )
            if df is None or len(df) < 30:
                return None

            now = datetime.now(IST)
            last_bar = pd.Timestamp(df.index[-1]).date()
            if last_bar == now.date() and now.time() < dtime(15, 35):
                df = df.iloc[:-1].copy()

            if len(df) < 30:
                return None

            gap, msg = check_unexplained_corporate_action_gap(df, max_gap_pct=0.15)
            if gap:
                print(f"[Swing] {symbol} skipped: {msg} (possible split/bonus)")
                return None

            return df
        except Exception as e:
            print(f"[Warning] Daily data unavailable for {symbol}: {e}")
        return None

    def compute_swing_metrics(
        self, df: pd.DataFrame, benchmark_df: pd.DataFrame | None = None
    ) -> dict[str, Any] | None:
        """
        Computes Stage 2 technical metrics, momentum breakout status, ADX, RVol,
        and Relative Strength on daily candles.
        """
        if df is None or len(df) < 30:
            return None

        close = df["Close"]
        high = df["High"]
        volume = df["Volume"]

        curr_close = float(close.iloc[-1])
        curr_volume = float(volume.iloc[-1])

        # 1. Moving Averages
        ema_50_series = close.ewm(span=self.trail_ema_period, adjust=False).mean()
        curr_ema_50 = float(ema_50_series.iloc[-1])

        # 200 SMA: strict 200-day rolling mean without silent truncation to shorter windows
        if len(df) < 200:
            return None
        sma_200 = float(close.rolling(200).mean().iloc[-1])

        # 2. 20-Day High (Breakout Level)
        lookback_bars = min(20, len(df) - 1)
        high_20d = float(high.iloc[-lookback_bars - 1 : -1].max())

        # 3. 50-Day Volume SMA & RVol
        vol_lookback = min(50, len(df) - 1)
        vol_sma_50 = float(volume.iloc[-vol_lookback - 1 : -1].mean())
        rvol = round(curr_volume / vol_sma_50, 2) if vol_sma_50 > 0 else 1.0

        # 4. Wilder's ADX(14)
        adx_series = calculate_adx(df, period=14)
        curr_adx = float(adx_series.iloc[-1]) if not adx_series.empty else 0.0

        # 5. Relative Strength vs Benchmark (60-day window)
        rs_alpha = 0.0
        if benchmark_df is not None and not benchmark_df.empty:
            rs_alpha = calculate_relative_strength(
                stock_df=df, benchmark_df=benchmark_df, window=min(60, len(df) - 2)
            )
            rs_pass = rs_alpha > 0.0
        else:
            rs_pass = True

        # Condition evaluations
        is_stage_2 = (curr_close > curr_ema_50) and (curr_ema_50 >= sma_200 * 0.98)
        is_breakout = curr_close >= (high_20d * 0.99)
        adx_pass = curr_adx >= self.min_adx
        rvol_pass = rvol >= self.min_rvol

        # 6. Minervini Stage 2 Template: 52-Week High & Low Proximity
        high_52w = float(high.max())
        low_52w = float(df["Low"].min())
        dist_to_52w_high = curr_close / high_52w if high_52w > 0 else 0.0
        dist_from_52w_low = (curr_close - low_52w) / low_52w if low_52w > 0 else 0.0
        within_52w_high = dist_to_52w_high >= self.min_dist_to_52w_high_pct
        above_52w_low = dist_from_52w_low >= self.min_dist_from_52w_low_pct

        # 7. 200-Day SMA Slope (Flat or rising over last 20 sessions)
        sma_200_series = close.rolling(200).mean()
        if self.sma_200_slope_positive and len(sma_200_series.dropna()) >= 20:
            sma_200_20d = float(sma_200_series.dropna().iloc[-20])
            sma_200_slope_pass = sma_200 >= sma_200_20d * 0.995
        else:
            sma_200_slope_pass = True

        # 8. Delivery Liquidity / Turnover Floor (20-day average daily turnover in INR)
        turnover_20d = (
            float((close * volume).iloc[-20:].mean())
            if len(df) >= 20
            else float(curr_close * curr_volume)
        )
        turnover_floor = self.min_daily_turnover_cr * 10_000_000.0
        turnover_pass = turnover_20d >= turnover_floor

        # 9. Strategy 2: Larry Connors 2-Period RSI Mean-Reversion Indicators
        rsi2_series = calculate_rsi(df, period=2)
        curr_rsi2 = float(rsi2_series.iloc[-1]) if not rsi2_series.empty else 50.0
        sma_5_series = close.rolling(self.rsi2_sma_exit_period).mean()
        curr_sma_5 = (
            float(sma_5_series.iloc[-1]) if len(df) >= self.rsi2_sma_exit_period else curr_close
        )
        is_rsi2_setup = (
            (curr_close > sma_200)
            and (curr_close < curr_sma_5)
            and (curr_rsi2 <= self.rsi2_entry_threshold)
            and turnover_pass
        )

        # 10. Overextension / Chase Filter (Close <= EMA_50 * (1 + max_extension_pct))
        extension_pass = curr_close <= (curr_ema_50 * (1.0 + self.max_extension_pct))

        # 11. Stage-2 Pullback / VCP Setup (tight consolidation touching rising 20-EMA)
        ema_20_series = close.ewm(span=20, adjust=False).mean()
        curr_ema_20 = float(ema_20_series.iloc[-1])
        ema_20_5d_ago = float(ema_20_series.iloc[-6]) if len(ema_20_series) >= 6 else curr_ema_20
        ema_20_rising = curr_ema_20 >= ema_20_5d_ago * 0.998
        ema_20_dist_pct = ((curr_close / curr_ema_20) - 1.0) if curr_ema_20 > 0 else 1.0
        pullback_to_ema20_pass = -0.015 <= ema_20_dist_pct <= 0.03
        ranges = (df["High"] - df["Low"]).replace(0.0, float("nan"))
        curr_range = float(ranges.iloc[-1]) if pd.notna(ranges.iloc[-1]) else 0.0
        avg_range_10d = float(ranges.iloc[-11:-1].mean()) if len(ranges) >= 11 else curr_range
        is_vcp_tight = avg_range_10d > 0 and curr_range <= avg_range_10d * 0.90
        prev_close_val = float(close.iloc[-2]) if len(close) >= 2 else curr_close
        is_pullback_vcp_setup = (
            is_stage_2
            and sma_200_slope_pass
            and turnover_pass
            and rs_pass
            and adx_pass
            and ema_20_rising
            and pullback_to_ema20_pass
            and is_vcp_tight
            and (curr_close > prev_close_val)
        )

        # Composite Conviction Scoring (0 to 100)
        score = 0.0
        if is_stage_2:
            score += 30.0
        if is_breakout:
            score += 20.0
        score += min(15.0, (curr_adx / 25.0) * 15.0) if adx_pass else 5.0
        score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
        score += min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
        if within_52w_high and above_52w_low:
            score += 5.0
        if sma_200_slope_pass:
            score += 5.0

        # 12. Andreas Clenow 90-day Exponential Regression Slope * R^2
        clenow_window = int(getattr(config, "SWING_CLENOW_WINDOW", 90))
        clenow_max_52w_dist = float(getattr(config, "SWING_CLENOW_MAX_52W_DIST_PCT", 0.10))
        clenow_series = calculate_clenow_momentum(close, window=clenow_window)
        raw_clenow = clenow_series.iloc[-1] if not clenow_series.empty else float("nan")
        curr_clenow = float(raw_clenow) if pd.notna(raw_clenow) else 0.0
        clenow_near_52w = (
            (high_52w > 0 and curr_close >= high_52w * (1.0 - clenow_max_52w_dist))
            if clenow_max_52w_dist > 0.0
            else True
        )
        is_clenow_setup = (
            curr_close > curr_ema_50
            and curr_close > sma_200
            and turnover_pass
            and clenow_near_52w
            and curr_clenow > 0.0
        )

        return {
            "current_price": round(curr_close, 2),
            "ema_20": round(curr_ema_20, 2),
            "ema_50": round(curr_ema_50, 2),
            "sma_200": round(sma_200, 2),
            "sma_5": round(curr_sma_5, 2),
            "high_20d": round(high_20d, 2),
            "high_52w": round(high_52w, 2),
            "low_52w": round(low_52w, 2),
            "dist_to_52w_high": round(dist_to_52w_high, 2),
            "dist_from_52w_low": round(dist_from_52w_low, 2),
            "turnover_20d_cr": round(turnover_20d / 10_000_000.0, 2),
            "rvol": rvol,
            "adx": round(curr_adx, 1),
            "rsi2": round(curr_rsi2, 1),
            "rs_alpha": round(rs_alpha, 2),
            "clenow_score": round(curr_clenow, 2),
            "is_clenow_setup": is_clenow_setup,
            "is_stage_2": is_stage_2,
            "is_breakout": is_breakout,
            "is_pullback_vcp_setup": is_pullback_vcp_setup,
            "is_vcp_tight": is_vcp_tight,
            "pullback_to_ema20_pass": pullback_to_ema20_pass,
            "is_rsi2_setup": is_rsi2_setup,
            "adx_pass": adx_pass,
            "rvol_pass": rvol_pass,
            "rs_pass": rs_pass,
            "within_52w_high": within_52w_high,
            "above_52w_low": above_52w_low,
            "sma_200_slope_pass": sma_200_slope_pass,
            "turnover_pass": turnover_pass,
            "extension_pass": extension_pass,
            "conviction_score": round(min(100.0, score), 1),
            "qualifies": (
                is_stage_2
                and is_breakout
                and adx_pass
                and rvol_pass
                and rs_pass
                and within_52w_high
                and above_52w_low
                and sma_200_slope_pass
                and turnover_pass
                and extension_pass
            ),
        }

    def scan_watchlist(self) -> list[dict[str, Any]]:
        """
        Scans all stocks in stocks.md for swing trade setups:
          - STAGE2_BREAKOUT: Stage 2 Momentum Breakouts
          - RSI2_MEAN_REVERSION: Larry Connors RSI(2) oversold bounce in 200-SMA bull trend
          - SECTOR_ROTATION: Top leading sector momentum rotation setups
          - MULTI_STRATEGY: Evaluates both breakout/rotation and RSI(2) mean-reversion setups
        Filters out any stocks with active critical regulatory red flags.
        Returns ranked list of candidate setups.
        """
        print(f"\n{'=' * 75}")
        print(f"📈 [SWING SCAN] Screening Watchlist (Strategy: {self.strategy_type})")
        print(
            f"   Timeframe: {self.candle_interval} | Min ADX: {self.min_adx} | Min RVol: {self.min_rvol}x | Mode: {self.mode}"
        )
        print(f"{'=' * 75}")
        log_event(
            f"SCAN_START | strategy={self.strategy_type} watchlist={len(self.watchlist)} interval={self.candle_interval}",
            mode=self.mode,
        )

        bench_df = self._get_benchmark_candles()

        # 1-call batch quote pre-fetch via kite-cli (~115 ms for all 99 symbols)
        # Reused later during entry vetting for 5-level depth/spread & circuit checks.
        batch_quotes: dict[str, dict[str, Any]] = {}
        if str(getattr(config, "DATA_SOURCE", "zerodha")).lower() == "kite_cli":
            try:
                from src.common.kite_cli_client import fetch_quotes as _kite_cli_fetch_quotes

                batch_quotes = _kite_cli_fetch_quotes(self.watchlist)
                if batch_quotes:
                    print(
                        f"⚡ [KITE CLI] Pre-fetched live quotes for {len(self.watchlist)} symbols in 1 batch call."
                    )
            except Exception as q_err:
                print(f"[Scan Warning] kite-cli batch quote pre-screen skipped: {q_err}")
        self._last_batch_quotes: dict[str, dict[str, Any]] = batch_quotes

        # Fetch daily candles once per symbol and reuse across sector RS & signal scoring
        daily_cache: dict[str, pd.DataFrame | None] = {}

        def _get_cached_daily(sym: str) -> pd.DataFrame | None:
            if sym not in daily_cache:
                daily_cache[sym] = self.fetch_daily_candles(sym)
            return daily_cache[sym]

        # Compute Sector Relative Strength Rankings for Sector Rotation & Leading Sector Gate
        leading_sectors: set[str] = set()
        sector_rs_rankings: dict[str, float] = {}
        sector_scores: dict[str, list[float]] = {}
        for symbol in self.watchlist:
            clean_sym = symbol.upper().strip()
            sec = self.get_symbol_sector(clean_sym)
            if sec:
                df_sec = _get_cached_daily(clean_sym)
                if df_sec is not None and not df_sec.empty and bench_df is not None:
                    rs = calculate_relative_strength(
                        stock_df=df_sec,
                        benchmark_df=bench_df,
                        window=min(60, len(df_sec) - 2),
                    )
                    sector_scores.setdefault(sec, []).append(rs)
        for sec, scores in sector_scores.items():
            if scores:
                sector_rs_rankings[sec] = round(sum(scores) / len(scores), 2)
        sorted_sectors = sorted(sector_rs_rankings.items(), key=lambda x: x[1], reverse=True)
        leading_sectors = {
            sec
            for sec, avg_rs in sorted_sectors[: self.sector_rotation_top_n]
            if avg_rs >= self.sector_rotation_min_rs
        }
        if leading_sectors:
            print(
                f"🏆 [SECTOR ROTATION] Leading Outperforming Sectors: {', '.join(leading_sectors)}"
            )

        candidates = []
        data_ok_count = 0
        reg_ok_count = 0
        sector_ok_count = 0

        for symbol in self.watchlist:
            clean_sym = symbol.upper().strip()
            df = _get_cached_daily(clean_sym)
            if df is None:
                log_event(
                    f"REJECTION | symbol={clean_sym} reason=missing_or_stale_data", mode=self.mode
                )
                continue

            metrics = self.compute_swing_metrics(df, benchmark_df=bench_df)
            if not metrics:
                log_event(
                    f"REJECTION | symbol={clean_sym} reason=insufficient_history_for_metrics",
                    mode=self.mode,
                )
                continue
            data_ok_count += 1

            # Governance & Regulatory Red Flag Check (Fail-closed)
            reg_risk = check_symbol_regulatory_flags(clean_sym)
            if reg_risk.get("status") == "FAILED" or reg_risk.get("has_critical_issue"):
                print(
                    f"🚫 [SWING VETO] {clean_sym} skipped: Regulatory Check Veto ({reg_risk.get('reason')})"
                )
                log_event(
                    f"REJECTION | symbol={clean_sym} reason=regulatory_veto:{reg_risk.get('reason')}",
                    mode=self.mode,
                )
                continue
            reg_ok_count += 1

            metrics["symbol"] = clean_sym
            metrics["regulatory_risk"] = reg_risk.get("risk_level", "SAFE")

            stock_sector = self.get_symbol_sector(clean_sym)
            if config.SECTOR_BLACKLIST and stock_sector in config.SECTOR_BLACKLIST:
                log_event(
                    f"REJECTION | symbol={clean_sym} reason=sector_blacklist:{stock_sector}",
                    mode=self.mode,
                )
                continue

            sec_rs = sector_rs_rankings.get(stock_sector, 0.0)
            sector_rs_pass = (sec_rs >= self.sector_rotation_min_rs) if sector_rs_rankings else True
            if sector_rs_pass:
                sector_ok_count += 1

            is_qualified = False
            strat_label = "STAGE2_BREAKOUT"

            if self.strategy_type == "STAGE2_BREAKOUT":
                is_qualified = bool(metrics["qualifies"]) and sector_rs_pass
                strat_label = "STAGE2_BREAKOUT"
            elif self.strategy_type == "STAGE2_PULLBACK_VCP":
                is_qualified = bool(metrics.get("is_pullback_vcp_setup")) and sector_rs_pass
                strat_label = "STAGE2_PULLBACK_VCP"
                if is_qualified:
                    metrics["conviction_score"] = round(
                        min(100.0, metrics["conviction_score"] + 15.0), 1
                    )
            elif self.strategy_type == "CLENOW_MOMENTUM":
                is_qualified = bool(metrics.get("is_clenow_setup"))
                strat_label = "CLENOW_MOMENTUM"
                if is_qualified:
                    metrics["conviction_score"] = round(
                        min(100.0, max(50.0, float(metrics.get("clenow_score", 0.0)))), 1
                    )
            elif self.strategy_type == "RSI2_MEAN_REVERSION":
                is_qualified = bool(metrics["is_rsi2_setup"])
                strat_label = "RSI2_MEAN_REVERSION"
                if is_qualified:
                    # Score RSI(2) mean reversion: lower RSI2 and higher distance above 200 SMA -> higher conviction
                    sma_dist = (
                        (metrics["current_price"] - metrics["sma_200"]) / metrics["sma_200"]
                    ) * 50.0
                    rsi_bonus = max(0.0, (10.0 - metrics["rsi2"])) * 3.0
                    metrics["conviction_score"] = round(
                        min(100.0, 50.0 + rsi_bonus + min(20.0, sma_dist)), 1
                    )
            elif self.strategy_type == "SECTOR_ROTATION":
                is_in_leading = not leading_sectors or stock_sector in leading_sectors
                is_qualified = bool(metrics["qualifies"]) and is_in_leading
                strat_label = "SECTOR_ROTATION"
                if is_qualified:
                    metrics["conviction_score"] = min(100.0, metrics["conviction_score"] + 10.0)
            elif self.strategy_type == "MULTI_STRATEGY":
                if metrics["is_rsi2_setup"]:
                    is_qualified = True
                    strat_label = "RSI2_MEAN_REVERSION"
                    sma_dist = (
                        (metrics["current_price"] - metrics["sma_200"]) / metrics["sma_200"]
                    ) * 50.0
                    rsi_bonus = max(0.0, (10.0 - metrics["rsi2"])) * 3.0
                    metrics["conviction_score"] = round(
                        min(100.0, 50.0 + rsi_bonus + min(20.0, sma_dist)), 1
                    )
                elif metrics["qualifies"]:
                    is_qualified = True
                    if stock_sector in leading_sectors:
                        strat_label = "SECTOR_ROTATION"
                        metrics["conviction_score"] = min(100.0, metrics["conviction_score"] + 10.0)
                    else:
                        strat_label = "STAGE2_BREAKOUT"

            metrics["strategy"] = strat_label
            metrics["sector"] = stock_sector

            if is_qualified:
                candidates.append(metrics)
                if strat_label == "RSI2_MEAN_REVERSION":
                    status_icon = "🌊 [RSI(2) OVERSOLD BOUNCE]"
                elif strat_label == "STAGE2_PULLBACK_VCP":
                    status_icon = "🎯 [STAGE2 PULLBACK VCP]"
                elif strat_label == "CLENOW_MOMENTUM":
                    status_icon = "🚀 [CLENOW MOMENTUM LEADER]"
                elif strat_label == "SECTOR_ROTATION":
                    status_icon = "👑 [SECTOR LEADER BUY]"
                else:
                    status_icon = "🔥 [MOMENTUM BUY SETUP]"
            else:
                if not sector_rs_pass:
                    rej_r = "sector_rs_below_threshold"
                elif not metrics.get("is_stage_2"):
                    rej_r = "not_stage2_trend"
                elif not metrics.get("is_breakout"):
                    rej_r = "no_20d_breakout"
                elif metrics.get("adx", 0.0) < self.min_adx:
                    rej_r = "adx_below_threshold"
                elif metrics.get("rvol", 0.0) < self.min_rvol:
                    rej_r = "rvol_below_threshold"
                elif metrics.get("rs_alpha", 0.0) <= 0.0:
                    rej_r = f"rs_below_threshold:{metrics.get('rs_alpha', 0.0):+.2f}%"
                elif not metrics.get("extension_pass", True):
                    cmp_p = float(metrics.get("current_price", 0.0) or 0.0)
                    ema50_p = float(metrics.get("ema_50", 0.0) or 0.0)
                    ext_pct = ((cmp_p / ema50_p) - 1.0) * 100.0 if ema50_p > 0 else 0.0
                    rej_r = (
                        f"extended_above_ema50:+{ext_pct:.1f}%>{self.max_extension_pct * 100:.1f}%"
                    )
                elif not metrics.get("sma_200_slope_pass", True):
                    rej_r = "falling_sma200_slope"
                elif not metrics.get("turnover_pass", True):
                    rej_r = f"low_turnover_below_{self.min_daily_turnover_cr:.1f}cr"
                elif (
                    float(metrics.get("dist_to_52w_high", 100.0)) / 100.0
                    < self.min_dist_to_52w_high_pct
                ):
                    rej_r = (
                        f"below_52w_high_band:{float(metrics.get('dist_to_52w_high', 0.0)):.1f}%"
                        f"<{self.min_dist_to_52w_high_pct * 100:.0f}%"
                    )
                elif (
                    float(metrics.get("dist_from_52w_low", 100.0)) / 100.0
                    < self.min_dist_from_52w_low_pct
                ):
                    rej_r = (
                        f"too_close_to_52w_low:{float(metrics.get('dist_from_52w_low', 0.0)):.1f}%"
                        f"<{self.min_dist_from_52w_low_pct * 100:.0f}%"
                    )
                else:
                    rej_r = "filter_not_met"
                log_event(f"REJECTION | symbol={clean_sym} reason={rej_r}", mode=self.mode)
                if metrics["is_stage_2"]:
                    status_icon = "👀 [STAGE 2 WATCH]"
                else:
                    status_icon = "⚪ [CONSOLIDATION]"

            print(
                f"{status_icon:<26} {clean_sym:<10} CMP: ₹{metrics['current_price']:<9,.2f} "
                f"50-EMA: ₹{metrics['ema_50']:<8,.2f} RVol: {metrics['rvol']:<4.2f}x "
                f"ADX: {metrics['adx']:<4.1f} RSI(2): {metrics['rsi2']:<4.1f} Score: {metrics['conviction_score']}/100"
            )

        # Sort qualified candidates by conviction score descending
        candidates.sort(key=lambda x: x["conviction_score"], reverse=True)

        log_event(
            f"SCAN_GATES | evaluated={len(self.watchlist)} data_ok={data_ok_count} reg_ok={reg_ok_count} sector_ok={sector_ok_count} qualified={len(candidates)}",
            mode=self.mode,
        )
        log_event(f"SCAN_END | candidates={len(candidates)}", mode=self.mode)
        print(f"\n📊 Swing Scan Complete: Found {len(candidates)} high-conviction candidate(s).")
        return candidates

    def reconcile_gtts(self) -> dict[str, Any]:
        """
        Reconciles exchange GTT stop-loss orders with the active swing portfolio:
          - Only manages GTTs created by this agent (tracked in data/gtt_registry_{mode}.json).
          - Foreign GTTs (not in registry) are NEVER modified or deleted; alerts once per day.
          - Inactive registry GTTs: checks broker holdings/positions first before re-arming.
            If position is gone, removes portfolio record and alerts.
            If position is still held, re-arms GTT stop and alerts.
          - Orphan agent GTTs (in registry but no portfolio position) are cancelled.
          - Held swing positions with missing GTTs are re-armed and registry is updated.
        """
        if self.mode != "LIVE" or not self.order_mgr.kite:
            return {"rearmed": [], "cancelled": []}

        portfolio = self.portfolio_mgr.load_portfolio()
        active_gtts = self.order_mgr.get_active_gtts()
        registry = self.order_mgr.gtt_registry

        broker_active_by_id: dict[str, dict[str, Any]] = {}
        for g in active_gtts:
            raw_id = str(g.get("id", g.get("trigger_id", "")))
            if raw_id:
                broker_active_by_id[raw_id] = g

        rearmed: list[dict[str, Any]] = []
        cancelled: list[dict[str, Any]] = []
        matched_gtt_ids: set[str] = set()
        today_str = datetime.now(IST).strftime("%Y-%m-%d")

        # 1. Inspect all active GTTs reported by broker
        for raw_id, g in broker_active_by_id.items():
            sym = g.get("condition", {}).get("tradingsymbol", "")
            if not sym and g.get("orders"):
                sym = g["orders"][0].get("tradingsymbol", "")

            # Check if this GTT belongs to this agent
            if not registry.is_registered(raw_id):
                # Foreign GTT: Never modify or delete!
                print(
                    f"🛡️ [Foreign GTT Ignored] GTT ID {raw_id} for {sym} is not registered by this agent. Retaining untouched."
                )
                last_alert_date = self._foreign_gtt_alert_dates.get(raw_id)
                if last_alert_date != today_str:
                    self._foreign_gtt_alert_dates[raw_id] = today_str
                    alert_msg = (
                        f"⚠️ *[Foreign GTT Detected — {self.mode}]*\n"
                        f"Active exchange GTT ID `{raw_id}` ({sym}) was not created by this agent.\n"
                        f"Foreign GTT is protected and will NEVER be modified or cancelled."
                    )
                    send_telegram_alert(alert_msg)
                continue

            # It is an agent-created GTT: check if it matches an active swing holding
            matched = False
            for p_sym, pos in portfolio.items():
                if str(pos.get("gtt_id", "")) == raw_id:
                    matched = True
                    matched_gtt_ids.add(raw_id)
                    break
                if not pos.get("gtt_id") and p_sym.upper().strip() == sym.upper().strip():
                    self.portfolio_mgr.update_position(p_sym, {"gtt_id": raw_id})
                    matched = True
                    matched_gtt_ids.add(raw_id)
                    break

            if not matched:
                # Orphan GTT created by this agent! Cancel it.
                print(
                    f"🚨 [Orphan Agent GTT] Registered GTT ID {raw_id} for {sym} has no matching open swing position. Cancelling..."
                )
                self.order_mgr.delete_gtt_order(raw_id)
                cancelled.append({"id": raw_id, "symbol": sym})
                alert_msg = (
                    f"🚨 *[ORPHAN GTT CANCELLED — {self.mode}]*\n"
                    f"Agent GTT ID `{raw_id}` ({sym}) had no matching position in swing portfolio.\n"
                    f"Successfully deleted orphan GTT from exchange and updated registry."
                )
                send_telegram_alert(alert_msg)

        # 2. Check registered GTTs that are no longer active at the broker
        reg_data = registry.load()
        for reg_id, reg_entry in list(reg_data.items()):
            if reg_id not in broker_active_by_id and reg_entry.get("status") == "active":
                sym = reg_entry.get("symbol", "")
                registry.update_gtt(reg_id, status="triggered_or_cancelled")
                print(
                    f"⚠️ [Inactive GTT] Registered GTT {reg_id} ({sym}) is no longer active at broker. Verifying holdings..."
                )
                broker_qty = self.order_mgr.get_broker_cnc_quantity(sym)
                if broker_qty <= 0:
                    if sym in portfolio:
                        print(
                            f"🛡️ [GTT Trigger Confirmed] Broker holds 0 shares of {sym}. Removing position from portfolio..."
                        )
                        self.portfolio_mgr.remove_position(sym)
                        portfolio = self.portfolio_mgr.load_portfolio()
                    registry.remove_gtt(reg_id)
                    alert_msg = (
                        f"🛡️ *[GTT STOP TRIGGERED — {self.mode}]*\n"
                        f"GTT ID `{reg_id}` for `{sym}` is no longer active and broker confirms 0 shares held.\n"
                        f"Position successfully closed and removed from portfolio state."
                    )
                    send_telegram_alert(alert_msg)
                else:
                    if sym in portfolio:
                        pos = portfolio[sym]
                        sl_price = float(
                            pos.get("current_stop_loss", pos.get("initial_stop_loss", 0.0))
                        )
                        qty = int(pos.get("quantity", broker_qty))
                        print(
                            f"⚠️ [GTT Inactive But Held] {sym} ({qty} qty) still held but GTT {reg_id} is inactive. Re-arming SL @ ₹{sl_price:,.2f}..."
                        )
                        try:
                            new_gtt_id = self.order_mgr.place_gtt_stop_loss(
                                symbol=sym,
                                quantity=qty,
                                trigger_price=sl_price,
                            )
                            if new_gtt_id:
                                self.portfolio_mgr.update_position(sym, {"gtt_id": str(new_gtt_id)})
                                matched_gtt_ids.add(str(new_gtt_id))
                                rearmed.append(
                                    {
                                        "symbol": sym,
                                        "gtt_id": str(new_gtt_id),
                                        "trigger_price": sl_price,
                                    }
                                )
                                alert_msg = (
                                    f"🛡️ *[GTT RE-ARMED — {self.mode}]*\n"
                                    f"Position `{sym}` still held ({qty} qty) after GTT `{reg_id}` became inactive.\n"
                                    f"Re-armed new GTT ID: `{new_gtt_id}` @ Trigger: ₹{sl_price:,.2f}"
                                )
                                send_telegram_alert(alert_msg)
                        except Exception as ge:
                            print(f"🚨 [GTT Re-Arming Failed] Failed to re-arm GTT for {sym}: {ge}")

        # 3. Check held swing positions that have no active GTT
        for symbol, pos in portfolio.items():
            pos_gtt_id = str(pos.get("gtt_id", "")) if pos.get("gtt_id") else None
            if (
                not pos_gtt_id
                or pos_gtt_id == "gtt_pending"
                or pos_gtt_id not in broker_active_by_id
            ):
                if pos_gtt_id in matched_gtt_ids:
                    continue
                sl_price = float(pos.get("current_stop_loss", pos.get("initial_stop_loss", 0.0)))
                qty = int(pos.get("quantity", 0))
                if sl_price > 0 and qty > 0:
                    print(
                        f"⚠️ [GTT Re-Arming] Held position {symbol} ({qty} qty) has no active GTT. Re-arming SL @ ₹{sl_price:,.2f}..."
                    )
                    try:
                        new_gtt_id = self.order_mgr.place_gtt_stop_loss(
                            symbol=symbol,
                            quantity=qty,
                            trigger_price=sl_price,
                        )
                        if new_gtt_id:
                            self.portfolio_mgr.update_position(symbol, {"gtt_id": str(new_gtt_id)})
                            matched_gtt_ids.add(str(new_gtt_id))
                            rearmed.append(
                                {
                                    "symbol": symbol,
                                    "gtt_id": str(new_gtt_id),
                                    "trigger_price": sl_price,
                                }
                            )
                            alert_msg = (
                                f"🛡️ *[GTT RE-ARMED — {self.mode}]*\n"
                                f"Held position `{symbol}` had no active exchange GTT stop-loss.\n"
                                f"Re-armed GTT ID: `{new_gtt_id}` | Qty: {qty} @ Trigger: ₹{sl_price:,.2f}"
                            )
                            send_telegram_alert(alert_msg)
                    except Exception as ge:
                        print(f"🚨 [GTT Re-Arming Failed] Failed to re-arm GTT for {symbol}: {ge}")

        return {"rearmed": rearmed, "cancelled": cancelled}

    def _place_cnc(
        self,
        symbol: str,
        side: str,
        qty: int,
        ref_price: float,
        stop_loss_price: float | None = None,
        target_price: float | None = None,
        sector: str = "",
        conviction_score: float = 75.0,
        reason: str = "",
        idempotency_key: str = "",
        ignore_hours: bool = False,
    ) -> tuple[bool, int, float, str | None, str]:
        """
        Submits a checked CNC order through OrderManager.
        Uses a marketable limit (0.5% buffer) in LIVE mode and verifies fill confirmation.
        Returns (ok, filled_qty, avg_price, gtt_id, reason).
        Never trusts the ledger without fill confirmation.
        """
        if self.mode != "LIVE":
            res = self.order_mgr.place_order(
                symbol=symbol,
                transaction_type=side.upper(),
                quantity=qty,
                order_type="MARKET",
                price=ref_price,
                product="CNC",
                stop_loss_price=stop_loss_price,
                target_price=target_price,
                sector=sector,
                conviction_score=conviction_score,
                reason=reason,
                idempotency_key=idempotency_key,
            )
            log_event(
                f"ORDER_ATTEMPT | symbol={symbol} side={side.upper()} qty={qty} price={ref_price:.2f} "
                f"order_id={res.get('order_id', 'N/A')} status={res.get('status')} reason={res.get('reason', '')}",
                mode=self.mode,
            )
            if (
                res.get("status") not in ("success", "partial", "COMPLETE")
                or int(res.get("quantity", 0)) <= 0
            ):
                return False, 0, 0.0, None, str(res.get("reason", "order failed"))
            return (
                True,
                int(res["quantity"]),
                float(res.get("price", ref_price)),
                res.get("gtt_id"),
                "filled",
            )

        # LIVE mode: strictly gate on market hours
        is_open, open_reason = is_market_open()
        if not is_open and not ignore_hours:
            return False, 0, 0.0, None, f"Market is closed ({open_reason})"

        tick_size = self.order_mgr.get_tick_size(symbol)
        px = snap_to_tick(
            ref_price * (1.005 if side.upper() == "BUY" else 0.995), tick_size=tick_size
        )
        res = self.order_mgr.place_order(
            symbol=symbol,
            transaction_type=side.upper(),
            quantity=qty,
            order_type="LIMIT",
            price=px,
            product="CNC",
            stop_loss_price=stop_loss_price,
            target_price=target_price,
            sector=sector,
            conviction_score=conviction_score,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        if (
            res.get("status") not in ("success", "partial", "COMPLETE")
            or int(res.get("quantity", 0)) <= 0
        ):
            return False, 0, 0.0, None, str(res.get("reason", "order failed"))
        return (
            True,
            int(res["quantity"]),
            float(res.get("price", ref_price)),
            res.get("gtt_id"),
            "filled",
        )

    def manage_open_positions(self, ignore_hours: bool = False) -> list[dict[str, Any]]:
        """
        Evaluates active swing positions against daily candle closes:
          1. Checks for new Critical Regulatory Red Flags (Emergency Exit)
          2. Initial Stop-Loss (-8%)
          3. Dynamic 50-day EMA Trailing Stop Breakdown
          4. +15% Target 1 Scale-out / Breakeven Stop Adjustment
          5. +25% Target 2 Runner Exit
        Returns list of executed exit actions.
        """
        is_open, open_reason = is_market_open()
        if not is_open and not ignore_hours:
            print(
                f"[Clock] Indian Stock Market is currently CLOSED ({open_reason}). Skipping swing exit management."
            )
            return []

        portfolio = self.portfolio_mgr.load_portfolio()
        if not portfolio:
            print("[Swing Engine] No open swing positions to manage.")
            return []

        print(f"\n🔍 [SWING PORTFOLIO MANAGEMENT] Evaluating {len(portfolio)} open position(s)...")
        exit_actions = []

        for symbol, pos in list(portfolio.items()):
            df = self.fetch_daily_candles(symbol)
            if df is None or df.empty:
                continue

            curr_price = float(df["Close"].iloc[-1])
            entry_price = float(pos["entry_price"])
            highest_price = max(float(pos.get("highest_price", entry_price)), curr_price)

            # Update 50-day EMA trailing stop
            ema_50 = float(
                df["Close"].ewm(span=self.trail_ema_period, adjust=False).mean().iloc[-1]
            )

            # Check Governance / Regulatory announcements
            reg_risk = check_symbol_regulatory_flags(symbol)
            critical_risk = reg_risk.get("status") == "VALID" and reg_risk.get(
                "has_critical_issue", False
            )

            if reg_risk.get("status") == "FAILED":
                now_ts = time.time()
                last_alert_time = self._reg_feed_alert_timestamps.get(symbol, 0.0)
                if (now_ts - last_alert_time) >= 3600.0:
                    self._reg_feed_alert_timestamps[symbol] = now_ts
                    alert_msg = (
                        f"⚠️ [Regulatory Feed Alert] NSE announcements feed failed for held position {symbol}: "
                        f"{reg_risk.get('reason')}. Retrying next cycle."
                    )
                    print(alert_msg)
                    send_telegram_alert(alert_msg)

            trail_hit = False
            if curr_price < ema_50:
                if self.trail_requires_profit_pct > 0.0:
                    if highest_price >= entry_price * (1.0 + self.trail_requires_profit_pct):
                        trail_hit = True
                else:
                    trail_hit = True

            # Calculate holding period (days) for Time-Stop evaluation
            holding_days = 0
            entry_time_str = str(pos.get("entry_time") or pos.get("entry_date") or "")
            if entry_time_str:
                try:
                    entry_dt = datetime.fromisoformat(entry_time_str.split()[0]).date()
                    holding_days = max(0, (datetime.now(IST).date() - entry_dt).days)
                except Exception:
                    pass

            fast_failure_hit = False
            time_stop_hit = False
            dynamic_exit_reason = None
            if self.time_stop_mode == "dynamic":
                # Count trading sessions held (weekdays excluding NSE holidays)
                bars_held = holding_days
                if entry_time_str:
                    try:
                        entry_dt = datetime.fromisoformat(entry_time_str.split()[0]).date()
                        today_dt = datetime.now(IST).date()
                        bars_held = max(
                            0,
                            sum(
                                1
                                for d in range(1, (today_dt - entry_dt).days + 1)
                                if (day := entry_dt + timedelta(days=d)).weekday() < 5
                                and not is_exchange_holiday(day)[0]
                            ),
                        )
                    except Exception:
                        bars_held = holding_days
                rev_ema = float(
                    df["Close"].ewm(span=self.review_structure_ema, adjust=False).mean().iloc[-1]
                )
                rev_atr_series = (
                    (df["High"] - df["Low"]).rolling(14, min_periods=5).mean()
                    if {"High", "Low"}.issubset(df.columns)
                    else None
                )
                rev_atr = (
                    float(rev_atr_series.iloc[-1])
                    if rev_atr_series is not None and not pd.isna(rev_atr_series.iloc[-1])
                    else (entry_price * 0.02)
                )
                rev_adx_series = calculate_adx(df, period=14)
                rev_adx = (
                    float(rev_adx_series.iloc[-1])
                    if not rev_adx_series.empty and not pd.isna(rev_adx_series.iloc[-1])
                    else 0.0
                )
                today_str = datetime.now(IST).strftime("%Y-%m-%d")
                prev_streak = int(pos.get("review_weak_streak", 0))
                last_rev_date = str(pos.get("review_last_date", ""))
                rev = evaluate_daily_position_health(
                    entry_price=entry_price,
                    close_price=curr_price,
                    bars_held=bars_held,
                    target_1_hit=bool(pos.get("target_1_hit", False)),
                    structure_ema=rev_ema,
                    atr=rev_atr,
                    adx=rev_adx,
                    prev_weak_streak=prev_streak,
                    grace_bars=self.review_grace_bars,
                    atr_pace_mult=self.review_atr_pace_mult,
                    exit_score_threshold=self.review_exit_score_threshold,
                    exit_confirm_days=self.review_exit_confirm_days,
                )
                # Persist weak_streak at most once per calendar day (avoid 60s poll double-count)
                if last_rev_date != today_str:
                    pos["review_weak_streak"] = rev.weak_streak
                    pos["review_last_score"] = rev.score
                    pos["review_last_date"] = today_str
                    portfolio[symbol] = pos
                    self.portfolio_mgr.save_portfolio(portfolio)
                    log_event(
                        f"POSITION_REVIEW | symbol={symbol} score={rev.score:.1f} "
                        f"weak_streak={rev.weak_streak} bars_held={bars_held} "
                        f"exit={rev.should_exit}",
                        mode=self.mode,
                    )
                if rev.should_exit:
                    dynamic_exit_reason = rev.reason
            else:
                failure_stop_limit = int(getattr(config, "SWING_FAILURE_STOP_DAYS", 6))
                if (
                    failure_stop_limit > 0
                    and holding_days >= failure_stop_limit
                    and not pos.get("target_1_hit")
                    and curr_price < entry_price
                ):
                    fast_failure_hit = True

                if self.max_holding_days > 0 and holding_days >= self.max_holding_days:
                    # If position has not reached Target 1 and return is flat/stagnant (< +5% gain)
                    if not pos.get("target_1_hit") and curr_price < entry_price * 1.05:
                        time_stop_hit = True

            pos_strat = pos.get("strategy", "STAGE2_BREAKOUT")
            exit_reason = None
            active_sl = float(pos.get("current_stop_loss", pos.get("initial_stop_loss", 0.0)))

            if pos_strat == "RSI2_MEAN_REVERSION":
                # Strategy 2: Larry Connors RSI(2) Mean-Reversion Exits
                rsi2_series = calculate_rsi(df, period=2)
                curr_rsi2 = float(rsi2_series.iloc[-1]) if not rsi2_series.empty else 50.0
                sma_5 = (
                    float(df["Close"].rolling(self.rsi2_sma_exit_period).mean().iloc[-1])
                    if len(df) >= self.rsi2_sma_exit_period
                    else curr_price
                )

                if critical_risk:
                    exit_reason = (
                        f"Emergency Regulatory Exit: {reg_risk.get('reason', 'Critical red flag')}"
                    )
                elif curr_price <= active_sl:
                    exit_reason = f"RSI(2) Stop-Loss Hit (₹{curr_price:,.2f} <= ₹{active_sl:,.2f} [-{self.stop_loss_pct * 100:.1f}%])"
                elif curr_price >= sma_5:
                    exit_reason = f"RSI(2) Mean-Reversion Target Hit (Close ₹{curr_price:,.2f} >= 5-SMA ₹{sma_5:,.2f})"
                elif curr_rsi2 >= self.rsi2_exit_threshold:
                    exit_reason = f"RSI(2) Overbought Target Hit (RSI(2) {curr_rsi2:.1f} >= {self.rsi2_exit_threshold:.1f})"
                elif self.rsi2_max_holding_days > 0 and holding_days >= self.rsi2_max_holding_days:
                    exit_reason = f"RSI(2) Time-Stop Hit (Held {holding_days} days >= {self.rsi2_max_holding_days} days)"
            else:
                if critical_risk:
                    exit_reason = (
                        f"Emergency Regulatory Exit: {reg_risk.get('reason', 'Critical red flag')}"
                    )
                elif curr_price <= active_sl:
                    # Check broker net quantity first to avoid double-sell if GTT already executed
                    if self.order_mgr.kite is not None:
                        broker_qty = self.order_mgr.get_broker_cnc_quantity(symbol)
                        if broker_qty <= 0:
                            print(
                                f"ℹ️ [GTT Already Executed] Broker net quantity for {symbol} is 0. Position already exited on exchange."
                            )
                            if pos.get("gtt_id"):
                                self.order_mgr.gtt_registry.remove_gtt(str(pos["gtt_id"]))
                            trade = self.portfolio_mgr.close_position(
                                symbol=symbol,
                                exit_price=active_sl,
                                reason="GTT Stop-Loss Executed at Broker",
                            )
                            if trade:
                                exit_actions.append(trade)
                            send_telegram_alert(
                                f"ℹ️ *[GTT EXECUTED AT BROKER — {self.mode}]*\n"
                                f"Broker quantity for `{symbol}` is 0. Position closed in portfolio."
                            )
                            continue
                    exit_reason = (
                        f"Breakeven Stop Hit (₹{curr_price:,.2f} <= ₹{active_sl:,.2f})"
                        if active_sl >= entry_price
                        else f"Initial Stop-Loss Hit (₹{curr_price:,.2f} <= ₹{active_sl:,.2f} [-{self.stop_loss_pct * 100:.1f}%])"
                    )
                elif trail_hit:
                    # Trailing EMA exit applies when below 50-EMA (gated by profit hurdle if configured)
                    exit_reason = f"50-Day EMA Trailing Breakdown (Close ₹{curr_price:,.2f} < 50-EMA ₹{ema_50:,.2f})"
                elif curr_price >= float(pos["target_2"]):
                    exit_reason = f"Target 2 Runner Achieved (+{self.target_2_pct * 100:.1f}%)"
                elif dynamic_exit_reason:
                    exit_reason = dynamic_exit_reason
                elif fast_failure_hit:
                    failure_stop_limit = int(getattr(config, "SWING_FAILURE_STOP_DAYS", 6))
                    exit_reason = f"Breakout Failure Stop Hit (Held {holding_days} days >= {failure_stop_limit} days with return < 0.0%)"
                elif time_stop_hit:
                    exit_reason = f"Time-Stop Hit (Held {holding_days} days >= {self.max_holding_days} days with stagnant return <+5.0%)"

            if exit_reason:
                print(
                    f"\n🚨 [SWING EXIT SIGNAL] {symbol} @ ₹{curr_price:,.2f} — Reason: {exit_reason}"
                )
                log_event(
                    f"EXIT_SIGNAL | symbol={symbol} price={curr_price:.2f} reason={exit_reason}",
                    mode=self.mode,
                )
                if self.mode == "LIVE":
                    is_open, open_reason = is_market_open()
                    if not is_open and not ignore_hours:
                        alert_msg = f"⚠️ Swing EXIT deferred for {symbol}: Market is closed ({open_reason}). Position still open."
                        print(alert_msg)
                        continue

                exit_res = self.order_mgr.place_order(
                    symbol=symbol,
                    transaction_type="SELL",
                    quantity=pos["quantity"],
                    order_type="MARKET",
                    price=curr_price,
                    product="CNC",
                )
                log_event(
                    f"ORDER_ATTEMPT | symbol={symbol} side=SELL qty={pos['quantity']} price={curr_price:.2f} "
                    f"order_id={exit_res.get('order_id', 'N/A')} status={exit_res.get('status')} reason={exit_res.get('reason', exit_reason)}",
                    mode=self.mode,
                )
                if (
                    exit_res.get("status") not in ("success", "partial", "COMPLETE")
                    or int(exit_res.get("quantity", 0)) <= 0
                ):
                    alert_msg = f"⚠️ Swing EXIT FAILED {symbol}: {exit_res.get('reason', 'order failed')}. Position still open."
                    print(alert_msg)
                    send_telegram_alert(alert_msg)
                    continue

                if pos.get("gtt_id"):
                    self.order_mgr.delete_gtt_order(str(pos["gtt_id"]))

                fq = int(exit_res.get("quantity", pos["quantity"]))
                fpx = float(exit_res.get("price", curr_price))
                part_qty = fq if fq < pos["quantity"] else None
                trade = self.portfolio_mgr.close_position(
                    symbol=symbol,
                    exit_price=fpx,
                    reason=f"Partial: {exit_reason}" if part_qty else exit_reason,
                    quantity_to_close=part_qty,
                )
                if trade:
                    exit_actions.append(trade)
                    pnl_sign = "+" if trade["net_pnl"] >= 0 else ""
                    alert_msg = (
                        f"🚪 *[SWING POSITION CLOSED — {self.mode}]*\n"
                        f"• Symbol: `{symbol}` (CNC Delivery)\n"
                        f"• Entry: ₹{entry_price:,.2f} | Exit: ₹{fpx:,.2f}\n"
                        f"• Qty: {trade['quantity']} | Held: {trade['holding_days']} days\n"
                        f"• Net PnL: *{pnl_sign}₹{trade['net_pnl']:,.2f} ({pnl_sign}{trade['roi_pct']:.2f}%)*\n"
                        f"• Reason: _{trade['exit_reason']}_"
                    )
                    send_telegram_alert(alert_msg)
            else:
                # Target 1 scale-out / breakeven trigger
                updates: dict[str, Any] = {
                    "highest_price": round(highest_price, 2),
                    "trail_ema": round(ema_50, 2),
                }
                # Ratchet Stop to Breakeven (+ charges buffer) once peak gain hits configured trigger
                be_trigger_pct = float(getattr(config, "SWING_BREAKEVEN_TRIGGER_PCT", 0.04))
                be_buffer_pct = float(getattr(config, "SWING_BREAKEVEN_BUFFER_PCT", 0.0035))
                if pos_strat != "RSI2_MEAN_REVERSION" and highest_price >= entry_price * (
                    1.0 + be_trigger_pct
                ):
                    be_sl = round(entry_price * (1.0 + be_buffer_pct), 2)
                    if active_sl < be_sl:
                        active_sl = be_sl
                        updates["current_stop_loss"] = active_sl

                # Option A: Dynamic Profit Ratchet (Lock in +8.0% gain once runner reaches >= +12.0%)
                if (
                    pos_strat != "RSI2_MEAN_REVERSION"
                    and pos.get("target_1_hit")
                    and highest_price >= entry_price * 1.12
                ):
                    ratchet_sl = entry_price * 1.08
                    if active_sl < ratchet_sl:
                        active_sl = ratchet_sl
                        updates["current_stop_loss"] = round(active_sl, 2)

                if (
                    pos_strat != "RSI2_MEAN_REVERSION"
                    and curr_price >= float(pos["target_1"])
                    and not pos.get("target_1_hit")
                ):
                    # Scale out 50% if quantity >= 2
                    half_qty = pos["quantity"] // 2
                    scale_out_success = False
                    if half_qty > 0:
                        if self.mode == "LIVE":
                            is_open, open_reason = is_market_open()
                            if not is_open and not ignore_hours:
                                so_res = {
                                    "status": "rejected",
                                    "reason": f"Market closed ({open_reason})",
                                }
                            else:
                                so_res = self.order_mgr.place_order(
                                    symbol=symbol,
                                    transaction_type="SELL",
                                    quantity=half_qty,
                                    order_type="MARKET",
                                    price=curr_price,
                                    product="CNC",
                                )
                        else:
                            so_res = self.order_mgr.place_order(
                                symbol=symbol,
                                transaction_type="SELL",
                                quantity=half_qty,
                                order_type="MARKET",
                                price=curr_price,
                                product="CNC",
                            )

                        if (
                            so_res.get("status") in ("success", "partial", "COMPLETE")
                            and int(so_res.get("quantity", 0)) > 0
                        ):
                            fq_so = int(so_res["quantity"])
                            fpx_so = float(so_res.get("price", curr_price))
                            scale_out_success = True
                            partial_trade = self.portfolio_mgr.close_position(
                                symbol=symbol,
                                exit_price=fpx_so,
                                reason="Target 1 Partial Scale-Out (+15.0%)",
                                quantity_to_close=fq_so,
                            )
                            if partial_trade:
                                exit_actions.append(partial_trade)
                                send_telegram_alert(
                                    f"🎯 *[TARGET 1 SCALE-OUT — {self.mode}]*\n"
                                    f"• Symbol: `{symbol}` | Sold: {fq_so}x @ ₹{fpx_so:,.2f} (+{self.target_1_pct * 100:.1f}%)\n"
                                    f"• Stop-Loss on remaining {pos['quantity'] - fq_so} shares moved to Breakeven (₹{entry_price:,.2f})"
                                )

                    rem_qty = pos["quantity"] - (half_qty if scale_out_success else 0)
                    updates["target_1_hit"] = True
                    updates["current_stop_loss"] = round(entry_price, 2)
                    print(
                        f"🎯 [SWING TARGET 1 HIT] {symbol} reached +{self.target_1_pct * 100:.1f}%. Moving SL to breakeven (₹{entry_price:,.2f})."
                    )
                    if pos.get("gtt_id"):
                        self.order_mgr.modify_gtt_stop_loss(
                            gtt_id=str(pos["gtt_id"]),
                            symbol=symbol,
                            quantity=rem_qty,
                            new_trigger_price=round(entry_price, 2),
                            last_price=curr_price,
                        )

                old_sl = float(pos.get("current_stop_loss", pos.get("initial_stop_loss", 0.0)))
                new_sl = float(updates.get("current_stop_loss", old_sl))
                if new_sl != old_sl and pos.get("gtt_id"):
                    self.order_mgr.modify_gtt_stop_loss(
                        gtt_id=str(pos["gtt_id"]),
                        symbol=symbol,
                        quantity=pos["quantity"],
                        new_trigger_price=new_sl,
                        last_price=curr_price,
                    )

                self.portfolio_mgr.update_position(symbol, updates)
                unrealized = (curr_price - entry_price) * pos["quantity"]
                pnl_str = f"+₹{unrealized:,.2f}" if unrealized >= 0 else f"-₹{abs(unrealized):,.2f}"
                print(
                    f"   Holding {symbol:<10} Qty: {pos['quantity']:<4} CMP: ₹{curr_price:<8,.2f} "
                    f"Buy: ₹{entry_price:<8,.2f} 50-EMA: ₹{ema_50:<8,.2f} PnL: {pnl_str}"
                )

        return exit_actions

    def execute_new_entries(
        self, candidates: list[dict[str, Any]], ignore_hours: bool = False
    ) -> list[dict[str, Any]]:
        """
        Allocates segregated capital to top-ranked qualified swing candidates.
        Enforces market hours, regime validation, position limits, aggregate portfolio risk cap,
        sector caps, and unified PreTradeValidator execution for both PAPER and LIVE modes.
        """
        # 1. Market Hours Gate
        is_open, open_reason = is_market_open()
        if not is_open and not ignore_hours:
            print(
                f"[Clock] Indian Stock Market is currently CLOSED ({open_reason}). Skipping swing entries."
            )
            return []

        # 2. Daily Loss / Kill-Switch Gate
        halted, halt_reason = is_trading_halted(self.mode)
        if halted:
            self.kill_switch_triggered = True
            self.kill_reason = halt_reason
        loss_ok, loss_msg = self.check_swing_daily_loss()
        if not loss_ok or self.kill_switch_triggered:
            print(f"[Swing Kill-Switch] Entry blocked: {self.kill_reason or loss_msg}")
            return []

        # 3. Market Regime Gate (Longs must be permitted; fails closed on error)
        regime_size_mult = 1.0
        try:
            regime_detector = MarketRegimeDetector(
                benchmark_symbol=config.BENCHMARK_INDEX, mode=self.mode
            )
            regime = regime_detector.detect_regime(timeframe="1d")
            log_event(
                f"REGIME | regime={regime.get('regime')} allow_longs={regime.get('allow_longs')} "
                f"nifty_close={regime.get('price', regime.get('benchmark_close', regime.get('close', 'N/A')))} "
                f"nifty_sma200={regime.get('sma200', regime.get('benchmark_sma200', regime.get('sma_200', 'N/A')))} "
                f"reason={regime.get('reason', '')}",
                mode=self.mode,
            )
            if not regime.get("allow_longs", False):
                reason_msg = (
                    regime.get("reason")
                    or regime.get("description")
                    or "Macro conditions unfavorable"
                )
                print(
                    f"[Swing Regime Block] Regime '{regime.get('regime')}' does not allow longs: {reason_msg}. Skipping swing entries."
                )
                log_event(
                    f"REJECTION | symbol=PORTFOLIO reason=regime_veto:{reason_msg}", mode=self.mode
                )
                return []
            regime_size_mult = float(regime.get("regime_size_mult", 1.0))
        except Exception as e:
            print(f"[Swing Regime Error] Failed to determine market regime: {e}. Failing closed.")
            log_event(
                f"REJECTION | symbol=PORTFOLIO reason=regime_error:{e}",
                level=logging.WARNING,
                mode=self.mode,
            )
            return []

        portfolio = self.portfolio_mgr.load_portfolio()
        available_slots = self.portfolio_mgr.max_positions - len(portfolio)
        available_budget = self.portfolio_mgr.get_available_budget()

        if available_slots <= 0:
            print(
                f"[Swing Engine] All {self.portfolio_mgr.max_positions} swing positions are occupied. Skipping new buys."
            )
            return []

        if available_budget < 2000.0:
            print(
                f"[Swing Engine] Available swing budget (₹{available_budget:,.2f}) is below minimum threshold. Skipping new buys."
            )
            return []

        # Build sector counts and compute existing aggregate open portfolio risk
        sector_counts: dict[str, int] = {}
        open_risk = 0.0
        for p_sym, pos in portfolio.items():
            sec = self.get_symbol_sector(p_sym)
            if sec:
                sector_counts[sec] = sector_counts.get(sec, 0) + 1
            p_qty = int(pos.get("quantity", 0))
            p_entry = float(pos.get("entry_price", 0.0))
            p_sl = float(
                pos.get(
                    "current_stop_loss",
                    pos.get("initial_stop_loss", p_entry * (1.0 - self.stop_loss_pct)),
                )
            )
            open_risk += max(0.0, (p_entry - p_sl) * p_qty)

        effective_budget = self.portfolio_mgr.get_effective_capital_budget()
        max_allowed_portfolio_risk = round(self.max_portfolio_risk_pct * effective_budget, 2)

        # In LIVE mode, verify available cash margin from broker to prevent reject (C8)
        available_cash = available_budget
        if self.mode == "LIVE" and self.order_mgr.kite is not None:
            try:
                margins_res = self.order_mgr.kite.margins("equity")
                if isinstance(margins_res, dict):
                    avail = margins_res.get("available")
                    if isinstance(avail, dict):
                        cash_val = avail.get("cash", avail.get("live_balance"))
                        if isinstance(cash_val, (int, float)) and cash_val > 0:
                            available_cash = min(available_cash, float(cash_val))
            except Exception as me:
                print(f"[Warning] Failed to verify live cash margin: {me}")

        new_entries = []
        slot_cap_pct = min(
            self.max_allocation_per_stock,
            1.0 / max(1, self.portfolio_mgr.max_positions),
        )
        slot_budget = round(
            min(
                effective_budget * slot_cap_pct * regime_size_mult,
                available_budget,
                available_cash,
            ),
            2,
        )

        for cand_idx, cand in enumerate(candidates):
            if available_slots <= 0 or available_budget < 2000.0 or available_cash < 2000.0:
                break

            symbol = cand["symbol"]
            if self.order_mgr.is_pending_reconcile(symbol):
                print(
                    f"[Swing Reconcile Lock] Order for {symbol} is unknown pending broker reconciliation. Skipping."
                )
                continue

            pos_strat = cand.get("strategy", "STAGE2_BREAKOUT")

            # 4. Relative Strength Floor (RS > 0 for Breakout / Sector Rotation)
            if pos_strat != "RSI2_MEAN_REVERSION" and cand.get("rs_alpha", 0.0) <= 0.0:
                print(
                    f"[Swing RS Gate] {symbol} RS alpha {cand.get('rs_alpha', 0.0):+.1f}% <= 0.0 (RS floor breached). Skipping."
                )
                continue

            curr_price = cand["current_price"]
            cap_qty = int(slot_budget // curr_price)

            # Institutional Risk-Parity Sizing aligned with 50%-slot Stage-2 Backtest:
            # 4.0% risk budget for A+ setups (>=85 conviction), 3.0% otherwise, scaled by regime_size_mult.
            cand_score = float(cand.get("conviction_score", 75.0))
            risk_pct = 0.040 if cand_score >= 85.0 else 0.030
            risk_budget = effective_budget * risk_pct * regime_size_mult
            risk_per_share = max(
                1.0,
                curr_price
                - (
                    curr_price
                    * (
                        1.0
                        - (
                            min(self.stop_loss_pct, 0.05)
                            if pos_strat == "RSI2_MEAN_REVERSION"
                            else self.stop_loss_pct
                        )
                    )
                ),
            )
            risk_qty = int(risk_budget // risk_per_share)
            quantity = min(risk_qty, cap_qty)

            if quantity < 1:
                print(
                    f"[Swing Sizing] Position size < 1 share (price ₹{curr_price:,.2f}, risk budget ₹{risk_budget:,.2f}). Skipping {symbol}."
                )
                continue

            trade_cost = round(curr_price * quantity, 2)
            can_open, reason = self.portfolio_mgr.can_open_position(
                symbol=symbol, estimated_cost=trade_cost
            )
            if not can_open:
                print(f"[Swing Risk Gate] Cannot open {symbol}: {reason}")
                continue

            # Calculate SL and Targets based on strategy
            if pos_strat == "RSI2_MEAN_REVERSION":
                sl_pct = min(self.stop_loss_pct, 0.05)
                stop_loss = round(curr_price * (1.0 - sl_pct), 2)
                trail_ema = round(curr_price * 0.98, 2)
                target_1 = round(curr_price * 1.05, 2)
                target_2 = round(curr_price * 1.08, 2)
            else:
                stop_loss = round(curr_price * (1.0 - self.stop_loss_pct), 2)
                trail_ema = cand["ema_50"]
                target_1 = round(curr_price * (1.0 + self.target_1_pct), 2)
                target_2 = round(curr_price * (1.0 + self.target_2_pct), 2)

            # 4. Aggregate Portfolio Risk Cap Gate
            cand_risk = round((curr_price - stop_loss) * quantity, 2)
            if (open_risk + cand_risk) > max_allowed_portfolio_risk:
                print(
                    f"[Swing Portfolio Risk Cap] Entry for {symbol} risk INR {cand_risk:,.2f} + open risk INR {open_risk:,.2f} "
                    f"exceeds aggregate cap INR {max_allowed_portfolio_risk:,.2f} ({self.max_portfolio_risk_pct * 100:.1f}% of budget). Skipping."
                )
                continue

            # 4b. kite-cli 5-level depth, bid-ask spread & upper-circuit headroom gate
            if str(getattr(config, "DATA_SOURCE", "zerodha")).lower() == "kite_cli":
                cached_quotes = getattr(self, "_last_batch_quotes", {}) or {}
                q_snap = cached_quotes.get(f"NSE:{symbol}") or cached_quotes.get(symbol)
                from src.common.kite_cli_client import (
                    evaluate_quote_microstructure,
                    fetch_order_charges,
                )

                micro_ok, micro_reason = evaluate_quote_microstructure(q_snap)
                if not micro_ok:
                    print(f"[Swing Microstructure Gate] Skipping {symbol}: {micro_reason}")
                    log_event(
                        f"REJECTION | symbol={symbol} reason=microstructure_veto:{micro_reason}",
                        mode=self.mode,
                    )
                    continue

                est_charges = fetch_order_charges(
                    tradingsymbol=symbol,
                    transaction_type="BUY",
                    quantity=quantity,
                    price=curr_price,
                    product="CNC",
                )
                if est_charges is not None:
                    print(
                        f"[Kite CLI Charges] Est. BUY charges for {quantity}x {symbol}: "
                        f"₹{est_charges['total']:.2f} (STT ₹{est_charges['stt']:.2f}, "
                        f"Stamp ₹{est_charges['stamp_duty']:.2f})"
                    )

            # 5. Mandatory Unified PreTradeValidator (Identical for PAPER and LIVE)
            cand_sector = self.get_symbol_sector(symbol)
            intent = OrderIntent(
                symbol=symbol,
                transaction_type="BUY",
                quantity=quantity,
                price=curr_price,
                order_type="MARKET",
                product="CNC",
                stop_loss_price=stop_loss,
                target_price=target_1,
                sector=cand_sector,
                conviction_score=cand.get("conviction_score", 75.0),
                reason=f"{pos_strat} (Score: {cand.get('conviction_score', 75.0):.1f})",
                idempotency_key=str(cand.get("candle_timestamp") or cand.get("date") or ""),
            )

            val_ok, val_reason = self.order_mgr.pre_trade_validator.validate_intent(
                intent=intent,
                active_positions=portfolio,
                sector_counts=sector_counts,
                available_margin=available_budget,
                deployed_capital=self.portfolio_mgr.get_deployed_capital(),
            )
            if not val_ok:
                print(f"[Swing Pre-Trade Blocked] {symbol}: {val_reason}")
                continue

            print(f"\n🚀 [SWING BUY EXECUTION — {self.mode}]")
            print(
                f"   Symbol: {symbol} | Qty: {quantity} @ ₹{curr_price:,.2f} (Cost: ₹{trade_cost:,.2f})"
            )
            print(
                f"   Initial SL: ₹{stop_loss:,.2f} (-{self.stop_loss_pct * 100:.1f}%) | 50-EMA Trail: ₹{trail_ema:,.2f}"
            )
            print(
                f"   Target 1: ₹{target_1:,.2f} (+{self.target_1_pct * 100:.1f}%) | Target 2: ₹{target_2:,.2f} (+{self.target_2_pct * 100:.1f}%)"
            )

            # Redeem LIQUIDCASE in a single batch if free unparked cash is insufficient (PAPER & LIVE parity).
            # Batching avoids N separate DP charges (₹15.93 each) and prevents same-day LIVE idempotency collisions.
            if self.liquid_cash.enabled and self.liquid_cash.current_value > 0:
                unparked_cash = max(0.0, available_budget - self.liquid_cash.current_value)
                if trade_cost > unparked_cash:
                    remaining_slots = max(1, min(available_slots, len(candidates) - cand_idx))
                    batch_est_cost = min(
                        available_budget,
                        available_cash,
                        max(trade_cost, slot_budget * remaining_slots),
                    )
                    shortfall = batch_est_cost - unparked_cash
                    t0_cash, _, _ = self.liquid_cash.redeem_for_buy(shortfall)
                    if t0_cash <= 0:
                        print(
                            f"[Swing Engine] LIQUIDCASE redemption failed/unavailable for {symbol}. Skipping entry."
                        )
                        continue

            # Execute checked CNC BUY order via OrderManager (validates and routes with fill confirmation)
            ok_buy, fill_quantity, entry_fill_price, gtt_id, why_buy = self._place_cnc(
                symbol=symbol,
                side="BUY",
                qty=quantity,
                ref_price=curr_price,
                stop_loss_price=stop_loss,
                target_price=target_1,
                sector=cand_sector,
                conviction_score=cand.get("conviction_score", 75.0),
                reason=f"{pos_strat} (Score: {cand.get('conviction_score', 75.0):.1f})",
                idempotency_key=str(cand.get("candle_timestamp") or cand.get("date") or ""),
            )
            if not ok_buy or fill_quantity <= 0:
                print(
                    f"[Swing Engine] Order for {symbol} not executed: {why_buy}. Skipping position recording."
                )
                continue

            # Recompute stop and targets from actual fill price (reflecting slippage & partial fill)
            if pos_strat == "RSI2_MEAN_REVERSION":
                sl_pct = min(self.stop_loss_pct, 0.05)
                actual_stop_loss = snap_to_tick(entry_fill_price * (1.0 - sl_pct))
                actual_target_1 = snap_to_tick(entry_fill_price * 1.05)
                actual_target_2 = snap_to_tick(entry_fill_price * 1.08)
            else:
                actual_stop_loss = snap_to_tick(entry_fill_price * (1.0 - self.stop_loss_pct))
                actual_target_1 = snap_to_tick(entry_fill_price * (1.0 + self.target_1_pct))
                actual_target_2 = snap_to_tick(entry_fill_price * (1.0 + self.target_2_pct))

            actual_trade_cost = round(entry_fill_price * fill_quantity, 2)
            actual_risk = round((entry_fill_price - actual_stop_loss) * fill_quantity, 2)

            notes_str = (
                f"RSI(2) Mean Reversion | RSI {cand.get('rsi2', 0.0):.1f} | 5-SMA ₹{cand.get('sma_5', 0.0):.2f}"
                if pos_strat == "RSI2_MEAN_REVERSION"
                else (
                    f"Sector Rotation ({cand.get('sector', cand_sector)}) | RS {cand.get('rs_alpha', 0.0):+0.1f}% | RVol {cand.get('rvol', 1.0)}x"
                    if pos_strat == "SECTOR_ROTATION"
                    else f"Stage 2 Breakout | ADX {cand['adx']} | RVol {cand['rvol']}x | RS {cand['rs_alpha']:+0.1f}%"
                )
            )

            pos_record = self.portfolio_mgr.add_position(
                symbol=symbol,
                entry_price=entry_fill_price,
                quantity=fill_quantity,
                stop_loss=actual_stop_loss,
                trail_ema=trail_ema,
                target_1=actual_target_1,
                target_2=actual_target_2,
                conviction_score=cand["conviction_score"],
                gtt_id=gtt_id,
                strategy=pos_strat,
                notes=notes_str,
            )
            new_entries.append(pos_record)

            available_slots -= 1
            available_budget = self.portfolio_mgr.get_available_budget()
            if cand_sector:
                sector_counts[cand_sector] = sector_counts.get(cand_sector, 0) + 1
            open_risk += actual_risk

            alert_msg = (
                f"🎯 *[NEW SWING TRADE EXECUTED — {self.mode}]*\n"
                f"• Symbol: `{symbol}` (CNC Delivery)\n"
                f"• Quantity: {fill_quantity} @ ₹{entry_fill_price:,.2f}\n"
                f"• Invested: ₹{actual_trade_cost:,.2f} (Dedicated Swing Capital)\n"
                f"• Initial SL: ₹{stop_loss:,.2f} (-{self.stop_loss_pct * 100:.1f}%)\n"
                f"• 50-Day EMA: ₹{trail_ema:,.2f}\n"
                f"• Target 1: ₹{target_1:,.2f} (+{self.target_1_pct * 100:.1f}%)\n"
                f"• Target 2: ₹{target_2:,.2f} (+{self.target_2_pct * 100:.1f}%)\n"
                f"• Conviction Score: *{cand['conviction_score']}/100*\n"
                f"• Remaining Swing Budget: ₹{available_budget:,.2f}"
            )
            send_telegram_alert(alert_msg)

        return new_entries

    def run_cycle(self, ignore_hours: bool = False) -> dict[str, Any]:
        """
        Executes a complete Swing / Long-Term Momentum trading cycle:
          1. Evaluates & manages existing open positions (exits & trailing stop updates)
          2. Screens watchlist for Stage 2 breakout momentum candidates
          3. Deploys available segregated capital into top qualified setups
        """
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        halted, halt_reason = is_trading_halted(self.mode)
        if halted or self.kill_switch_triggered:
            self.kill_switch_triggered = True
            reason_text = halt_reason or self.kill_reason or "Telegram /kill halt active"
            print(f"\n🛑 [SWING HALTED] All trading activities paused: {reason_text}")
            return {
                "timestamp": now_str,
                "mode": self.mode,
                "status": "halted",
                "reason": reason_text,
                "closed_trades": [],
                "candidates_found": 0,
                "new_entries": [],
                "deployed_capital": self.portfolio_mgr.get_deployed_capital(),
                "available_budget": self.portfolio_mgr.get_available_budget(),
            }

        print(f"\n{'#' * 75}")
        print(f"🚀 [SWING CYCLE STARTED] Mode: {self.mode} | Time: {now_str}")
        print(
            f"   Capital Budget: ₹{self.portfolio_mgr.capital_budget:,.2f} | Deployed: ₹{self.portfolio_mgr.get_deployed_capital():,.2f} | Available: ₹{self.portfolio_mgr.get_available_budget():,.2f}"
        )
        print(f"{'#' * 75}")

        is_open, open_reason = is_market_open()
        if not is_open and not ignore_hours:
            print(
                f"[Clock] Indian Stock Market is currently CLOSED ({open_reason}). Skipping swing cycle."
            )
            today_key = datetime.now(IST).date()
            if getattr(self, "_last_market_closed_log_date", None) != today_key:
                self._last_market_closed_log_date = today_key
                log_event(
                    f"MARKET_CLOSED | reason={open_reason}",
                    mode=self.mode,
                )
            return {
                "timestamp": now_str,
                "mode": self.mode,
                "status": "blocked",
                "reason": f"Market closed: {open_reason}",
                "closed_trades": [],
                "candidates_found": 0,
                "new_entries": [],
                "deployed_capital": self.portfolio_mgr.get_deployed_capital(),
                "available_budget": self.portfolio_mgr.get_available_budget(),
            }

        # 0. Reconcile exchange GTT stop-loss orders with portfolio state
        self.reconcile_gtts()

        # 1. Manage Active Positions
        closed_trades = self.manage_open_positions(ignore_hours=ignore_hours)

        # 2. Scan Watchlist
        candidates = self.scan_watchlist()

        # 3. Execute New Entries
        new_entries = self.execute_new_entries(candidates, ignore_hours=ignore_hours)

        # 4. Unified idle cash sweep into LIQUIDCASE (PAPER & LIVE parity)
        if self.liquid_cash.enabled:
            self.liquid_cash.reconcile_with_broker()
            self.liquid_cash.settle_pending_cash()
            self.liquid_cash.accrue_daily_yield()
            avail_after = self.portfolio_mgr.get_available_budget()
            if self.liquid_cash.current_value <= 0 and avail_after > 0:
                self.liquid_cash.park_idle_cash(avail_after)

        summary = {
            "timestamp": now_str,
            "mode": self.mode,
            "closed_trades": closed_trades,
            "candidates_found": len(candidates),
            "new_entries": new_entries,
            "deployed_capital": self.portfolio_mgr.get_deployed_capital(),
            "available_budget": self.portfolio_mgr.get_available_budget(),
        }

        print(f"\n{'=' * 75}")
        print("🏁 [SWING CYCLE FINISHED]")
        print(
            f"   Closed: {len(closed_trades)} | New Entries: {len(new_entries)} | Deployed: ₹{summary['deployed_capital']:,.2f} | Free: ₹{summary['available_budget']:,.2f}"
        )
        print(f"{'=' * 75}\n")
        return summary

    def send_status_reply(self) -> None:
        """Sends current swing portfolio summary to Telegram."""
        portfolio = self.portfolio_mgr.load_portfolio()
        deployed = self.portfolio_mgr.get_deployed_capital()
        avail = self.portfolio_mgr.get_available_budget()
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        halted, halt_reason = is_trading_halted(self.mode)
        state_label = (
            f"🛑 HALTED ({halt_reason or self.kill_reason or '/kill'})"
            if (halted or self.kill_switch_triggered)
            else "🟢 ACTIVE"
        )

        lines = [
            "💼 <b>[SWING STRATEGY STATUS]</b>",
            f"• <b>Time</b>: <code>{now_str}</code>",
            f"• <b>Agent State</b>: <code>{state_label}</code>",
            f"• <b>Mode</b>: <code>{self.mode}</code> (CNC Delivery)",
            f"• <b>Budget</b>: <code>₹{self.portfolio_mgr.capital_budget:,.2f}</code>",
            f"• <b>Deployed</b>: <code>₹{deployed:,.2f}</code>",
            f"• <b>Available</b>: <code>₹{avail:,.2f}</code>",
            f"• <b>Strategy Positions ({len(portfolio)}/{self.portfolio_mgr.max_positions})</b>:",
        ]
        if not portfolio:
            lines.append("  <i>No active swing strategy positions open.</i>")
        else:
            pos_lines, total_pnl, total_cost, has_live_pnl = format_open_positions_with_pnl(
                portfolio,
                order_manager=self.order_mgr,
                sl_keys=("current_stop_loss", "initial_stop_loss"),
            )
            if has_live_pnl and total_cost > 0:
                total_pct = (total_pnl / total_cost) * 100.0
                lines.append(
                    f"• <b>Open Unrealized P&amp;L</b>: <code>₹{total_pnl:+,.2f} ({total_pct:+.2f}%)</code>"
                )
            lines.extend(pos_lines)

        liquid_lines = self.liquid_cash.format_status_lines()
        if liquid_lines:
            lines.append("")
            lines.extend(liquid_lines)

        lines.append("\n<i>Send /help for available commands.</i>")

        send_telegram_alert("\n".join(lines))

    def _handle_telegram_command(self, cmd: str, notifier: Any) -> bool:
        """
        Handles a single incoming Telegram command.
        Returns True only if the loop must exit, False otherwise (/kill pauses persistently).
        Replies with an error notice on unrecognized commands/messages.
        """
        if self.auth_controller.handle_telegram_command(cmd, notifier):
            return False

        if handle_help_command(cmd, notifier):
            return False

        if handle_log_command(cmd, notifier):
            return False

        parts = cmd.strip().split()
        if not parts:
            return False
        clean_cmd = parts[0].lower().split("@", 1)[0]

        if clean_cmd in ("/kill", "kill", "/stop", "stop", "/halt", "halt"):
            reason = f"Telegram command:{cmd}"
            activate_trading_halt(self.mode, reason=reason)
            self.kill_switch_triggered = True
            self.kill_reason = reason
            log_event(f"HALT | reason={reason}", mode=self.mode)
            print(
                f"\n🛑 [Swing Agent] Received '{cmd}'. All trading activities halted persistently."
            )
            notifier.send_message(
                "🛑 <b>[TRADING HALTED]</b>\n"
                "• All trading activities are now <b>stopped persistently</b> (even across restarts).\n"
                "• Send <code>/resume</code> to resume trading.\n"
                "• <code>/portfolio</code>, <code>/log</code>, and <code>/status</code> remain active."
            )
            return False

        if clean_cmd in ("/resume", "resume", "/unhalt", "unhalt"):
            was_halted = clear_trading_halt(self.mode)
            self.kill_switch_triggered = False
            self.kill_reason = ""
            log_event(f"RESUME | reason=telegram_command:{cmd}", mode=self.mode)
            print("\n▶️ [Swing Agent] Trading halt cleared via Telegram. Resuming cycles.")
            status_note = (
                "Persistent halt cleared. Trading cycles will resume."
                if was_halted
                else "No persistent halt was active; trading cycles are active."
            )
            notifier.send_message(f"▶️ <b>[TRADING RESUMED]</b>\n• {status_note}")
            return False

        if clean_cmd in ("/portfolio", "portfolio"):
            send_live_portfolio_reply(
                self.order_mgr.kite, self.auth_controller, notifier, mode=self.mode
            )
            return False

        if clean_cmd in ("/status", "status"):
            self.send_status_reply()
            return False

        notifier.send_unrecognized_command_error(cmd)
        return False

    def run_continuous_loop(
        self,
        poll_interval_seconds: int = 60,
        ignore_hours: bool = False,
        max_cycles: int | None = None,
    ) -> None:
        """
        Runs the Swing Momentum Engine in a continuous automated loop:
          - Continually evaluates active swing positions (Stop-Loss, Target 1, Target 2, 50-EMA trail)
          - Periodically scans for Stage 2 breakout momentum setups when capital is free
          - Supervises exceptions with automatic Telegram alerts & graceful recovery
          - Listens for remote Telegram commands (/status, /portfolio, /login, /kill, /stop)
          - Sends once-per-day pre-market login reminder and pauses/resumes on TokenException
          - Automatically pauses outside market hours and resumes at 9:15 AM IST
        """
        install_crash_and_signal_handlers(mode=self.mode)
        commit_hash = get_git_commit()
        startup_msg = (
            f"STARTUP | commit={commit_hash} mode={self.mode} strategy={self.strategy_type} "
            f"watchlist={len(self.watchlist)} budget={self.portfolio_mgr.capital_budget:.2f} "
            f"max_pos={self.portfolio_mgr.max_positions} max_alloc={self.portfolio_mgr.max_allocation_per_stock:.2f} "
            f"sl={self.stop_loss_pct:.3f} t1={self.target_1_pct:.3f} t2={self.target_2_pct:.3f} "
            f"min_adx={self.min_adx:.1f} min_rvol={self.min_rvol:.2f} argv={' '.join(sys.argv)}"
        )
        log_event(startup_msg, mode=self.mode)
        try:
            reg = MarketRegimeDetector(
                benchmark_symbol=config.BENCHMARK_INDEX, mode=self.mode
            ).detect_regime(timeframe="1d")
            log_event(
                f"REGIME | regime={reg.get('regime')} allow_longs={reg.get('allow_longs')} "
                f"nifty_close={reg.get('price', reg.get('benchmark_close', reg.get('close', 'N/A')))} "
                f"nifty_sma200={reg.get('sma200', reg.get('benchmark_sma200', reg.get('sma_200', 'N/A')))} "
                f"reason={reg.get('reason', '')}",
                mode=self.mode,
            )
        except Exception as reg_err:
            log_event(
                f"DATA_ERROR | symbol=NIFTY50 detail=startup_regime_failed:{reg_err}",
                level=logging.WARNING,
                mode=self.mode,
            )

        notifier = get_telegram_notifier()
        notifier.flush_updates()
        print("\n" + "=" * 80)
        print("🚀 STARTING SWING MOMENTUM AGENT IN CONTINUOUS MODE")
        print(f"   Mode: {self.mode} (CNC Delivery) | Poll Interval: {poll_interval_seconds}s")
        print(
            f"   Capital Budget: ₹{self.portfolio_mgr.capital_budget:,.2f} | Max Concurrent Slots: {self.portfolio_mgr.max_positions}"
        )
        print(
            "   Telegram Remote Controls Active: Send /status, /portfolio, /log, /login, /kill, /resume, or /help."
        )
        print("   Press Ctrl+C to stop.")
        print("=" * 80 + "\n")

        consecutive_errors = 0
        cycles_run = 0
        last_heartbeat_ts = time.time()
        last_scan_hhmm = datetime.now(IST).strftime("%H:%M")
        halted_notice_printed = False

        try:
            while True:
                cycle_start = datetime.now(IST)
                self.auth_controller.check_premarket_reminder(notifier)
                self.auth_controller.poll_callback(notifier)

                halted, halt_reason = is_trading_halted(self.mode)
                if halted or self.kill_switch_triggered:
                    self.kill_switch_triggered = True
                    if not halted_notice_printed:
                        print(
                            f"🛑 [Swing Agent] Trading HALTED ({halt_reason or self.kill_reason}). "
                            "Send Telegram /resume to resume trading."
                        )
                        halted_notice_printed = True
                elif self.auth_controller.awaiting_auth:
                    print(
                        "[Auth] Waiting for Telegram /login <url_or_token> to resume swing cycles..."
                    )
                else:
                    halted_notice_printed = False
                    try:
                        self.run_cycle(ignore_hours=ignore_hours)
                        last_scan_hhmm = datetime.now(IST).strftime("%H:%M")
                        consecutive_errors = 0
                    except Exception as e:
                        if is_token_exception(e):
                            log_event(
                                f"AUTH_REQUIRED | reason=TokenException detail={e}",
                                level=logging.WARNING,
                                mode=self.mode,
                            )
                            print(f"\n🔐 [SWING AUTH] Zerodha token expired/rejected: {e}")
                            self.auth_controller.handle_token_exception(notifier, detail=str(e))
                        else:
                            consecutive_errors += 1
                            err_msg = (
                                f"⚠️ [Swing Supervisor Alert] Exception in swing cycle ({consecutive_errors}/3):\n"
                                f"{e}"
                            )
                            log_event(
                                f"DATA_ERROR | symbol=CYCLE detail={e}",
                                level=logging.ERROR,
                                mode=self.mode,
                            )
                            print(
                                f"\n🚨 [SWING SUPERVISOR] Cycle exception ({consecutive_errors}/3): {e}"
                            )
                            send_telegram_alert(err_msg)
                            if consecutive_errors >= 3:
                                log_event(
                                    "SHUTDOWN | reason=consecutive_errors_fatal",
                                    level=logging.CRITICAL,
                                    mode=self.mode,
                                )
                                send_telegram_alert(
                                    "🛑 [Swing Agent] Loop halted after 3 consecutive cycle exceptions."
                                )
                                print(
                                    "🔥 [SWING SUPERVISOR FATAL] 3 consecutive cycle exceptions encountered! Halting swing loop."
                                )
                                return

                # Heartbeat every 5 minutes during market hours
                now_ts = time.time()
                if now_ts - last_heartbeat_ts >= 300:
                    market_ok, _ = is_market_open()
                    if market_ok or ignore_hours:
                        open_n = len(self.portfolio_mgr.load_portfolio())
                        log_event(
                            f"HEARTBEAT | alive, last scan at {last_scan_hhmm}, open positions {open_n}",
                            mode=self.mode,
                        )
                        last_heartbeat_ts = now_ts

                cycles_run += 1
                if max_cycles is not None and cycles_run >= max_cycles:
                    log_event("SHUTDOWN | reason=max_cycles_completed", mode=self.mode)
                    send_telegram_alert(
                        f"🛑 [Swing Agent] Loop finished normally after {cycles_run} cycle(s) ({self.mode})."
                    )
                    break

                # Fixed-rate cadence anchored to cycle start (no drift), with the inter-cycle
                # Telegram command listener every 2 seconds. Swing uses daily bars, so there is
                # no intraday bar-close wake-up.
                wait_sec = seconds_until_next_cycle(
                    cycle_start, datetime.now(IST), poll_interval_seconds, None
                )
                for _ in wait_slices(max(wait_sec, 1.0)):
                    self.auth_controller.check_premarket_reminder(notifier)
                    self.auth_controller.poll_callback(notifier)
                    cmds = notifier.poll_commands()
                    for cmd in cmds:
                        if self._handle_telegram_command(cmd, notifier):
                            return

        except KeyboardInterrupt:
            log_event("SHUTDOWN | reason=KeyboardInterrupt", mode=self.mode)
            print("\n[Swing Agent] Stopped by user (Ctrl+C).")
        except Exception as fatal_err:
            log_event(
                f"SHUTDOWN | reason=fatal_exception:{fatal_err}",
                level=logging.CRITICAL,
                mode=self.mode,
            )
            send_telegram_alert(f"🚨 [Swing Agent] Loop exited with fatal error: {fatal_err}")
            raise
        finally:
            self.auth_controller.stop_callback_listener()
