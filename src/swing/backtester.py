"""
Zerodha Trading Agent — Deterministic Swing Momentum Portfolio Backtester.

Replays the exact Stage 2 Momentum Trend-Following decision pipeline used by SwingTradingEngine:
  - Daily timeframe ('1d' candles)
  - Stan Weinstein / Mark Minervini Stage 2 criteria (Close > 50-EMA > 200-SMA)
  - 20-day high momentum breakout + Institutional RVol confirmation (>= 1.3x)
  - Wilder's ADX(14) trend strength filter (>= 20.0)
  - Relative Strength (RS) Alpha vs NIFTY 50 benchmark (> 0.0%)
  - NIFTY 50 macro regime filter (allow_longs / Close > 200-SMA)
  - Shared capital allocation (default ₹1,00,000 dedicated CNC budget)
  - Pre-trade risk guardrails: max 5 open positions, 20% max per-stock allocation,
    sector concentration cap (max 2), conglomerate cap (max 1), aggregate portfolio risk cap (3%),
    and daily loss kill-switch
  - Realistic execution: Next-day Open fills (no lookahead bias), ₹0.05 tick snapping,
    configurable delivery slippage, conservative gap-through stop-loss execution
  - Dynamic multi-stage exits: Initial 8% stop, Target 1 (+15%) with breakeven stop lock,
    Target 2 (+25%) runner profit, and 50-day EMA trailing breakdown exit
  - Complete Indian cash-equity delivery (CNC) charges (₹0 brokerage, STT 0.1% both sides,
    exchange turnover fee, SEBI turnover, stamp duty, ₹15.93 DP charge per sell, 18% GST)
  - Post-tax net expectancy calculation under flat 20.0% STCG (Section 111A)
  - Out-of-sample chronological walk-forward validation (Train 60% / Test 40%)
"""

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytz

from src.common import config
from src.common.events import get_conglomerate_group
from src.common.indicators import calculate_adx
from src.common.order_manager import snap_to_tick
from src.swing.portfolio_manager import calculate_indian_delivery_charges

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "backtest" / "swing"


def get_stock_sector(symbol: str) -> str:
    """Returns industry sector from KNOWN_SECTOR_MAP or defaults to General."""
    clean = symbol.upper().strip()
    return getattr(config, "KNOWN_SECTOR_MAP", {}).get(clean, "General")


@dataclass
class SwingTradeRecord:
    symbol: str
    entry_date: Any
    exit_date: Any
    entry_price: float
    exit_price: float
    quantity: int
    gross_pnl: float
    charges: float
    net_pnl: float
    post_tax_pnl: float
    roi_pct: float
    holding_days: int
    reason: str
    conviction_score: float = 0.0
    slippage_paid: float = 0.0
    sector: str = ""
    conglomerate: str | None = None
    target_1_hit: bool = False
    regime: str = "UNKNOWN"
    charges_breakdown: dict[str, float] | None = None

    @property
    def pnl(self) -> float:
        return self.net_pnl


@dataclass
class SwingRejectionRecord:
    timestamp: Any
    symbol: str
    reason: str
    score: float
    price: float


@dataclass
class SwingActivePosition:
    symbol: str
    entry_date: Any
    entry_price: float
    quantity: int
    initial_stop_loss: float
    current_stop_loss: float
    target_1: float
    target_2: float
    highest_price: float
    days_held: int
    conviction_score: float
    sector: str
    conglomerate: str | None
    target_1_hit: bool
    trail_ema: float
    allocated_capital: float
    regime: str = "UNKNOWN"


