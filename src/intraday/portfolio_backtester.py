"""
Deterministic Shared-Capital Intraday Portfolio Backtester.

Replays the exact deterministic decision and risk pipeline used by the live TradingAgent:
  - Shared capital & unified buying power across entire watchlist
  - Chronological bar-by-bar multi-symbol event timeline
  - Live pre-trade gate parity: VWAP, ADX, RVol, 15m turnover, NIFTY macro regime, VIX governor,
    corporate action blackouts/gaps, sector concentration caps, conglomerate cluster limits
  - Multi-Factor Conviction Ranking Engine & Conviction-scaled ATR sizing
  - Full statutory Indian equity cash charges (Brokerage, STT, Exchange fees, GST with SEBI, Stamp)
  - Realistic execution: ₹0.05 NSE tick snapping, configurable slippage, conservative gap-through SL,
    liquidity volume capping & partial fill modeling
  - Daily loss kill-switch with immediate square-off & daily order limits
  - Out-of-sample train/test walk-forward evaluation (no "best strategy per stock" selection bias)
  - Structured output persistence (orders, rejections with exact veto reasons, equity curve, daily P&L)
"""

from dataclasses import asdict, dataclass
from datetime import date, datetime
from datetime import time as dtime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytz

from src.common import config
from src.common.data_loader import check_unexplained_corporate_action_gap
from src.common.events import get_conglomerate_group, is_corporate_action_blackout
from src.common.indicators import (
    calculate_adx,
    calculate_atr,
    calculate_bollinger_bands,
    calculate_indian_market_charges,
    calculate_vwap,
)
from src.common.order_manager import snap_to_tick
from src.intraday.base_strategy import BaseStrategy

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "backtest"


@dataclass
class TradeRecord:
    symbol: str
    entry_date: Any
    exit_date: Any
    entry_price: float
    exit_price: float
    quantity: int
    gross_pnl: float
    charges: float
    net_pnl: float
    return_pct: float
    reason: str
    strategy: str
    conviction_score: float = 0.0
    planned_risk: float = 0.0
    r_multiple: float = 0.0
    slippage_paid: float = 0.0
    sector: str = ""
    conglomerate: str | None = None
    vix_at_entry: float = 0.0
    nifty_regime_at_entry: str = "NEUTRAL"

    @property
    def pnl(self) -> float:
        return self.net_pnl


@dataclass
class RejectionRecord:
    timestamp: Any
    symbol: str
    strategy: str
    reason: str
    score: float
    price: float


@dataclass
class ActivePosition:
    symbol: str
    entry_date: Any
    entry_price: float
    quantity: int
    stop_loss: float
    target: float
    planned_risk: float
    current_atr: float
    peak_price: float
    bars_held: int
    strategy: str
    conviction_score: float
    sector: str
    conglomerate: str | None
    vix_at_entry: float
    nifty_regime_at_entry: str
    target_1: float = 0.0
    initial_quantity: int = 0
    partial_taken: bool = False
    breakeven_locked: bool = False