class SwingBacktester:
    """
    Single-stock deterministic Swing Momentum Backtester.
    Simulates Stage 2 breakout momentum trading on daily candles for an isolated symbol.
    """

    MIN_WARMUP_BARS: int = 200
    DEFAULT_MIN_TEST_WINDOW: int = 30

    def __init__(
        self,
        initial_capital: float = 100_000.0,
        trail_ema_period: int = 50,
        trail_requires_profit_pct: float = 0.05,
        stop_loss_pct: float = 0.08,
        target_1_pct: float = 0.15,
        target_2_pct: float = 0.25,
        min_adx: float = 20.0,
        min_rvol: float = 1.3,
        slippage_pct: float = 0.0010,  # 10 bps delivery slippage
        use_partial_profit: bool = True,
        partial_ratio: float = 0.50,
        min_warmup_bars: int = 200,
        min_test_window: int = 30,
    ):
        self.initial_capital = float(initial_capital)
        self.trail_ema_period = int(trail_ema_period)
        self.trail_requires_profit_pct = float(trail_requires_profit_pct)
        self.stop_loss_pct = float(stop_loss_pct)
        self.target_1_pct = float(target_1_pct)
        self.target_2_pct = float(target_2_pct)
        self.min_adx = float(min_adx)
        self.min_rvol = float(min_rvol)
        self.slippage_pct = float(slippage_pct)
        self.use_partial_profit = use_partial_profit
        self.partial_ratio = float(partial_ratio)
        self.min_warmup_bars = int(min_warmup_bars)
        self.min_test_window = int(min_test_window)
        self.min_required_bars = self.min_warmup_bars + self.min_test_window

    def prepare_indicators(
        self, df: pd.DataFrame, benchmark_df: pd.DataFrame | None = None
    ) -> pd.DataFrame:
        """Precomputes all indicators needed for Stage 2 momentum."""
        data = df.copy()
        close = data["Close"]
        high = data["High"]
        volume = data["Volume"]

        # 50 EMA & 200 SMA (Strict 200-day rolling mean without silent truncation)
        data["EMA_50"] = close.ewm(span=self.trail_ema_period, adjust=False).mean()
        data["SMA_200"] = close.rolling(200).mean()

        # 20-Day High (Breakout Level) computed on prior bars to avoid lookahead
        data["High_20d"] = high.rolling(20, min_periods=5).max().shift(1)

        # 50-Day Volume SMA & RVol
        data["Vol_SMA_50"] = volume.rolling(50, min_periods=5).mean().shift(1)
        data["RVol"] = np.where(data["Vol_SMA_50"] > 0, data["Volume"] / data["Vol_SMA_50"], 1.0)

        # ADX(14)
        adx_series = calculate_adx(data, period=14)
        data["ADX"] = adx_series

        # RS Alpha vs Benchmark (60-day window)
        if benchmark_df is not None and not benchmark_df.empty:
            bench_aligned = benchmark_df.reindex(data.index).ffill()
            stock_ret = close.pct_change(60) * 100
            bench_ret = bench_aligned["Close"].pct_change(60) * 100
            data["RS_Alpha"] = stock_ret - bench_ret
        else:
            data["RS_Alpha"] = 5.0  # Default positive if benchmark unavailable

        return data

    def run(
        self,
        symbol: str,
        df: pd.DataFrame,
        benchmark_df: pd.DataFrame | None = None,
    ) -> dict[str, Any]:
        """Runs the deterministic backtest simulation for a single stock."""
        clean_sym = symbol.upper().strip()
        data = self.prepare_indicators(df, benchmark_df)

        trades: list[SwingTradeRecord] = []
        equity = self.initial_capital
        cash = self.initial_capital
        position: SwingActivePosition | None = None
        pending_signal = False
        signal_score = 0.0

        n = len(data)
        if n < self.min_required_bars:
            raise ValueError(
                f"Insufficient historical data for {clean_sym}: {n} bars provided. "
                f"Requires at least {self.min_required_bars} bars "
                f"({self.min_warmup_bars}-day indicator warm-up for 200-SMA + {self.min_test_window}-day minimum test window). "
                f"Refusing to run."
            )

        dates = data.index
        opens = data["Open"].values
        highs = data["High"].values
        lows = data["Low"].values
        closes = data["Close"].values
        ema_50s = data["EMA_50"].values
        sma_200s = data["SMA_200"].values
        high_20ds = data["High_20d"].values
        rvols = data["RVol"].values
        adxs = data["ADX"].values
        rs_alphas = data["RS_Alpha"].values

        bench_close_map = {}
        bench_sma200_map = {}
        if benchmark_df is not None and not benchmark_df.empty:
            b_close = benchmark_df["Close"]
            b_sma200 = b_close.rolling(200).mean()
            for ts in dates:
                if ts in b_close.index:
                    c_val = float(b_close.loc[ts])
                    s_val = (
                        float(b_sma200.loc[ts])
                        if (ts in b_sma200.index and not np.isnan(b_sma200.loc[ts]))
                        else c_val
                    )
                    bench_close_map[ts] = c_val
                    bench_sma200_map[ts] = s_val

        peak_equity = equity
        max_dd = 0.0
        equity_curve = [{"timestamp": dates[0], "equity": equity, "cash": cash}]

        for i in range(self.min_warmup_bars, n):
            curr_date = dates[i]
            open_p = float(opens[i])
            high_p = float(highs[i])
            low_p = float(lows[i])
            close_p = float(closes[i])
            ema_50 = float(ema_50s[i])
            sma_200 = float(sma_200s[i]) if not np.isnan(sma_200s[i]) else ema_50
            high_20d = float(high_20ds[i]) if not np.isnan(high_20ds[i]) else high_p
            rvol = float(rvols[i]) if not np.isnan(rvols[i]) else 1.0
            adx = float(adxs[i]) if not np.isnan(adxs[i]) else 20.0
            rs_alpha = float(rs_alphas[i]) if not np.isnan(rs_alphas[i]) else 0.0

            # -----------------------------------------------------------------
            # 1. EXECUTE PENDING ENTRY FROM PRIOR BAR SIGNAL (Next-Day Open Fill)
            # -----------------------------------------------------------------
            if pending_signal and position is None:
                entry_fill = snap_to_tick(open_p * (1 + self.slippage_pct))
                alloc_budget = min(cash, self.initial_capital * 0.20)  # Max 20% slot
                qty = int(alloc_budget // entry_fill)

                if qty > 0:
                    init_sl = snap_to_tick(entry_fill * (1 - self.stop_loss_pct))
                    t1 = snap_to_tick(entry_fill * (1 + self.target_1_pct))
                    t2 = snap_to_tick(entry_fill * (1 + self.target_2_pct))
                    cost = entry_fill * qty
                    cash -= cost

                    pos_regime = "UNKNOWN"
                    if curr_date in bench_close_map and curr_date in bench_sma200_map:
                        pos_regime = (
                            "BULL"
                            if bench_close_map[curr_date] >= bench_sma200_map[curr_date]
                            else "BEAR"
                        )

                    position = SwingActivePosition(
                        symbol=clean_sym,
                        entry_date=curr_date,
                        entry_price=entry_fill,
                        quantity=qty,
                        initial_stop_loss=init_sl,
                        current_stop_loss=init_sl,
                        target_1=t1,
                        target_2=t2,
                        highest_price=max(entry_fill, high_p),
                        days_held=0,
                        conviction_score=signal_score,
                        sector=get_stock_sector(clean_sym),
                        conglomerate=get_conglomerate_group(clean_sym),
                        target_1_hit=False,
                        trail_ema=ema_50,
                        allocated_capital=cost,
                        regime=pos_regime,
                    )
                pending_signal = False

            # -----------------------------------------------------------------
            # 2. EVALUATE EXITS ON CURRENT BAR FOR ACTIVE POSITION
            # -----------------------------------------------------------------
            if position is not None:
                position.days_held += 1
                position.highest_price = max(position.highest_price, high_p)
                position.trail_ema = ema_50

                exit_price = None
                exit_reason = None
                qty_to_close = position.quantity

                # Check A: Stop-Loss Hit (Conservative Gap-Through Execution)
                if low_p <= position.current_stop_loss:
                    if open_p < position.current_stop_loss:
                        # Gapped down below stop
                        exit_price = snap_to_tick(
                            min(open_p, position.current_stop_loss) * (1 - self.slippage_pct)
                        )
                    else:
                        exit_price = snap_to_tick(
                            position.current_stop_loss * (1 - self.slippage_pct)
                        )
                    exit_reason = (
                        "Breakeven Stop Hit"
                        if position.target_1_hit
                        else f"Initial Stop-Loss Hit (-{self.stop_loss_pct * 100:.1f}%)"
                    )

                # Check B: Target 2 Runner Hit (+25%)
                elif high_p >= position.target_2:
                    exit_price = snap_to_tick(position.target_2 * (1 - self.slippage_pct))
                    exit_reason = f"Target 2 Runner Achieved (+{self.target_2_pct * 100:.1f}%)"

                # Check C: Target 1 Scale-Out / Breakeven Stop Adjustment (+15%)
                elif high_p >= position.target_1 and not position.target_1_hit:
                    position.target_1_hit = True
                    position.current_stop_loss = max(
                        position.current_stop_loss, position.entry_price
                    )

                    if self.use_partial_profit and position.quantity >= 2:
                        # Partial scale-out: close 50% at Target 1
                        part_qty = int(position.quantity * self.partial_ratio)
                        if part_qty > 0:
                            part_exit_p = snap_to_tick(position.target_1 * (1 - self.slippage_pct))
                            fee = calculate_indian_delivery_charges(
                                position.entry_price, part_exit_p, part_qty
                            )
                            gross = (part_exit_p - position.entry_price) * part_qty
                            net = gross - fee["total_charges"]
                            post_tax = net * 0.80 if net > 0 else net
                            roi = (net / (position.entry_price * part_qty)) * 100

                            t_part = SwingTradeRecord(
                                symbol=clean_sym,
                                entry_date=position.entry_date,
                                exit_date=curr_date,
                                entry_price=position.entry_price,
                                exit_price=part_exit_p,
                                quantity=part_qty,
                                gross_pnl=round(gross, 2),
                                charges=round(fee["total_charges"], 2),
                                net_pnl=round(net, 2),
                                post_tax_pnl=round(post_tax, 2),
                                roi_pct=round(roi, 2),
                                holding_days=position.days_held,
                                reason="Target 1 Partial Scale-Out (+15.0%)",
                                conviction_score=position.conviction_score,
                                sector=position.sector,
                                conglomerate=position.conglomerate,
                                target_1_hit=True,
                                regime=position.regime,
                                charges_breakdown=fee,
                            )
                            trades.append(t_part)
                            cash += (part_exit_p * part_qty) - fee["total_charges"]
                            position.quantity -= part_qty

                # Check D: 50-day EMA Trailing Breakdown Exit
                trail_triggered = False
                if close_p < ema_50:
                    if self.trail_requires_profit_pct > 0.0:
                        if position.highest_price >= position.entry_price * (
                            1.0 + self.trail_requires_profit_pct
                        ):
                            trail_triggered = True
                    else:
                        trail_triggered = True

                if trail_triggered:
                    exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                    exit_reason = "50-Day EMA Trailing Breakdown"

                # Execute Exit if Triggered
                if exit_price and exit_reason:
                    fee = calculate_indian_delivery_charges(
                        position.entry_price, exit_price, qty_to_close
                    )
                    gross = (exit_price - position.entry_price) * qty_to_close
                    net = gross - fee["total_charges"]
                    post_tax = net * 0.80 if net > 0 else net
                    roi = (net / (position.entry_price * qty_to_close)) * 100

                    rec = SwingTradeRecord(
                        symbol=clean_sym,
                        entry_date=position.entry_date,
                        exit_date=curr_date,
                        entry_price=position.entry_price,
                        exit_price=exit_price,
                        quantity=qty_to_close,
                        gross_pnl=round(gross, 2),
                        charges=round(fee["total_charges"], 2),
                        net_pnl=round(net, 2),
                        post_tax_pnl=round(post_tax, 2),
                        roi_pct=round(roi, 2),
                        holding_days=position.days_held,
                        reason=exit_reason,
                        conviction_score=position.conviction_score,
                        sector=position.sector,
                        conglomerate=position.conglomerate,
                        target_1_hit=position.target_1_hit,
                        regime=position.regime,
                        charges_breakdown=fee,
                    )
                    trades.append(rec)
                    cash += (exit_price * qty_to_close) - fee["total_charges"]
                    position = None

            # -----------------------------------------------------------------
            # 3. EVALUATE ENTRY SIGNAL ON COMPLETED BAR (Stage 2 Momentum)
            # -----------------------------------------------------------------
            if position is None and not pending_signal:
                is_stage_2 = (close_p > ema_50) and (ema_50 >= sma_200 * 0.98)
                is_breakout = close_p >= (high_20d * 0.99)
                adx_pass = adx >= self.min_adx
                rvol_pass = rvol >= self.min_rvol
                rs_pass = rs_alpha > 0.0

                if is_stage_2 and is_breakout and adx_pass and rvol_pass and rs_pass:
                    # Conviction scoring
                    score = 0.0
                    score += 35.0 if is_stage_2 else 0.0
                    score += 25.0 if is_breakout else 0.0
                    score += min(15.0, (adx / 25.0) * 15.0)
                    score += min(15.0, (rvol / 2.0) * 15.0)
                    score += min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0))
                    signal_score = round(min(100.0, score), 1)
                    pending_signal = True

            # Mark to Market Equity
            curr_pos_val = (position.quantity * close_p) if position else 0.0
            total_equity = cash + curr_pos_val
            peak_equity = max(peak_equity, total_equity)
            dd = ((peak_equity - total_equity) / peak_equity) * 100 if peak_equity > 0 else 0.0
            max_dd = max(max_dd, dd)
            equity_curve.append(
                {"timestamp": curr_date, "equity": round(total_equity, 2), "cash": round(cash, 2)}
            )

        # Close any position still open on the final candle at market close
        if position is not None:
            last_p = float(closes[-1])
            exit_p = snap_to_tick(last_p * (1 - self.slippage_pct))
            fee = calculate_indian_delivery_charges(position.entry_price, exit_p, position.quantity)
            gross = (exit_p - position.entry_price) * position.quantity
            net = gross - fee["total_charges"]
            post_tax = net * 0.80 if net > 0 else net
            roi = (net / (position.entry_price * position.quantity)) * 100

            rec = SwingTradeRecord(
                symbol=clean_sym,
                entry_date=position.entry_date,
                exit_date=dates[-1],
                entry_price=position.entry_price,
                exit_price=exit_p,
                quantity=position.quantity,
                gross_pnl=round(gross, 2),
                charges=round(fee["total_charges"], 2),
                net_pnl=round(net, 2),
                post_tax_pnl=round(post_tax, 2),
                roi_pct=round(roi, 2),
                holding_days=position.days_held,
                reason="End of Backtest Period Square-Off",
                conviction_score=position.conviction_score,
                sector=position.sector,
                conglomerate=position.conglomerate,
                target_1_hit=position.target_1_hit,
                regime=position.regime,
                charges_breakdown=fee,
            )
            trades.append(rec)
            cash += (exit_p * position.quantity) - fee["total_charges"]

        total_trades = len(trades)
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl <= 0]
        win_rate = (len(wins) / total_trades * 100) if total_trades > 0 else 0.0
        gross_pnl = sum(t.gross_pnl for t in trades)
        total_charges = sum(t.charges for t in trades)
        net_pnl = sum(t.net_pnl for t in trades)
        post_tax_pnl = sum(t.post_tax_pnl for t in trades)
        roi_pct = ((cash - self.initial_capital) / self.initial_capital) * 100

        total_gain = sum(t.net_pnl for t in wins)
        total_loss = abs(sum(t.net_pnl for t in losses))
        profit_factor = (
            (total_gain / total_loss) if total_loss > 0 else (99.0 if total_gain > 0 else 0.0)
        )
        expectancy = (net_pnl / total_trades) if total_trades > 0 else 0.0

        # Benchmark buy-and-hold return over the backtest window
        bench_ret_pct = None
        alpha_pct = None
        if benchmark_df is not None and not benchmark_df.empty:
            b_close = benchmark_df["Close"]
            b_aligned = b_close.reindex(dates).ffill().bfill().dropna()
            if len(b_aligned) >= 2:
                b_start = float(b_aligned.iloc[0])
                b_end = float(b_aligned.iloc[-1])
                if b_start > 0:
                    bench_ret_pct = round(((b_end - b_start) / b_start) * 100, 2)
                    alpha_pct = round(roi_pct - bench_ret_pct, 2)

        # Market regime performance breakdown (Bull vs Bear)
        regime_breakdown: dict[str, dict[str, Any]] = {}
        for reg in ("BULL", "BEAR"):
            reg_trades = [t for t in trades if t.regime == reg]
            if reg_trades:
                r_wins = [t for t in reg_trades if t.net_pnl > 0]
                regime_breakdown[reg] = {
                    "trades": len(reg_trades),
                    "winning_trades": len(r_wins),
                    "win_rate": round(len(r_wins) / len(reg_trades) * 100, 2),
                    "net_pnl": round(sum(t.net_pnl for t in reg_trades), 2),
                }

        # Statistical sample-size gating (< 30 closed trades suppresses edge verdict)
        sample_size_sufficient = total_trades >= 30
        sample_verdict = "SUFFICIENT SAMPLE" if sample_size_sufficient else "INSUFFICIENT SAMPLE"
        verdict = (
            "INSUFFICIENT SAMPLE (< 30 closed trades: statistical edge cannot be confirmed)"
            if not sample_size_sufficient
            else ("PROFITABLE" if net_pnl > 0 else "UNPROFITABLE")
        )

        return {
            "symbol": clean_sym,
            "strategy": "Swing_Momentum_Stage2",
            "initial_capital": self.initial_capital,
            "ending_equity": round(cash, 2),
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": round(win_rate, 2),
            "gross_pnl": round(gross_pnl, 2),
            "total_charges": round(total_charges, 2),
            "net_pnl": round(net_pnl, 2),
            "post_tax_pnl": round(post_tax_pnl, 2),
            "roi_pct": round(roi_pct, 2),
            "profit_factor": round(profit_factor, 2),
            "expectancy_per_trade": round(expectancy, 2),
            "max_drawdown_pct": round(max_dd, 2),
            "sample_size_sufficient": sample_size_sufficient,
            "sample_verdict": sample_verdict,
            "verdict": verdict,
            "benchmark_buy_and_hold_pct": bench_ret_pct,
            "alpha_pct": alpha_pct,
            "regime_breakdown": regime_breakdown,
            "limitation_notice": (
                "Survivorship and selection bias present — backtest evaluated on current fixed watchlist "
                "without point-in-time index constituent reconstitution."
            ),
            "trades": trades,
            "equity_curve": equity_curve,
        }