class PortfolioBacktester:
    """
    Chronological Shared-Capital Intraday Portfolio Backtester.
    Replays the identical deterministic risk and execution gateway as the live TradingAgent.
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        initial_capital: float = 100_000.0,
        daily_budget: float = 100_000.0,
        max_open_positions: int = 1,
        max_daily_trades: int = 1,
        mis_leverage_multiplier: float = 2.0,
        max_risk_per_trade: float = 600.0,
        max_daily_loss: float = 2000.0,
        max_daily_orders: int = 30,
        max_sector_allocation: int = 2,
        slippage_pct: float = 0.0005,  # 5 bps
        atr_sl_multiplier: float = 1.2,
        atr_tp_multiplier: float = 2.0,
        use_trailing_sl: bool = True,
        use_time_stop: bool = True,
        use_closed_candles: bool = True,
        use_vwap_filter: bool = True,
        use_adx_filter: bool = True,
        adx_threshold: float = 22.0,
        use_volume_filter: bool = True,
        volume_multiplier: float = 1.25,
        use_market_regime: bool = True,
        use_vix_governor: bool = True,
        vix_threshold: float = 22.0,
        min_conviction_score: float = 70.0,
        use_friction_gate: bool = True,
        max_bar_volume_pct: float = 0.02,  # Max 2% of 15m candle volume per order
        min_turnover_15m: float = 500_000.0,  # ₹5 Lakhs min 15m volume turnover
        entry_start_time: dtime = dtime(9, 45),
        entry_end_time: dtime = dtime(14, 15),
        midday_start_time: dtime = dtime(11, 30),
        midday_end_time: dtime = dtime(13, 15),
        square_off_time: dtime = dtime(15, 15),
        cooldown_minutes: int = 30,
        sector_blacklist: list[str] | None = None,
        sector_whitelist: list[str] | None = None,
        use_partial_profit: bool = True,
        partial_tp_ratio: float = 0.50,
        atr_partial_tp_multiplier: float = 1.0,
        use_breakeven_lock: bool = True,
        breakeven_trigger_atr: float = 0.8,
        breakeven_buffer_pct: float = 0.001,
        use_volatility_adjusted_targets: bool = True,
        volatility_target_band_cap: bool = True,
        time_of_day_target_decay: bool = True,
    ):
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.daily_budget = daily_budget
        self.max_open_positions = max_open_positions
        self.max_daily_trades = max_daily_trades
        self.mis_leverage_multiplier = mis_leverage_multiplier
        self.max_risk_per_trade = max_risk_per_trade
        self.max_daily_loss = max_daily_loss
        self.max_daily_orders = max_daily_orders
        self.max_sector_allocation = max_sector_allocation
        self.slippage_pct = slippage_pct
        self.atr_sl_multiplier = atr_sl_multiplier
        self.atr_tp_multiplier = atr_tp_multiplier
        self.use_trailing_sl = use_trailing_sl
        self.use_time_stop = use_time_stop
        self.use_closed_candles = use_closed_candles
        self.use_vwap_filter = use_vwap_filter
        self.use_adx_filter = use_adx_filter
        self.adx_threshold = adx_threshold
        self.use_volume_filter = use_volume_filter
        self.volume_multiplier = volume_multiplier
        self.use_market_regime = use_market_regime
        self.use_vix_governor = use_vix_governor
        self.vix_threshold = vix_threshold
        self.min_conviction_score = min_conviction_score
        self.use_friction_gate = use_friction_gate
        self.max_bar_volume_pct = max_bar_volume_pct
        self.min_turnover_15m = min_turnover_15m
        self.entry_start_time = entry_start_time
        self.entry_end_time = entry_end_time
        self.midday_start_time = midday_start_time
        self.midday_end_time = midday_end_time
        self.square_off_time = square_off_time
        self.cooldown_minutes = cooldown_minutes
        self.sector_blacklist = (
            sector_blacklist if sector_blacklist is not None else list(config.SECTOR_BLACKLIST)
        )
        self.sector_whitelist = (
            sector_whitelist if sector_whitelist is not None else list(config.SECTOR_WHITELIST)
        )
        self.use_partial_profit = use_partial_profit
        self.partial_tp_ratio = partial_tp_ratio
        self.atr_partial_tp_multiplier = atr_partial_tp_multiplier
        self.use_breakeven_lock = use_breakeven_lock
        self.breakeven_trigger_atr = breakeven_trigger_atr
        self.breakeven_buffer_pct = breakeven_buffer_pct
        self.use_volatility_adjusted_targets = use_volatility_adjusted_targets
        self.volatility_target_band_cap = volatility_target_band_cap
        self.time_of_day_target_decay = time_of_day_target_decay
        self.stock_sectors = config.load_watchlist_sectors()

    def _prepare_symbol_dataframe(
        self, symbol: str, df: pd.DataFrame, benchmark_df: pd.DataFrame | None = None
    ) -> pd.DataFrame:
        """Precomputes strategy signals, ATR, VWAP, ADX, RVol, and RS for a symbol."""
        data = self.strategy.generate_signals(df)
        data["atr"] = calculate_atr(data, period=14)
        data["vwap"] = calculate_vwap(data)
        data["adx"] = calculate_adx(data, period=14)
        upper_bb, mid_bb, lower_bb = calculate_bollinger_bands(data, period=20, num_std=2.0)
        data["upper_bb"] = upper_bb
        data["mid_bb"] = mid_bb
        data["lower_bb"] = lower_bb

        # Precompute RVol (20-period rolling volume mean)
        if "Volume" in data.columns:
            rolling_vol = data["Volume"].rolling(window=20, min_periods=5).mean().shift(1)
            data["rvol"] = (data["Volume"] / rolling_vol.replace(0, np.nan)).fillna(1.0)
            data["turnover_15m"] = data["Volume"] * data["Close"]
        else:
            data["rvol"] = 1.0
            data["turnover_15m"] = 0.0

        # Relative Strength vs Benchmark
        if benchmark_df is not None and not benchmark_df.empty:
            aligned_b = benchmark_df["Close"].reindex(data.index, method="ffill")
            stock_ret_10 = data["Close"].pct_change(10) * 100.0
            bench_ret_10 = aligned_b.pct_change(10) * 100.0
            data["relative_strength"] = (stock_ret_10 - bench_ret_10).fillna(0.0)
        else:
            data["relative_strength"] = 0.0

        return data

    def _calculate_conviction_score(
        self,
        buy_votes: int,
        rs: float,
        above_vwap: bool,
        adx: float,
        rvol: float,
        rsi: float | None = None,
        news_sentiment: str = "NEUTRAL",
    ) -> float:
        """Calculates multi-factor conviction score (0 to 100) matching live agent."""
        score = 0.0
        # 1. Consensus Agreement (up to 25 pts)
        if buy_votes >= 3:
            score += 25.0
        elif buy_votes == 2:
            score += 20.0
        else:
            score += 8.0

        # 2. Relative Strength vs Benchmark (up to 20 pts)
        if rs >= 1.0:
            score += 20.0
        elif rs > 0.0:
            score += 14.0
        else:
            score += 0.0

        # 3. Institutional VWAP Support (15 pts)
        if above_vwap:
            score += 15.0

        # 4. ADX Trend Strength (up to 15 pts)
        if adx >= 25.0:
            score += 15.0
        elif adx >= 22.0:
            score += 10.0
        else:
            score += 0.0

        # 5. Relative Volume Confirmation (up to 10 pts)
        if rvol >= 1.5:
            score += 10.0
        elif rvol >= 1.25:
            score += 7.0
        elif rvol >= 1.0:
            score += 4.0
        else:
            score += 0.0

        # 6. News Sentiment (up to 10 pts)
        nw = news_sentiment.upper().strip()
        if nw == "BULLISH":
            score += 10.0
        elif nw == "NEUTRAL":
            score += 5.0
        else:
            score += 0.0

        # 7. RSI Momentum Runway (up to 5 pts)
        if rsi is not None and not np.isnan(rsi):
            if 40.0 <= rsi <= 60.0:
                score += 5.0
            elif rsi < 40.0 or (60.0 < rsi <= 68.0):
                score += 2.0

        return round(score, 1)

    def run(
        self,
        watchlist_dfs: dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame | None = None,
        vix_df: pd.DataFrame | None = None,
    ) -> dict[str, Any]:
        """
        Runs the chronological multi-symbol shared-capital backtest across the entire watchlist.
        """
        # 1. Precompute indicators on all symbol dataframes
        prepared_dfs: dict[str, pd.DataFrame] = {}
        for sym, df in watchlist_dfs.items():
            if df is not None and len(df) >= 3:
                prepared_dfs[sym] = self._prepare_symbol_dataframe(sym, df, benchmark_df)

        if not prepared_dfs:
            raise ValueError("No valid symbol DataFrames provided for portfolio simulation.")

        # 2. Build benchmark regime map by bar timestamp
        nifty_regime_map: dict[Any, dict[str, Any]] = {}
        if benchmark_df is not None and len(benchmark_df) >= 25:
            b_close = benchmark_df["Close"]
            ema9 = b_close.ewm(span=9, adjust=False).mean()
            ema21 = b_close.ewm(span=21, adjust=False).mean()
            for idx in benchmark_df.index:
                c = float(b_close.loc[idx])
                e9 = float(ema9.loc[idx])
                e21 = float(ema21.loc[idx])
                # Daily opening gap
                gap_down = False
                if c >= e9 >= e21:
                    regime = "BULLISH"
                    allow = True
                elif c <= e9 <= e21:
                    regime = "BEARISH"
                    allow = False
                else:
                    regime = "NEUTRAL"
                    allow = True
                nifty_regime_map[idx] = {
                    "regime": regime,
                    "allow_longs": allow and not gap_down,
                    "price": c,
                }

        # 3. Build VIX map by timestamp
        vix_map: dict[Any, float] = {}
        if vix_df is not None and not vix_df.empty:
            for idx in vix_df.index:
                vix_map[idx] = float(vix_df["Close"].loc[idx])

        # 4. Construct unified chronological event timeline
        timeline_set: set[Any] = set()
        for df in prepared_dfs.values():
            timeline_set.update(df.index)
        timeline = sorted(list(timeline_set))

        # Portfolio state variables
        capital = float(self.initial_capital)
        active_positions: dict[str, ActivePosition] = {}
        trades: list[TradeRecord] = []
        rejections: list[RejectionRecord] = []
        equity_curve: list[dict[str, Any]] = []
        cooldown_tracker: dict[str, datetime] = {}

        current_sim_date: date | None = None
        daily_realized_pnl = 0.0
        daily_orders_count = 0
        daily_trades_count = 0
        kill_switch_active = False

        daily_records: list[dict[str, Any]] = []

        # 5. Step chronologically through every 15-minute bar
        for t_idx, current_dt in enumerate(timeline):
            bar_time = current_dt.time() if hasattr(current_dt, "time") else dtime(12, 0)
            bar_date = current_dt.date() if hasattr(current_dt, "date") else None

            # A. Daily Date Rollover Check
            if bar_date is not None and bar_date != current_sim_date:
                if current_sim_date is not None:
                    daily_records.append(
                        {
                            "date": str(current_sim_date),
                            "net_pnl": round(daily_realized_pnl, 2),
                            "ending_equity": round(capital, 2),
                            "orders_count": daily_orders_count,
                            "kill_switch_triggered": kill_switch_active,
                        }
                    )
                current_sim_date = bar_date
                daily_realized_pnl = 0.0
                daily_orders_count = 0
                daily_trades_count = 0
                kill_switch_active = False

            # B. Macro Benchmark Regime and VIX at this bar
            regime_info = nifty_regime_map.get(
                current_dt, {"regime": "NEUTRAL", "allow_longs": True, "price": 0.0}
            )
            vix_val = vix_map.get(current_dt, 16.0)
            allow_macro_longs = regime_info["allow_longs"]

            # VIX Defensive Budget Governor
            effective_daily_budget = self.daily_budget
            if self.use_vix_governor and vix_val > self.vix_threshold:
                effective_daily_budget = self.daily_budget * 0.50

            # C. 15:15 IST Mandatory Intraday MIS Auto Square-Off
            is_square_off_bar = bar_time >= self.square_off_time
            if is_square_off_bar and active_positions:
                for sym, pos in list(active_positions.items()):
                    if current_dt in prepared_dfs[sym].index:
                        c_bar = prepared_dfs[sym].loc[current_dt]
                        close_p = float(c_bar["Close"])
                    else:
                        close_p = pos.entry_price

                    exit_p = snap_to_tick(close_p * (1.0 - self.slippage_pct))
                    charges = calculate_indian_market_charges(
                        pos.entry_price, exit_p, pos.quantity
                    )["total_charges"]
                    gross_pnl = (exit_p - pos.entry_price) * pos.quantity
                    net_pnl = gross_pnl - charges
                    ret_pct = ((exit_p - pos.entry_price) / pos.entry_price) * 100.0
                    r_mult = round(net_pnl / pos.planned_risk, 2) if pos.planned_risk > 0 else 0.0

                    capital += net_pnl
                    daily_realized_pnl += net_pnl
                    trades.append(
                        TradeRecord(
                            symbol=sym,
                            entry_date=pos.entry_date,
                            exit_date=current_dt,
                            entry_price=round(pos.entry_price, 2),
                            exit_price=round(exit_p, 2),
                            quantity=pos.quantity,
                            gross_pnl=round(gross_pnl, 2),
                            charges=round(charges, 2),
                            net_pnl=round(net_pnl, 2),
                            return_pct=round(ret_pct, 2),
                            reason="15:15 PM Intraday MIS Square-Off",
                            strategy=pos.strategy,
                            conviction_score=pos.conviction_score,
                            planned_risk=round(pos.planned_risk, 2),
                            r_multiple=r_mult,
                            slippage_paid=round(
                                (pos.entry_price + exit_p) * pos.quantity * self.slippage_pct, 2
                            ),
                            sector=pos.sector,
                            conglomerate=pos.conglomerate,
                            vix_at_entry=pos.vix_at_entry,
                            nifty_regime_at_entry=pos.nifty_regime_at_entry,
                        )
                    )
                    del active_positions[sym]
                continue

            # D. Dynamic Daily Loss Kill-Switch Evaluation (Realized + Unrealized MTM)
            unrealized_mtm = 0.0
            for sym, pos in active_positions.items():
                if current_dt in prepared_dfs[sym].index:
                    cur_p = float(prepared_dfs[sym].loc[current_dt]["Close"])
                else:
                    cur_p = pos.stop_loss
                unrealized_mtm += (cur_p - pos.entry_price) * pos.quantity

            total_day_pnl = daily_realized_pnl + unrealized_mtm
            if not kill_switch_active and total_day_pnl <= -self.max_daily_loss:
                kill_switch_active = True
                # Immediate square-off of all active positions
                for sym, pos in list(active_positions.items()):
                    if current_dt in prepared_dfs[sym].index:
                        c_bar = prepared_dfs[sym].loc[current_dt]
                        close_p = float(c_bar["Close"])
                    else:
                        close_p = pos.stop_loss

                    exit_p = snap_to_tick(close_p * (1.0 - self.slippage_pct))
                    charges = calculate_indian_market_charges(
                        pos.entry_price, exit_p, pos.quantity
                    )["total_charges"]
                    gross_pnl = (exit_p - pos.entry_price) * pos.quantity
                    net_pnl = gross_pnl - charges
                    ret_pct = ((exit_p - pos.entry_price) / pos.entry_price) * 100.0
                    r_mult = round(net_pnl / pos.planned_risk, 2) if pos.planned_risk > 0 else 0.0

                    capital += net_pnl
                    daily_realized_pnl += net_pnl
                    trades.append(
                        TradeRecord(
                            symbol=sym,
                            entry_date=pos.entry_date,
                            exit_date=current_dt,
                            entry_price=round(pos.entry_price, 2),
                            exit_price=round(exit_p, 2),
                            quantity=pos.quantity,
                            gross_pnl=round(gross_pnl, 2),
                            charges=round(charges, 2),
                            net_pnl=round(net_pnl, 2),
                            return_pct=round(ret_pct, 2),
                            reason="Daily Loss Limit Breached (Kill-Switch)",
                            strategy=pos.strategy,
                            conviction_score=pos.conviction_score,
                            planned_risk=round(pos.planned_risk, 2),
                            r_multiple=r_mult,
                            slippage_paid=round(
                                (pos.entry_price + exit_p) * pos.quantity * self.slippage_pct, 2
                            ),
                            sector=pos.sector,
                            conglomerate=pos.conglomerate,
                            vix_at_entry=pos.vix_at_entry,
                            nifty_regime_at_entry=pos.nifty_regime_at_entry,
                        )
                    )
                    del active_positions[sym]
                continue

            # E. Phase 1: Position Management & Exits
            for sym, pos in list(active_positions.items()):
                if current_dt not in prepared_dfs[sym].index:
                    continue

                bar = prepared_dfs[sym].loc[current_dt]
                h_p = float(bar["High"])
                l_p = float(bar["Low"])
                c_p = float(bar["Close"])
                o_p = float(bar["Open"])

                # Update peak price for trailing stop & breakeven evaluation
                pos.peak_price = max(pos.peak_price, h_p)

                # Dynamic Breakeven Lock (+0.1% buffer once profit reaches breakeven_trigger_atr)
                profit_in_atr = (
                    (pos.peak_price - pos.entry_price) / pos.current_atr
                    if pos.current_atr > 0
                    else 0.0
                )
                if (
                    self.use_breakeven_lock
                    and not pos.breakeven_locked
                    and profit_in_atr >= self.breakeven_trigger_atr
                ):
                    be_sl = snap_to_tick(pos.entry_price * (1.0 + self.breakeven_buffer_pct))
                    if be_sl > pos.stop_loss:
                        pos.stop_loss = be_sl
                        pos.breakeven_locked = True

                # Partial Profit Taking at Target 1 (50% scale out)
                if (
                    self.use_partial_profit
                    and not pos.partial_taken
                    and pos.target_1 > 0
                    and h_p >= pos.target_1
                ):
                    part_qty = max(1, int(pos.quantity * self.partial_tp_ratio))
                    if part_qty < pos.quantity:
                        exit_price_part = snap_to_tick(pos.target_1 * (1.0 - self.slippage_pct))
                        charges = calculate_indian_market_charges(
                            pos.entry_price, exit_price_part, part_qty
                        )["total_charges"]
                        gross_pnl = (exit_price_part - pos.entry_price) * part_qty
                        net_pnl = gross_pnl - charges
                        ret_pct = ((exit_price_part - pos.entry_price) / pos.entry_price) * 100.0
                        alloc_risk = (
                            pos.planned_risk * (part_qty / pos.initial_quantity)
                            if pos.initial_quantity > 0
                            else pos.planned_risk
                        )
                        r_mult = round(net_pnl / alloc_risk, 2) if alloc_risk > 0 else 0.0

                        capital += net_pnl
                        daily_realized_pnl += net_pnl
                        trades.append(
                            TradeRecord(
                                symbol=sym,
                                entry_date=pos.entry_date,
                                exit_date=current_dt,
                                entry_price=round(pos.entry_price, 2),
                                exit_price=round(exit_price_part, 2),
                                quantity=part_qty,
                                gross_pnl=round(gross_pnl, 2),
                                charges=round(charges, 2),
                                net_pnl=round(net_pnl, 2),
                                return_pct=round(ret_pct, 2),
                                reason="Target 1 Hit (Partial 50% Profit)",
                                strategy=pos.strategy,
                                conviction_score=pos.conviction_score,
                                planned_risk=round(alloc_risk, 2),
                                r_multiple=r_mult,
                                slippage_paid=round(
                                    (pos.entry_price + exit_price_part)
                                    * part_qty
                                    * self.slippage_pct,
                                    2,
                                ),
                                sector=pos.sector,
                                conglomerate=pos.conglomerate,
                                vix_at_entry=pos.vix_at_entry,
                                nifty_regime_at_entry=pos.nifty_regime_at_entry,
                            )
                        )
                        pos.quantity -= part_qty
                        pos.partial_taken = True
                        be_sl = snap_to_tick(pos.entry_price * (1.0 + self.breakeven_buffer_pct))
                        pos.stop_loss = max(pos.stop_loss, be_sl)
                        pos.breakeven_locked = True

                # Check previous closed candle signal for strategy exit
                sym_df = prepared_dfs[sym]
                row_loc = sym_df.index.get_loc(current_dt)
                prev_sig = int(sym_df["signal"].iloc[row_loc - 1]) if row_loc >= 1 else 0

                exit_triggered = False
                exit_price = 0.0
                exit_reason = ""

                # Priority A: Strategy Bearish Exit Signal from previous bar (i-1)
                if self.use_closed_candles and prev_sig == -1:
                    exit_triggered = True
                    exit_reason = "Strategy Exit Signal (Bearish)"
                    exit_price = snap_to_tick(o_p * (1.0 - self.slippage_pct))

                # Priority B: Stop Loss Hit (conservative gap-through modeling)
                elif l_p <= pos.stop_loss:
                    exit_triggered = True
                    exit_reason = "Breakeven Stop Hit" if pos.breakeven_locked else "Stop Loss Hit"
                    fill_base = min(o_p, pos.stop_loss)
                    exit_price = snap_to_tick(fill_base * (1.0 - self.slippage_pct))

                # Priority C: Target 2 Hit (Final Target)
                elif h_p >= pos.target:
                    exit_triggered = True
                    exit_reason = (
                        "Target 2 Hit (Profit Runner)"
                        if pos.partial_taken
                        else "Target Hit (Profit)"
                    )
                    exit_price = snap_to_tick(pos.target * (1.0 - self.slippage_pct))

                # Priority D: Time Stop (6 bars / 90 mins stagnation)
                elif (
                    self.use_time_stop
                    and pos.bars_held >= 6
                    and (pos.peak_price - pos.entry_price) < (0.4 * pos.current_atr)
                ):
                    exit_triggered = True
                    exit_reason = "Time Stop (Stagnation: 90m without +0.4x ATR)"
                    exit_price = snap_to_tick(c_p * (1.0 - self.slippage_pct))

                if exit_triggered:
                    charges = calculate_indian_market_charges(
                        pos.entry_price, exit_price, pos.quantity
                    )["total_charges"]
                    gross_pnl = (exit_price - pos.entry_price) * pos.quantity
                    net_pnl = gross_pnl - charges
                    ret_pct = ((exit_price - pos.entry_price) / pos.entry_price) * 100.0
                    alloc_risk = (
                        pos.planned_risk * (pos.quantity / pos.initial_quantity)
                        if pos.initial_quantity > 0
                        else pos.planned_risk
                    )
                    r_mult = round(net_pnl / alloc_risk, 2) if alloc_risk > 0 else 0.0

                    capital += net_pnl
                    daily_realized_pnl += net_pnl
                    cooldown_tracker[sym] = current_dt

                    trades.append(
                        TradeRecord(
                            symbol=sym,
                            entry_date=pos.entry_date,
                            exit_date=current_dt,
                            entry_price=round(pos.entry_price, 2),
                            exit_price=round(exit_price, 2),
                            quantity=pos.quantity,
                            gross_pnl=round(gross_pnl, 2),
                            charges=round(charges, 2),
                            net_pnl=round(net_pnl, 2),
                            return_pct=round(ret_pct, 2),
                            reason=exit_reason,
                            strategy=pos.strategy,
                            conviction_score=pos.conviction_score,
                            planned_risk=round(alloc_risk, 2),
                            r_multiple=r_mult,
                            slippage_paid=round(
                                (pos.entry_price + exit_price) * pos.quantity * self.slippage_pct,
                                2,
                            ),
                            sector=pos.sector,
                            conglomerate=pos.conglomerate,
                            vix_at_entry=pos.vix_at_entry,
                            nifty_regime_at_entry=pos.nifty_regime_at_entry,
                        )
                    )
                    del active_positions[sym]
                else:
                    # Update active position peak price and trailing stop for next bar
                    pos.bars_held += 1
                    if self.use_trailing_sl and profit_in_atr >= 1.0:
                        trailed_sl = max(
                            pos.entry_price, snap_to_tick(pos.peak_price - (1.0 * pos.current_atr))
                        )
                        if trailed_sl > pos.stop_loss:
                            pos.stop_loss = trailed_sl

            # F. Phase 2: Candidate Evaluation and New Entries
            within_entry_window = self.entry_start_time <= bar_time <= self.entry_end_time
            in_midday_blackout = self.midday_start_time <= bar_time <= self.midday_end_time

            if within_entry_window and not in_midday_blackout and not kill_switch_active:
                available_slots = self.max_open_positions - len(active_positions)

                # Current sector counts and conglomerate exposures
                current_sector_counts: dict[str, int] = {}
                active_conglomerates: set[str] = set()
                for p in active_positions.values():
                    current_sector_counts[p.sector] = current_sector_counts.get(p.sector, 0) + 1
                    if p.conglomerate:
                        active_conglomerates.add(p.conglomerate)

                # Evaluate all symbols triggering buy signals at bar i-1
                candidates: list[dict[str, Any]] = []

                for sym, df_s in prepared_dfs.items():
                    if current_dt not in df_s.index:
                        continue

                    r_idx = df_s.index.get_loc(current_dt)
                    if r_idx < 1:
                        continue

                    sig_row = df_s.iloc[r_idx - 1]
                    trigger_signal = int(sig_row["signal"])
                    if trigger_signal != 1:
                        continue

                    # Current forming bar at index r_idx
                    curr_bar = df_s.iloc[r_idx]
                    o_price = float(curr_bar["Open"])

                    # Rejection checks:
                    # 1. Already holding
                    if sym in active_positions:
                        rejections.append(
                            RejectionRecord(
                                current_dt, sym, self.strategy.name, "ALREADY_HOLDING", 0.0, o_price
                            )
                        )
                        continue

                    # 2. Cooldown check
                    if sym in cooldown_tracker:
                        mins_elapsed = (current_dt - cooldown_tracker[sym]).total_seconds() / 60.0
                        if mins_elapsed < self.cooldown_minutes:
                            rejections.append(
                                RejectionRecord(
                                    current_dt,
                                    sym,
                                    self.strategy.name,
                                    f"COOLDOWN_VETO ({int(self.cooldown_minutes - mins_elapsed)}m remaining)",
                                    0.0,
                                    o_price,
                                )
                            )
                            continue

                    # 3. Macro Market Regime Check
                    if self.use_market_regime and not allow_macro_longs:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"MACRO_REGIME_BEARISH ({regime_info['regime']})",
                                0.0,
                                o_price,
                            )
                        )
                        continue

                    # 4. Institutional VWAP Gate (Fail-closed)
                    c_prev = float(sig_row["Close"])
                    vwap_prev = float(sig_row["vwap"])
                    above_vwap = c_prev >= vwap_prev
                    if self.use_vwap_filter and not above_vwap:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"VWAP_VETO (Close ₹{c_prev:.2f} < VWAP ₹{vwap_prev:.2f})",
                                0.0,
                                o_price,
                            )
                        )
                        continue

                    # 5. Trend Strength Gate (ADX Filter)
                    adx_val = float(sig_row["adx"])
                    if self.use_adx_filter and adx_val < self.adx_threshold:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"ADX_CHOP_VETO (ADX {adx_val:.1f} < {self.adx_threshold})",
                                0.0,
                                o_price,
                            )
                        )
                        continue

                    # 6. Institutional Volume Gate (RVol Filter)
                    rvol_val = float(sig_row["rvol"])
                    if self.use_volume_filter and rvol_val < self.volume_multiplier:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"VOLUME_VETO (RVol {rvol_val:.2f}x < {self.volume_multiplier}x)",
                                0.0,
                                o_price,
                            )
                        )
                        continue

                    # 7. Thin-Liquidity Filter (₹5 Lakhs 15m Turnover)
                    turnover_val = float(sig_row.get("turnover_15m", 0.0))
                    if turnover_val < self.min_turnover_15m:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"LIQUIDITY_VETO (15m turnover ₹{turnover_val:,.0f} < ₹{self.min_turnover_15m:,.0f})",
                                0.0,
                                o_price,
                            )
                        )
                        continue

                    # 8. Corporate Action Unadjusted Gap Veto
                    has_gap, gap_msg = check_unexplained_corporate_action_gap(df_s.iloc[:r_idx])
                    if has_gap:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"GAP_VETO ({gap_msg})",
                                0.0,
                                o_price,
                            )
                        )
                        continue

                    # 9. Corporate Action / Earnings Blackout
                    is_blackout, b_status, b_reason = is_corporate_action_blackout(
                        sym, mode="PAPER"
                    )
                    if is_blackout:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"EVENT_BLACKOUT ({b_reason})",
                                0.0,
                                o_price,
                            )
                        )
                        continue

                    # 10. Multi-Factor Conviction Hurdle
                    b_votes = int(sig_row.get("buy_votes", 2))
                    rs_val = float(sig_row.get("relative_strength", 0.0))
                    rsi_val = float(sig_row.get("rsi", 50.0)) if "rsi" in sig_row else 50.0

                    conviction = self._calculate_conviction_score(
                        buy_votes=b_votes,
                        rs=rs_val,
                        above_vwap=above_vwap,
                        adx=adx_val,
                        rvol=rvol_val,
                        rsi=rsi_val,
                    )
                    if conviction < self.min_conviction_score:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"CONVICTION_HURDLE (Score {conviction:.1f} < {self.min_conviction_score})",
                                conviction,
                                o_price,
                            )
                        )
                        continue

                    sector_name = self.stock_sectors.get(sym, "General")
                    conglom = get_conglomerate_group(sym)
                    atr_val = (
                        float(sig_row["atr"])
                        if (not pd.isna(sig_row["atr"]) and float(sig_row["atr"]) > 0)
                        else (c_prev * 0.015)
                    )
                    upper_bb_val = (
                        float(curr_bar["upper_bb"])
                        if "upper_bb" in curr_bar and not pd.isna(curr_bar["upper_bb"])
                        else (o_price * 1.05)
                    )

                    candidates.append(
                        {
                            "symbol": sym,
                            "open_price": o_price,
                            "conviction_score": conviction,
                            "sector": sector_name,
                            "conglomerate": conglom,
                            "atr": atr_val,
                            "upper_bb": upper_bb_val,
                            "volume": float(curr_bar.get("Volume", 100_000)),
                        }
                    )

                # Sort candidates by conviction score descending
                candidates.sort(key=lambda x: x["conviction_score"], reverse=True)

                # Process candidates into available portfolio slots
                for cand in candidates:
                    sym = cand["symbol"]
                    o_price = cand["open_price"]
                    sec = cand["sector"]
                    conglom = cand["conglomerate"]
                    score = cand["conviction_score"]
                    atr_val = cand["atr"]
                    b_vol = cand["volume"]

                    # Daily Trade Limit Check (Strictly max N intraday trade(s) per day)
                    if daily_trades_count >= self.max_daily_trades:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"DAILY_TRADE_LIMIT_VETO (Today's limit of {self.max_daily_trades} trade(s) reached)",
                                score,
                                o_price,
                            )
                        )
                        continue

                    if available_slots <= 0:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"PORTFOLIO_FULL_VETO (All {self.max_open_positions} slots occupied)",
                                score,
                                o_price,
                            )
                        )
                        continue

                    # Daily Orders Cap Check
                    if daily_orders_count >= self.max_daily_orders:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"ORDER_LIMIT_VETO (Daily limit {self.max_daily_orders} reached)",
                                score,
                                o_price,
                            )
                        )
                        break

                    # Sector Blacklist / Whitelist Governance Check
                    if self.sector_blacklist and sec in self.sector_blacklist:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"SECTOR_BLACKLIST_VETO (Sector '{sec}' is blacklisted)",
                                score,
                                o_price,
                            )
                        )
                        continue
                    if self.sector_whitelist and sec not in self.sector_whitelist:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"SECTOR_WHITELIST_VETO (Sector '{sec}' not in whitelist)",
                                score,
                                o_price,
                            )
                        )
                        continue

                    # Sector Concentration Cap
                    sec_count = current_sector_counts.get(sec, 0)
                    if sec_count >= self.max_sector_allocation:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"SECTOR_CAP_REACHED ({sec} has {sec_count}/{self.max_sector_allocation})",
                                score,
                                o_price,
                            )
                        )
                        continue

                    # Conglomerate Correlation Cap
                    if conglom and conglom in active_conglomerates:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"CONGLOMERATE_CAP_REACHED ({conglom} already active)",
                                score,
                                o_price,
                            )
                        )
                        continue

                    # Dual-Constraint Position Sizing & ATR Risk Model
                    sl_dist = max(0.5, round(atr_val * self.atr_sl_multiplier, 2))
                    entry_p = snap_to_tick(o_price * (1.0 + self.slippage_pct))
                    stop_loss_p = snap_to_tick(entry_p - sl_dist)

                    # 1. Target 1 (Partial scale-out): 1.0x ATR
                    tp1_dist = max(0.5, round(atr_val * self.atr_partial_tp_multiplier, 2))
                    target_1_p = snap_to_tick(entry_p + tp1_dist)

                    # 2. Target 2 (Runner target):
                    tp_mult = self.atr_tp_multiplier
                    if score >= 80.0:
                        tp_mult = round(self.atr_tp_multiplier * 1.3, 1)  # 2.6x on A+ momentum

                    # Time-of-day runway decay multiplier:
                    runway_mult = (
                        0.75
                        if (self.time_of_day_target_decay and bar_time >= dtime(13, 0))
                        else 1.00
                    )
                    tp2_dist = max(1.0, round(atr_val * tp_mult * runway_mult, 2))
                    target_p = snap_to_tick(entry_p + tp2_dist)

                    # Upper Volatility Band Cap (Upper Bollinger Band 20, 2.0 sigma):
                    if self.volatility_target_band_cap:
                        upper_bb_val = float(cand.get("upper_bb", 0.0))
                        if upper_bb_val > target_1_p:
                            target_p = min(target_p, snap_to_tick(upper_bb_val))

                    # Conviction Scaling on slot budget
                    base_slot = (
                        effective_daily_budget / self.max_open_positions
                    ) * self.mis_leverage_multiplier
                    if self.max_open_positions == 1:
                        # If only one stock is traded, deploy the whole available margin budget
                        conv_mult = 1.00
                        max_slot_capital = base_slot
                        effective_risk_cap = max(self.max_risk_per_trade, 1000.0)
                        qty_by_risk = int(effective_risk_cap / sl_dist) if sl_dist > 0 else 0
                        qty_by_capital = int(max_slot_capital / entry_p) if entry_p > 0 else 0
                        planned_qty = min(qty_by_risk, qty_by_capital)
                    else:
                        if score >= 85.0:
                            conv_mult = 1.00
                        elif score >= 80.0:
                            conv_mult = 0.85
                        else:
                            conv_mult = 0.70

                        max_slot_capital = base_slot * conv_mult
                        qty_by_risk = int(self.max_risk_per_trade / sl_dist) if sl_dist > 0 else 0
                        qty_by_capital = int(max_slot_capital / entry_p) if entry_p > 0 else 0
                        planned_qty = min(qty_by_risk, qty_by_capital)

                    # Realistic Liquidity Capping / Partial Fill (Max 2% of 15m volume)
                    max_executable_qty = int(b_vol * self.max_bar_volume_pct)
                    if planned_qty > max_executable_qty:
                        planned_qty = max(1, max_executable_qty)

                    if planned_qty <= 0:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                "SIZING_VETO (Sized quantity < 1)",
                                score,
                                o_price,
                            )
                        )
                        continue

                    # Minimum Target vs Roundtrip Cost Ratio (Friction Gate)
                    expected_profit = (target_p - entry_p) * planned_qty
                    statutory_charges = calculate_indian_market_charges(
                        entry_p, target_p, planned_qty
                    )["total_charges"]
                    est_slippage = entry_p * planned_qty * 2.0 * self.slippage_pct
                    est_friction = statutory_charges + est_slippage
                    if self.use_friction_gate and expected_profit < (5.0 * est_friction):
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"FRICTION_VETO (Exp profit ₹{expected_profit:.1f} < 5x friction ₹{est_friction:.1f})",
                                score,
                                o_price,
                            )
                        )
                        continue

                    # Margin Availability Check
                    required_cash = (planned_qty * entry_p) / self.mis_leverage_multiplier
                    if capital < required_cash:
                        rejections.append(
                            RejectionRecord(
                                current_dt,
                                sym,
                                self.strategy.name,
                                f"MARGIN_INSUFFICIENT (Available ₹{capital:,.0f} < Required ₹{required_cash:,.0f})",
                                score,
                                o_price,
                            )
                        )
                        continue

                    # Intra-bar check on the entry candle itself
                    bar_curr = prepared_dfs[sym].loc[current_dt]
                    l_entry = float(bar_curr["Low"])
                    h_entry = float(bar_curr["High"])

                    exit_on_entry_bar = False
                    exit_p_entry = 0.0
                    reason_entry = ""

                    if l_entry <= stop_loss_p:
                        exit_on_entry_bar = True
                        reason_entry = "Stop Loss Hit"
                        fill_base = min(o_price, stop_loss_p)
                        exit_p_entry = snap_to_tick(fill_base * (1.0 - self.slippage_pct))
                    elif h_entry >= target_p:
                        exit_on_entry_bar = True
                        reason_entry = "Target Hit (Profit)"
                        exit_p_entry = snap_to_tick(target_p * (1.0 - self.slippage_pct))

                    daily_orders_count += 1
                    daily_trades_count += 1

                    if exit_on_entry_bar:
                        charges = calculate_indian_market_charges(
                            entry_p, exit_p_entry, planned_qty
                        )["total_charges"]
                        gross_pnl = (exit_p_entry - entry_p) * planned_qty
                        net_pnl = gross_pnl - charges
                        ret_pct = ((exit_p_entry - entry_p) / entry_p) * 100.0
                        r_mult = (
                            round(net_pnl / (sl_dist * planned_qty), 2)
                            if (sl_dist * planned_qty) > 0
                            else 0.0
                        )

                        capital += net_pnl
                        daily_realized_pnl += net_pnl
                        cooldown_tracker[sym] = current_dt

                        trades.append(
                            TradeRecord(
                                symbol=sym,
                                entry_date=current_dt,
                                exit_date=current_dt,
                                entry_price=round(entry_p, 2),
                                exit_price=round(exit_p_entry, 2),
                                quantity=planned_qty,
                                gross_pnl=round(gross_pnl, 2),
                                charges=round(charges, 2),
                                net_pnl=round(net_pnl, 2),
                                return_pct=round(ret_pct, 2),
                                reason=reason_entry,
                                strategy=self.strategy.name,
                                conviction_score=score,
                                planned_risk=round(sl_dist * planned_qty, 2),
                                r_multiple=r_mult,
                                slippage_paid=round(
                                    (entry_p + exit_p_entry) * planned_qty * self.slippage_pct, 2
                                ),
                                sector=sec,
                                conglomerate=conglom,
                                vix_at_entry=vix_val,
                                nifty_regime_at_entry=regime_info["regime"],
                            )
                        )
                    else:
                        active_positions[sym] = ActivePosition(
                            symbol=sym,
                            entry_date=current_dt,
                            entry_price=entry_p,
                            quantity=planned_qty,
                            stop_loss=stop_loss_p,
                            target=target_p,
                            planned_risk=round(sl_dist * planned_qty, 2),
                            current_atr=atr_val,
                            peak_price=max(entry_p, h_entry),
                            bars_held=1,
                            strategy=self.strategy.name,
                            conviction_score=score,
                            sector=sec,
                            conglomerate=conglom,
                            vix_at_entry=vix_val,
                            nifty_regime_at_entry=regime_info["regime"],
                            target_1=target_1_p,
                            initial_quantity=planned_qty,
                            partial_taken=False,
                            breakeven_locked=False,
                        )
                        current_sector_counts[sec] = current_sector_counts.get(sec, 0) + 1
                        if conglom:
                            active_conglomerates.add(conglom)
                        available_slots -= 1

            # G. Record Portfolio Equity Snapshot
            current_unrealized = 0.0
            for sym, pos in active_positions.items():
                if current_dt in prepared_dfs[sym].index:
                    cp = float(prepared_dfs[sym].loc[current_dt]["Close"])
                else:
                    cp = pos.stop_loss
                current_unrealized += (cp - pos.entry_price) * pos.quantity

            total_portfolio_equity = capital + current_unrealized
            equity_curve.append(
                {
                    "timestamp": current_dt,
                    "equity": round(total_portfolio_equity, 2),
                    "cash": round(capital, 2),
                    "unrealized_mtm": round(current_unrealized, 2),
                    "active_positions_count": len(active_positions),
                }
            )

        # Final Square-Off at end of simulation if any positions remain open
        if active_positions:
            last_dt = timeline[-1]
            for sym, pos in list(active_positions.items()):
                if last_dt in prepared_dfs[sym].index:
                    close_p = float(prepared_dfs[sym].loc[last_dt]["Close"])
                else:
                    close_p = pos.entry_price

                exit_p = snap_to_tick(close_p * (1.0 - self.slippage_pct))
                charges = calculate_indian_market_charges(pos.entry_price, exit_p, pos.quantity)[
                    "total_charges"
                ]
                gross_pnl = (exit_p - pos.entry_price) * pos.quantity
                net_pnl = gross_pnl - charges
                ret_pct = ((exit_p - pos.entry_price) / pos.entry_price) * 100.0
                r_mult = round(net_pnl / pos.planned_risk, 2) if pos.planned_risk > 0 else 0.0

                capital += net_pnl
                trades.append(
                    TradeRecord(
                        symbol=sym,
                        entry_date=pos.entry_date,
                        exit_date=last_dt,
                        entry_price=round(pos.entry_price, 2),
                        exit_price=round(exit_p, 2),
                        quantity=pos.quantity,
                        gross_pnl=round(gross_pnl, 2),
                        charges=round(charges, 2),
                        net_pnl=round(net_pnl, 2),
                        return_pct=round(ret_pct, 2),
                        reason="End of Backtest Period Square-Off",
                        strategy=pos.strategy,
                        conviction_score=pos.conviction_score,
                        planned_risk=round(pos.planned_risk, 2),
                        r_multiple=r_mult,
                        slippage_paid=round(
                            (pos.entry_price + exit_p) * pos.quantity * self.slippage_pct, 2
                        ),
                        sector=pos.sector,
                        conglomerate=pos.conglomerate,
                        vix_at_entry=pos.vix_at_entry,
                        nifty_regime_at_entry=pos.nifty_regime_at_entry,
                    )
                )

        # Final Day Record
        if current_sim_date is not None:
            daily_records.append(
                {
                    "date": str(current_sim_date),
                    "net_pnl": round(daily_realized_pnl, 2),
                    "ending_equity": round(capital, 2),
                    "orders_count": daily_orders_count,
                    "kill_switch_triggered": kill_switch_active,
                }
            )

        # 6. Calculate Rigorous Quantitative Performance Analytics
        total_net_pnl = capital - self.initial_capital
        total_gross_pnl = sum(t.gross_pnl for t in trades)
        total_charges = sum(t.charges for t in trades)
        total_slippage = sum(t.slippage_paid for t in trades)
        roi_pct = (total_net_pnl / self.initial_capital) * 100.0

        winning_trades = [t for t in trades if t.net_pnl > 0]
        losing_trades = [t for t in trades if t.net_pnl <= 0]
        win_rate = (len(winning_trades) / len(trades) * 100.0) if trades else 0.0

        gross_profit = sum(t.gross_pnl for t in winning_trades)
        gross_loss = abs(sum(t.gross_pnl for t in losing_trades))
        profit_factor = (
            (gross_profit / gross_loss)
            if gross_loss > 0
            else (gross_profit if gross_profit > 0 else 0.0)
        )
        expectancy = (total_net_pnl / len(trades)) if trades else 0.0

        # Maximum Drawdown
        eq_series = pd.Series([e["equity"] for e in equity_curve])
        if not eq_series.empty:
            peak = eq_series.cummax()
            dd = (eq_series - peak) / peak
            max_drawdown = abs(float(dd.min())) * 100.0
        else:
            max_drawdown = 0.0

        # Daily Sharpe-like Metric
        daily_df = (
            pd.DataFrame(daily_records)
            if daily_records
            else pd.DataFrame(columns=["net_pnl", "ending_equity"])
        )
        if not daily_df.empty and len(daily_df) >= 3:
            daily_returns = daily_df["net_pnl"] / self.initial_capital
            daily_std = float(daily_returns.std())
            daily_mean = float(daily_returns.mean())
            annualized_sharpe = (daily_mean / daily_std * np.sqrt(252)) if daily_std > 0 else 0.0
        else:
            annualized_sharpe = 0.0

        # Portfolio Turnover
        total_turnover = sum((t.entry_price + t.exit_price) * t.quantity for t in trades)
        portfolio_turnover = (
            total_turnover / self.initial_capital if self.initial_capital > 0 else 0.0
        )

        # Segmented Performance: VIX, Regime, Sector
        vix_high_trades = [t for t in trades if t.vix_at_entry > self.vix_threshold]
        vix_norm_trades = [t for t in trades if t.vix_at_entry <= self.vix_threshold]

        regime_pnl: dict[str, float] = {}
        for t in trades:
            reg = t.nifty_regime_at_entry
            regime_pnl[reg] = regime_pnl.get(reg, 0.0) + t.net_pnl

        sector_pnl: dict[str, float] = {}
        for t in trades:
            s_name = t.sector or "General"
            sector_pnl[s_name] = sector_pnl.get(s_name, 0.0) + t.net_pnl

        return {
            "strategy": self.strategy.name,
            "initial_capital": self.initial_capital,
            "final_capital": round(capital, 2),
            "gross_pnl": round(total_gross_pnl, 2),
            "total_charges": round(total_charges, 2),
            "total_slippage": round(total_slippage, 2),
            "total_pnl": round(total_net_pnl, 2),
            "roi_pct": round(roi_pct, 2),
            "total_trades": len(trades),
            "winning_trades": len(winning_trades),
            "losing_trades": len(losing_trades),
            "win_rate": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "expectancy_per_trade": round(expectancy, 2),
            "max_drawdown_pct": round(max_drawdown, 2),
            "annualized_sharpe": round(annualized_sharpe, 2),
            "portfolio_turnover": round(portfolio_turnover, 2),
            "total_rejections": len(rejections),
            "trades": trades,
            "rejections": rejections,
            "equity_curve": equity_curve,
            "daily_records": daily_records,
            "segmented": {
                "vix_high": {
                    "trades": len(vix_high_trades),
                    "net_pnl": round(sum(t.net_pnl for t in vix_high_trades), 2),
                },
                "vix_normal": {
                    "trades": len(vix_norm_trades),
                    "net_pnl": round(sum(t.net_pnl for t in vix_norm_trades), 2),
                },
                "regime_pnl": {k: round(v, 2) for k, v in regime_pnl.items()},
                "sector_pnl": {k: round(v, 2) for k, v in sector_pnl.items()},
            },
        }

    def export_results_to_disk(self, results: dict[str, Any], output_dir: Path | None = None):
        """Persists structured CSV and JSON backtest artifacts to data/backtest/."""
        out = output_dir or DATA_DIR
        out.mkdir(parents=True, exist_ok=True)

        strat_name = results["strategy"].replace(" ", "_").replace("(", "").replace(")", "").lower()

        # 1. Trades CSV & JSON
        trades_list = [asdict(t) for t in results["trades"]]
        if trades_list:
            trades_df = pd.DataFrame(trades_list)
            trades_df.to_csv(out / f"trades_{strat_name}.csv", index=False)
            with open(out / f"trades_{strat_name}.json", "w", encoding="utf-8") as f:
                import json

                json.dump(trades_list, f, indent=2, default=str)

        # 2. Rejections CSV
        rejections_list = [asdict(r) for r in results["rejections"]]
        if rejections_list:
            rej_df = pd.DataFrame(rejections_list)
            rej_df.to_csv(out / f"rejections_{strat_name}.csv", index=False)

        # 3. Equity Curve CSV
        if results["equity_curve"]:
            eq_df = pd.DataFrame(results["equity_curve"])
            eq_df.to_csv(out / f"equity_curve_{strat_name}.csv", index=False)

        # 4. Daily Records CSV
        if results["daily_records"]:
            d_df = pd.DataFrame(results["daily_records"])
            d_df.to_csv(out / f"daily_pnl_{strat_name}.csv", index=False)

        # 5. Performance Summary JSON
        summary = {
            k: v
            for k, v in results.items()
            if k not in ("trades", "rejections", "equity_curve", "daily_records")
        }
        summary["assumptions"] = {
            "market_depth_assumption": "Level 2 order book unavailable; spread modeled <= 0.15% with 5 bps slippage snapped to ₹0.05",
            "liquidity_cap": "Capped at max 2% of 15m candle volume",
            "statutory_charges": "Exact Zerodha equity MIS statutory taxes including SEBI in GST base",
            "stop_loss_gap": "Conservative gap-through fills at min(open, stop_loss) * (1 - slippage)",
            "news_assumption": "Historical real-time intraday news stream unavailable; evaluated as neutral/verified technicals",
        }
        with open(out / f"summary_{strat_name}.json", "w", encoding="utf-8") as f:
            import json

            json.dump(summary, f, indent=2, default=str)


def split_watchlist_dfs_by_time(
    watchlist_dfs: dict[str, pd.DataFrame], train_ratio: float = 0.6
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """
    Splits all watchlist DataFrames chronologically into In-Sample (Train) and Out-of-Sample (Test)
    based on a global timestamp split point to prevent look-ahead bias and selection bias.
    """
    timeline_set: set[Any] = set()
    for df in watchlist_dfs.values():
        if df is not None and not df.empty:
            timeline_set.update(df.index)

    if not timeline_set:
        return {}, {}

    timeline = sorted(list(timeline_set))
    split_idx = int(len(timeline) * train_ratio)
    split_dt = timeline[split_idx]

    in_sample: dict[str, pd.DataFrame] = {}
    out_of_sample: dict[str, pd.DataFrame] = {}

    for sym, df in watchlist_dfs.items():
        if df is not None and not df.empty:
            in_df = df[df.index < split_dt].copy()
            out_df = df[df.index >= split_dt].copy()
            if len(in_df) >= 10:
                in_sample[sym] = in_df
            if len(out_df) >= 10:
                out_of_sample[sym] = out_df

    return in_sample, out_of_sample