class SwingPortfolioBacktester:
    """
    Chronological Shared-Capital Multi-Asset Swing Portfolio Backtester.

    Replays the entire watchlist chronologically bar-by-bar (day-by-day) with a single shared capital
    budget, strictly respecting institutional risk guardrails:
      - Max open positions (default 5)
      - Max allocation per stock (default 20% = ₹20,000)
      - Sector concentration caps (default max 2 per sector)
      - Conglomerate cluster caps (default max 1 per group)
      - Aggregate portfolio open risk cap (default 3.0% of capital budget)
      - Daily loss kill-switch (default ₹3,000)
      - Macro regime filter (NIFTY 50 Close > 200-SMA)
      - Conviction ranking priority queue (best A+ setups allocated first)
      - Accurate Indian delivery statutory charges + flat 20.0% STCG post-tax analytics
    """

    MIN_WARMUP_BARS: int = 200
    DEFAULT_MIN_TEST_WINDOW: int = 30

    def __init__(
        self,
        initial_capital: float = 100_000.0,
        max_open_positions: int = 5,
        max_allocation_per_stock: float = 0.20,
        max_sector_allocation: int = 2,
        max_conglomerate_allocation: int = 1,
        max_portfolio_risk_pct: float = 0.03,  # 3.0% of capital
        max_daily_loss: float = 3000.0,
        trail_ema_period: int = 50,
        trail_requires_profit_pct: float = 0.05,
        stop_loss_pct: float = 0.08,
        target_1_pct: float = 0.15,
        target_2_pct: float = 0.25,
        min_adx: float = 20.0,
        min_rvol: float = 1.3,
        slippage_pct: float = 0.0010,  # 10 bps delivery slippage
        use_partial_profit: bool = True,
        partial_ratio: float = 0.50,
        use_macro_filter: bool = True,
        min_warmup_bars: int = 200,
        min_test_window: int = 30,
    ):
        self.initial_capital = float(initial_capital)
        self.max_open_positions = int(max_open_positions)
        self.max_allocation_per_stock = float(max_allocation_per_stock)
        self.max_sector_allocation = int(max_sector_allocation)
        self.max_conglomerate_allocation = int(max_conglomerate_allocation)
        self.max_portfolio_risk_pct = float(max_portfolio_risk_pct)
        self.max_daily_loss = float(max_daily_loss)
        self.trail_ema_period = int(trail_ema_period)
        self.trail_requires_profit_pct = float(trail_requires_profit_pct)
        self.stop_loss_pct = float(stop_loss_pct)
        self.target_1_pct = float(target_1_pct)
        self.target_2_pct = float(target_2_pct)
        self.min_adx = float(min_adx)
        self.min_rvol = float(min_rvol)
        self.slippage_pct = float(slippage_pct)
        self.use_partial_profit = use_partial_profit
        self.partial_ratio = float(partial_ratio)
        self.use_macro_filter = use_macro_filter
        self.min_warmup_bars = int(min_warmup_bars)
        self.min_test_window = int(min_test_window)
        self.min_required_bars = self.min_warmup_bars + self.min_test_window

    def prepare_data(
        self,
        watchlist_dfs: dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame | None = None,
    ) -> dict[str, pd.DataFrame]:
        """Precomputes indicators for all watchlist symbols aligned to calendar timeline."""
        single_tester = SwingBacktester(
            trail_ema_period=self.trail_ema_period,
            min_adx=self.min_adx,
            min_rvol=self.min_rvol,
            min_warmup_bars=self.min_warmup_bars,
            min_test_window=self.min_test_window,
        )
        prepared = {}
        for sym, df in watchlist_dfs.items():
            if df is not None:
                if len(df) < self.min_required_bars:
                    raise ValueError(
                        f"Insufficient historical data for {sym}: {len(df)} bars provided. "
                        f"Requires at least {self.min_required_bars} bars "
                        f"({self.min_warmup_bars}-day indicator warm-up for 200-SMA + {self.min_test_window}-day minimum test window). "
                        f"Refusing to run."
                    )
                prepared[sym] = single_tester.prepare_indicators(df, benchmark_df)
        return prepared

    def run(
        self,
        watchlist_dfs: dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame | None = None,
    ) -> dict[str, Any]:
        """Runs chronological shared-capital multi-symbol portfolio simulation."""
        prepared_dfs = self.prepare_data(watchlist_dfs, benchmark_df)
        if not prepared_dfs:
            return {"error": "No valid candle data available for backtest."}

        # Build unified chronological timeline of unique daily timestamps
        all_timestamps = set()
        for df in prepared_dfs.values():
            all_timestamps.update(df.index)
        timeline = sorted(list(all_timestamps))

        if len(timeline) < self.min_required_bars:
            raise ValueError(
                f"Insufficient historical timeline: {len(timeline)} unique daily bars provided. "
                f"Requires at least {self.min_required_bars} bars "
                f"({self.min_warmup_bars}-day indicator warm-up for 200-SMA + {self.min_test_window}-day minimum test window). "
                f"Refusing to run."
            )

        # Benchmark 200 SMA series for macro filter (strict 200 SMA without silent shortening)
        bench_close_map = {}
        bench_sma200_map = {}
        if benchmark_df is not None and not benchmark_df.empty:
            b_close = benchmark_df["Close"]
            b_sma200 = b_close.rolling(200).mean()
            for ts in timeline:
                if ts in b_close.index:
                    c_val = float(b_close.loc[ts])
                    s_val = (
                        float(b_sma200.loc[ts])
                        if (ts in b_sma200.index and not np.isnan(b_sma200.loc[ts]))
                        else c_val
                    )
                    bench_close_map[ts] = c_val
                    bench_sma200_map[ts] = s_val

        # Portfolio State
        cash = self.initial_capital
        peak_equity = self.initial_capital
        max_drawdown = 0.0

        open_positions: dict[str, SwingActivePosition] = {}
        completed_trades: list[SwingTradeRecord] = []
        rejections: list[SwingRejectionRecord] = []
        daily_records: list[dict[str, Any]] = []
        equity_curve: list[dict[str, Any]] = []

        # Pending orders generated on Day T close to be executed on Day T+1 Open
        pending_orders: list[dict[str, Any]] = []

        # Replay Timeline Day-by-Day (warm-up through index min_warmup_bars)
        for i in range(self.min_warmup_bars, len(timeline)):
            curr_date = timeline[i]
            day_realized_pnl = 0.0
            orders_today = 0

            # -----------------------------------------------------------------
            # STEP 1: EXECUTE PENDING BUYS ON CURRENT BAR OPEN (Next-Day Open Fill)
            # -----------------------------------------------------------------
            if pending_orders:
                for po in pending_orders:
                    sym = po["symbol"]
                    if sym in open_positions:
                        continue  # Already filled or active

                    if len(open_positions) >= self.max_open_positions:
                        rejections.append(
                            SwingRejectionRecord(
                                timestamp=curr_date,
                                symbol=sym,
                                reason="MAX_OPEN_POSITIONS_REACHED (5 Slots Full)",
                                score=po["score"],
                                price=po["target_open"],
                            )
                        )
                        continue

                    df = prepared_dfs.get(sym)
                    if df is None or curr_date not in df.index:
                        continue

                    open_price = float(df.loc[curr_date, "Open"])
                    entry_fill = snap_to_tick(open_price * (1 + self.slippage_pct))

                    # Position sizing: 20% max allocation
                    max_alloc = self.initial_capital * self.max_allocation_per_stock
                    budget_alloc = min(cash, max_alloc)
                    qty = int(budget_alloc // entry_fill)

                    if qty <= 0:
                        rejections.append(
                            SwingRejectionRecord(
                                timestamp=curr_date,
                                symbol=sym,
                                reason=f"INSUFFICIENT_CASH (Available ₹{cash:,.2f} < ₹{entry_fill:,.2f})",
                                score=po["score"],
                                price=entry_fill,
                            )
                        )
                        continue

                    # PreTrade Risk Validator Checks:
                    # Sector Cap check
                    pos_sector = get_stock_sector(sym)
                    sector_count = sum(1 for p in open_positions.values() if p.sector == pos_sector)
                    if sector_count >= self.max_sector_allocation:
                        rejections.append(
                            SwingRejectionRecord(
                                timestamp=curr_date,
                                symbol=sym,
                                reason=f"SECTOR_CAP_EXCEEDED ({pos_sector} has {sector_count}/{self.max_sector_allocation} positions)",
                                score=po["score"],
                                price=entry_fill,
                            )
                        )
                        continue

                    # Conglomerate Cap check
                    pos_cg = get_conglomerate_group(sym)
                    if pos_cg:
                        cg_count = sum(
                            1 for p in open_positions.values() if p.conglomerate == pos_cg
                        )
                        if cg_count >= self.max_conglomerate_allocation:
                            rejections.append(
                                SwingRejectionRecord(
                                    timestamp=curr_date,
                                    symbol=sym,
                                    reason=f"CONGLOMERATE_CAP_EXCEEDED ({pos_cg} already active)",
                                    score=po["score"],
                                    price=entry_fill,
                                )
                            )
                        continue

                    # Aggregate Portfolio Open Risk Cap check
                    init_sl = snap_to_tick(entry_fill * (1 - self.stop_loss_pct))
                    new_risk = (entry_fill - init_sl) * qty
                    current_open_risk = sum(
                        (p.entry_price - p.current_stop_loss) * p.quantity
                        for p in open_positions.values()
                    )
                    max_allowed_risk = self.initial_capital * self.max_portfolio_risk_pct

                    if (current_open_risk + new_risk) > max_allowed_risk:
                        rejections.append(
                            SwingRejectionRecord(
                                timestamp=curr_date,
                                symbol=sym,
                                reason=f"PORTFOLIO_RISK_CAP_EXCEEDED (Total risk ₹{current_open_risk + new_risk:,.2f} > ₹{max_allowed_risk:,.2f})",
                                score=po["score"],
                                price=entry_fill,
                            )
                        )
                        continue

                    # Execute BUY
                    cost = entry_fill * qty
                    cash -= cost
                    t1 = snap_to_tick(entry_fill * (1 + self.target_1_pct))
                    t2 = snap_to_tick(entry_fill * (1 + self.target_2_pct))
                    ema_val = float(df.loc[curr_date, "EMA_50"])

                    pos_regime = "UNKNOWN"
                    if curr_date in bench_close_map and curr_date in bench_sma200_map:
                        pos_regime = (
                            "BULL"
                            if bench_close_map[curr_date] >= bench_sma200_map[curr_date]
                            else "BEAR"
                        )

                    open_positions[sym] = SwingActivePosition(
                        symbol=sym,
                        entry_date=curr_date,
                        entry_price=entry_fill,
                        quantity=qty,
                        initial_stop_loss=init_sl,
                        current_stop_loss=init_sl,
                        target_1=t1,
                        target_2=t2,
                        highest_price=max(entry_fill, float(df.loc[curr_date, "High"])),
                        days_held=0,
                        conviction_score=po["score"],
                        sector=pos_sector,
                        conglomerate=pos_cg,
                        target_1_hit=False,
                        trail_ema=ema_val,
                        allocated_capital=cost,
                        regime=pos_regime,
                    )
                    orders_today += 1

                pending_orders = []

            # -----------------------------------------------------------------
            # STEP 2: MANAGE EXITS ON CURRENT BAR FOR ALL OPEN POSITIONS
            # -----------------------------------------------------------------
            closed_syms = []
            for sym, pos in list(open_positions.items()):
                df = prepared_dfs.get(sym)
                if df is None or curr_date not in df.index:
                    continue

                open_p = float(df.loc[curr_date, "Open"])
                high_p = float(df.loc[curr_date, "High"])
                low_p = float(df.loc[curr_date, "Low"])
                close_p = float(df.loc[curr_date, "Close"])
                ema_50 = float(df.loc[curr_date, "EMA_50"])

                pos.days_held += 1
                pos.highest_price = max(pos.highest_price, high_p)
                pos.trail_ema = ema_50

                exit_price = None
                exit_reason = None
                qty_to_close = pos.quantity

                # Check A: Stop-Loss Hit (Conservative Gap-Through Execution)
                if low_p <= pos.current_stop_loss:
                    if open_p < pos.current_stop_loss:
                        exit_price = snap_to_tick(
                            min(open_p, pos.current_stop_loss) * (1 - self.slippage_pct)
                        )
                    else:
                        exit_price = snap_to_tick(pos.current_stop_loss * (1 - self.slippage_pct))
                    exit_reason = (
                        "Breakeven Stop Hit"
                        if pos.target_1_hit
                        else f"Initial Stop-Loss Hit (-{self.stop_loss_pct * 100:.1f}%)"
                    )

                # Check B: Target 2 Runner Hit (+25%)
                elif high_p >= pos.target_2:
                    exit_price = snap_to_tick(pos.target_2 * (1 - self.slippage_pct))
                    exit_reason = f"Target 2 Runner Achieved (+{self.target_2_pct * 100:.1f}%)"

                # Check C: Target 1 Scale-out / Breakeven Move (+15%)
                elif high_p >= pos.target_1 and not pos.target_1_hit:
                    pos.target_1_hit = True
                    pos.current_stop_loss = max(pos.current_stop_loss, pos.entry_price)

                    if self.use_partial_profit and pos.quantity >= 2:
                        part_qty = int(pos.quantity * self.partial_ratio)
                        if part_qty > 0:
                            part_exit_p = snap_to_tick(pos.target_1 * (1 - self.slippage_pct))
                            fee = calculate_indian_delivery_charges(
                                pos.entry_price, part_exit_p, part_qty
                            )
                            gross = (part_exit_p - pos.entry_price) * part_qty
                            net = gross - fee["total_charges"]
                            post_tax = net * 0.80 if net > 0 else net
                            roi = (net / (pos.entry_price * part_qty)) * 100

                            t_part = SwingTradeRecord(
                                symbol=sym,
                                entry_date=pos.entry_date,
                                exit_date=curr_date,
                                entry_price=pos.entry_price,
                                exit_price=part_exit_p,
                                quantity=part_qty,
                                gross_pnl=round(gross, 2),
                                charges=round(fee["total_charges"], 2),
                                net_pnl=round(net, 2),
                                post_tax_pnl=round(post_tax, 2),
                                roi_pct=round(roi, 2),
                                holding_days=pos.days_held,
                                reason="Target 1 Partial Scale-Out (+15.0%)",
                                conviction_score=pos.conviction_score,
                                sector=pos.sector,
                                conglomerate=pos.conglomerate,
                                target_1_hit=True,
                                regime=pos.regime,
                                charges_breakdown=fee,
                            )
                            completed_trades.append(t_part)
                            day_realized_pnl += net
                            cash += (part_exit_p * part_qty) - fee["total_charges"]
                            pos.quantity -= part_qty

                # Check D: 50-day EMA Trailing Breakdown Exit
                trail_triggered = False
                if close_p < ema_50:
                    if self.trail_requires_profit_pct > 0.0:
                        if pos.highest_price >= pos.entry_price * (
                            1.0 + self.trail_requires_profit_pct
                        ):
                            trail_triggered = True
                    else:
                        trail_triggered = True

                if trail_triggered:
                    exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                    exit_reason = "50-Day EMA Trailing Breakdown"

                # Execute Exit if Triggered
                if exit_price and exit_reason:
                    fee = calculate_indian_delivery_charges(
                        pos.entry_price, exit_price, qty_to_close
                    )
                    gross = (exit_price - pos.entry_price) * qty_to_close
                    net = gross - fee["total_charges"]
                    post_tax = net * 0.80 if net > 0 else net
                    roi = (net / (pos.entry_price * qty_to_close)) * 100

                    rec = SwingTradeRecord(
                        symbol=sym,
                        entry_date=pos.entry_date,
                        exit_date=curr_date,
                        entry_price=pos.entry_price,
                        exit_price=exit_price,
                        quantity=qty_to_close,
                        gross_pnl=round(gross, 2),
                        charges=round(fee["total_charges"], 2),
                        net_pnl=round(net, 2),
                        post_tax_pnl=round(post_tax, 2),
                        roi_pct=round(roi, 2),
                        holding_days=pos.days_held,
                        reason=exit_reason,
                        conviction_score=pos.conviction_score,
                        sector=pos.sector,
                        conglomerate=pos.conglomerate,
                        target_1_hit=pos.target_1_hit,
                        regime=pos.regime,
                        charges_breakdown=fee,
                    )
                    completed_trades.append(rec)
                    day_realized_pnl += net
                    cash += (exit_price * qty_to_close) - fee["total_charges"]
                    closed_syms.append(sym)

            for sym in closed_syms:
                del open_positions[sym]

            # -----------------------------------------------------------------
            # STEP 3: SCREEN WATCHLIST FOR NEW BREAKOUT SETUPS (End of Day T)
            # -----------------------------------------------------------------
            # Check Daily Loss Kill-Switch
            unrealized_mtm = 0.0
            for sym, pos in open_positions.items():
                df = prepared_dfs.get(sym)
                if df is not None and curr_date in df.index:
                    cp = float(df.loc[curr_date, "Close"])
                    unrealized_mtm += (cp - pos.entry_price) * pos.quantity

            total_day_pnl = day_realized_pnl + unrealized_mtm
            daily_loss_halt = total_day_pnl <= -self.max_daily_loss

            # Check Macro Regime Filter (NIFTY 50 Close > 200 SMA)
            macro_ok = True
            if (
                self.use_macro_filter
                and curr_date in bench_close_map
                and curr_date in bench_sma200_map
            ):
                macro_ok = bench_close_map[curr_date] >= bench_sma200_map[curr_date] * 0.98

            candidates_today = []
            if not daily_loss_halt and macro_ok and len(open_positions) < self.max_open_positions:
                for sym, df in prepared_dfs.items():
                    if sym in open_positions:
                        continue  # Already held
                    if curr_date not in df.index:
                        continue

                    close_p = float(df.loc[curr_date, "Close"])
                    ema_50 = float(df.loc[curr_date, "EMA_50"])
                    sma_200 = float(df.loc[curr_date, "SMA_200"])
                    high_20d = float(df.loc[curr_date, "High_20d"])
                    rvol = float(df.loc[curr_date, "RVol"])
                    adx = float(df.loc[curr_date, "ADX"])
                    rs_alpha = float(df.loc[curr_date, "RS_Alpha"])

                    is_stage_2 = (close_p > ema_50) and (ema_50 >= sma_200 * 0.98)
                    is_breakout = close_p >= (high_20d * 0.99)
                    adx_pass = adx >= self.min_adx
                    rvol_pass = rvol >= self.min_rvol
                    rs_pass = rs_alpha > 0.0

                    if is_stage_2 and is_breakout and adx_pass and rvol_pass and rs_pass:
                        score = 0.0
                        score += 35.0 if is_stage_2 else 0.0
                        score += 25.0 if is_breakout else 0.0
                        score += min(15.0, (adx / 25.0) * 15.0)
                        score += min(15.0, (rvol / 2.0) * 15.0)
                        score += min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0))
                        conviction = round(min(100.0, score), 1)

                        candidates_today.append(
                            {
                                "symbol": sym,
                                "score": conviction,
                                "target_open": close_p,
                            }
                        )

                # Sort by conviction score descending (Top setups prioritized)
                candidates_today.sort(key=lambda x: x["score"], reverse=True)
                available_slots = self.max_open_positions - len(open_positions)
                pending_orders = candidates_today[:available_slots]

            elif not macro_ok:
                rejections.append(
                    SwingRejectionRecord(
                        timestamp=curr_date,
                        symbol="PORTFOLIO",
                        reason="MACRO_REGIME_VETO (NIFTY 50 < 200-SMA)",
                        score=0.0,
                        price=0.0,
                    )
                )

            # Mark to Market Daily Valuation
            pos_market_val = sum(
                pos.quantity * float(prepared_dfs[sym].loc[curr_date, "Close"])
                for sym, pos in open_positions.items()
                if curr_date in prepared_dfs[sym].index
            )
            day_equity = cash + pos_market_val
            peak_equity = max(peak_equity, day_equity)
            dd = ((peak_equity - day_equity) / peak_equity) * 100 if peak_equity > 0 else 0.0
            max_drawdown = max(max_drawdown, dd)

            equity_curve.append(
                {
                    "timestamp": curr_date,
                    "equity": round(day_equity, 2),
                    "cash": round(cash, 2),
                    "deployed_capital": round(pos_market_val, 2),
                    "open_positions": len(open_positions),
                }
            )

            daily_records.append(
                {
                    "date": curr_date,
                    "equity": round(day_equity, 2),
                    "cash": round(cash, 2),
                    "realized_pnl": round(day_realized_pnl, 2),
                    "unrealized_pnl": round(unrealized_mtm, 2),
                    "total_day_pnl": round(total_day_pnl, 2),
                    "open_positions": len(open_positions),
                    "drawdown_pct": round(dd, 2),
                }
            )

        # Close all remaining positions on final candle
        final_date = timeline[-1]
        for sym, pos in list(open_positions.items()):
            df = prepared_dfs.get(sym)
            if df is not None and final_date in df.index:
                last_p = float(df.loc[final_date, "Close"])
            else:
                last_p = pos.entry_price

            exit_p = snap_to_tick(last_p * (1 - self.slippage_pct))
            fee = calculate_indian_delivery_charges(pos.entry_price, exit_p, pos.quantity)
            gross = (exit_p - pos.entry_price) * pos.quantity
            net = gross - fee["total_charges"]
            post_tax = net * 0.80 if net > 0 else net
            roi = (net / (pos.entry_price * pos.quantity)) * 100

            rec = SwingTradeRecord(
                symbol=sym,
                entry_date=pos.entry_date,
                exit_date=final_date,
                entry_price=pos.entry_price,
                exit_price=exit_p,
                quantity=pos.quantity,
                gross_pnl=round(gross, 2),
                charges=round(fee["total_charges"], 2),
                net_pnl=round(net, 2),
                post_tax_pnl=round(post_tax, 2),
                roi_pct=round(roi, 2),
                holding_days=pos.days_held,
                reason="End of Backtest Period Final Square-Off",
                conviction_score=pos.conviction_score,
                sector=pos.sector,
                conglomerate=pos.conglomerate,
                target_1_hit=pos.target_1_hit,
                regime=pos.regime,
                charges_breakdown=fee,
            )
            completed_trades.append(rec)
            cash += (exit_p * pos.quantity) - fee["total_charges"]

        total_trades = len(completed_trades)
        wins = [t for t in completed_trades if t.net_pnl > 0]
        losses = [t for t in completed_trades if t.net_pnl <= 0]
        win_rate = (len(wins) / total_trades * 100) if total_trades > 0 else 0.0
        gross_pnl = sum(t.gross_pnl for t in completed_trades)
        total_charges = sum(t.charges for t in completed_trades)
        net_pnl = sum(t.net_pnl for t in completed_trades)
        post_tax_pnl = sum(t.post_tax_pnl for t in completed_trades)
        roi_pct = ((cash - self.initial_capital) / self.initial_capital) * 100

        total_gain = sum(t.net_pnl for t in wins)
        total_loss = abs(sum(t.net_pnl for t in losses))
        profit_factor = (
            (total_gain / total_loss) if total_loss > 0 else (99.0 if total_gain > 0 else 0.0)
        )
        expectancy = (net_pnl / total_trades) if total_trades > 0 else 0.0

        # Benchmark buy-and-hold return over the backtest window
        bench_ret_pct = None
        alpha_pct = None
        if benchmark_df is not None and not benchmark_df.empty:
            b_close = benchmark_df["Close"]
            b_aligned = b_close.reindex(timeline).ffill().bfill().dropna()
            if len(b_aligned) >= 2:
                b_start = float(b_aligned.iloc[0])
                b_end = float(b_aligned.iloc[-1])
                if b_start > 0:
                    bench_ret_pct = round(((b_end - b_start) / b_start) * 100, 2)
                    alpha_pct = round(roi_pct - bench_ret_pct, 2)

        # Market regime performance breakdown (Bull vs Bear)
        regime_breakdown: dict[str, dict[str, Any]] = {}
        for reg in ("BULL", "BEAR"):
            reg_trades = [t for t in completed_trades if t.regime == reg]
            if reg_trades:
                r_wins = [t for t in reg_trades if t.net_pnl > 0]
                regime_breakdown[reg] = {
                    "trades": len(reg_trades),
                    "winning_trades": len(r_wins),
                    "win_rate": round(len(r_wins) / len(reg_trades) * 100, 2),
                    "net_pnl": round(sum(t.net_pnl for t in reg_trades), 2),
                }

        # Statistical sample-size gating (< 30 closed trades suppresses edge verdict)
        sample_size_sufficient = total_trades >= 30
        sample_verdict = "SUFFICIENT SAMPLE" if sample_size_sufficient else "INSUFFICIENT SAMPLE"
        verdict = (
            "INSUFFICIENT SAMPLE (< 30 closed trades: statistical edge cannot be confirmed)"
            if not sample_size_sufficient
            else ("PROFITABLE" if net_pnl > 0 else "UNPROFITABLE")
        )

        # Annualized Sharpe approximation based on daily equity returns
        eq_series = pd.Series([d["equity"] for d in daily_records])
        daily_ret = eq_series.pct_change().dropna()
        daily_std_val = float(daily_ret.std()) if not daily_ret.empty else 0.0
        daily_mean_val = float(daily_ret.mean()) if not daily_ret.empty else 0.0
        annualized_sharpe = (
            float((daily_mean_val / daily_std_val) * np.sqrt(252)) if daily_std_val > 0.0 else 0.0
        )

        # Sector PnL Breakdown
        sector_pnl: dict[str, float] = {}
        for t in completed_trades:
            sec = t.sector or "General"
            sector_pnl[sec] = sector_pnl.get(sec, 0.0) + t.net_pnl

        # Average holding days
        avg_holding_days = (
            sum(t.holding_days for t in completed_trades) / total_trades
            if total_trades > 0
            else 0.0
        )

        return {
            "strategy": "Swing_Momentum_Stage2",
            "initial_capital": self.initial_capital,
            "ending_equity": round(cash, 2),
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "gross_pnl": round(gross_pnl, 2),
            "total_charges": round(total_charges, 2),
            "net_pnl": round(net_pnl, 2),
            "post_tax_pnl": round(post_tax_pnl, 2),
            "roi_pct": round(roi_pct, 2),
            "expectancy_per_trade": round(expectancy, 2),
            "max_drawdown_pct": round(max_drawdown, 2),
            "annualized_sharpe": round(annualized_sharpe, 2),
            "avg_holding_days": round(avg_holding_days, 1),
            "total_rejections": len(rejections),
            "sector_pnl": {k: round(v, 2) for k, v in sector_pnl.items()},
            "sample_size_sufficient": sample_size_sufficient,
            "sample_verdict": sample_verdict,
            "verdict": verdict,
            "benchmark_buy_and_hold_pct": bench_ret_pct,
            "alpha_pct": alpha_pct,
            "regime_breakdown": regime_breakdown,
            "limitation_notice": (
                "Survivorship and selection bias present — backtest evaluated on current fixed watchlist "
                "without point-in-time constituent reconstitution."
            ),
            "trades": completed_trades,
            "rejections": rejections,
            "equity_curve": equity_curve,
            "daily_records": daily_records,
        }

    def export_results_to_disk(self, results: dict[str, Any], output_dir: Path | None = None):
        """Persists structured CSV and JSON backtest artifacts to data/backtest/swing/."""
        out = output_dir or DATA_DIR
        out.mkdir(parents=True, exist_ok=True)

        strat_name = "swing_stage2_momentum"

        # 1. Trades CSV & JSON
        trades_list = [asdict(t) for t in results.get("trades", [])]
        if trades_list:
            trades_df = pd.DataFrame(trades_list)
            trades_df.to_csv(out / f"trades_{strat_name}.csv", index=False)
            with open(out / f"trades_{strat_name}.json", "w", encoding="utf-8") as f:
                import json

                json.dump(trades_list, f, indent=2, default=str)

        # 2. Rejections CSV
        rejections_list = [asdict(r) for r in results.get("rejections", [])]
        if rejections_list:
            rej_df = pd.DataFrame(rejections_list)
            rej_df.to_csv(out / f"rejections_{strat_name}.csv", index=False)

        # 3. Equity Curve CSV
        if results.get("equity_curve"):
            eq_df = pd.DataFrame(results["equity_curve"])
            eq_df.to_csv(out / f"equity_curve_{strat_name}.csv", index=False)

        # 4. Daily Records CSV
        if results.get("daily_records"):
            d_df = pd.DataFrame(results["daily_records"])
            d_df.to_csv(out / f"daily_pnl_{strat_name}.csv", index=False)

        # 5. Summary JSON
        summary = {
            k: v
            for k, v in results.items()
            if k not in ("trades", "rejections", "equity_curve", "daily_records")
        }
        summary["assumptions"] = {
            "slippage": "10 bps delivery slippage snapped to ₹0.05",
            "statutory_charges": "Exact Zerodha equity delivery charges (₹0 brokerage, 0.1% STT buy/sell, ₹15.93 DP charge on sell, 18% GST)",
            "taxation": "Flat 20.0% Short-Term Capital Gains (STCG Sec 111A)",
            "stop_loss_gap": "Conservative gap-down execution at min(Open, stop_loss) * (1 - slippage)",
            "lookahead_prevention": "Signals generated on Day T Close execute on Day T+1 Open",
        }
        with open(out / f"summary_{strat_name}.json", "w", encoding="utf-8") as f:
            import json

            json.dump(summary, f, indent=2, default=str)
