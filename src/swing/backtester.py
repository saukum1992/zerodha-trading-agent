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

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytz

from src.common import config
from src.common.events import get_conglomerate_group
from src.common.indicators import calculate_adx, calculate_clenow_momentum, calculate_rsi
from src.common.order_manager import snap_to_tick
from src.swing.portfolio_manager import calculate_indian_delivery_charges
from src.swing.position_review import evaluate_daily_position_health

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "backtest" / "swing"


def get_stock_sector(symbol: str) -> str:
    """Returns industry sector from KNOWN_SECTOR_MAP or watchlist sector map."""
    clean = symbol.upper().strip()
    sec = getattr(config, "KNOWN_SECTOR_MAP", {}).get(clean)
    if sec and sec != "General":
        return sec
    w_map = getattr(config, "load_watchlist_sectors", lambda: {})()
    return w_map.get(clean) or sec or "General"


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
    strategy: str = "STAGE2_BREAKOUT"
    position_id: str = ""

    @property
    def pnl(self) -> float:
        return self.net_pnl


@dataclass
class SwingPositionRecord:
    """Position-level trade record aggregating all exit legs of a single entry."""

    position_id: str
    symbol: str
    entry_date: Any
    exit_date: Any
    entry_price: float
    avg_exit_price: float
    entry_quantity: int
    leg_count: int
    gross_pnl: float
    charges: float
    net_pnl: float
    post_tax_pnl: float
    roi_pct: float
    holding_days: int
    reason: str
    conviction_score: float = 0.0
    sector: str = ""
    conglomerate: str | None = None
    target_1_hit: bool = False
    regime: str = "UNKNOWN"
    strategy: str = "STAGE2_BREAKOUT"
    legs: list[SwingTradeRecord] = field(default_factory=list)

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
    strategy: str = "STAGE2_BREAKOUT"
    position_id: str = ""
    entry_quantity: int = 0
    weak_streak: int = 0
    bars_held: int = 0


def compute_advanced_institutional_metrics(
    completed_trades: list[SwingTradeRecord],
    daily_records: list[dict[str, Any]],
    initial_capital: float,
    cash: float,
    max_drawdown: float,
    timeline: list[Any],
    post_tax_pnl: float | None = None,
) -> dict[str, Any]:
    """
    Computes institutional risk, performance, and ruin statistics:
      - Annualized Sortino Ratio (downside risk deviation)
      - Calmar Ratio (CAGR / Max Drawdown)
      - Compound Annual Growth Rate (CAGR)
      - Post-Tax Annualized XIRR (20% STCG Section 111A)
      - Max Underwater Duration (Calendar days below high-water mark)
      - Max Consecutive Losses & Wins
      - Payoff Ratio (Avg Win / Avg Loss)
      - Recovery Factor (Net Profit / Rupee Drawdown)
    """
    _total_trades = len(completed_trades)
    wins = [t for t in completed_trades if t.net_pnl > 0]
    losses = [t for t in completed_trades if t.net_pnl <= 0]
    total_gain = sum(t.net_pnl for t in wins)
    total_loss = abs(sum(t.net_pnl for t in losses))
    net_pnl = sum(t.net_pnl for t in completed_trades)

    # 1. Daily return stats
    eq_series = (
        pd.Series([d["equity"] for d in daily_records])
        if daily_records
        else pd.Series([initial_capital])
    )
    daily_ret = eq_series.pct_change().dropna()
    daily_mean = float(daily_ret.mean()) if not daily_ret.empty else 0.0
    daily_std = float(daily_ret.std()) if not daily_ret.empty else 0.0
    annualized_sharpe = float((daily_mean / daily_std) * np.sqrt(252)) if daily_std > 0.0 else 0.0

    # 2. Sortino Ratio (downside deviation)
    neg_ret = daily_ret[daily_ret < 0]
    downside_std = float(neg_ret.std()) if not neg_ret.empty and len(neg_ret) > 1 else 0.0
    annualized_sortino = (
        float((daily_mean / downside_std) * np.sqrt(252))
        if downside_std > 0.0
        else (annualized_sharpe if daily_mean > 0 else 0.0)
    )

    # 3. CAGR, Post-Tax XIRR & Calmar Ratio
    if len(timeline) > 1:
        n_days = max((pd.Timestamp(timeline[-1]) - pd.Timestamp(timeline[0])).days, 1)
    else:
        n_days = max(len(daily_records), 1)
    years = max(n_days / 365.25, 0.1)
    cagr_pct = (
        float((((cash / initial_capital) ** (1.0 / years)) - 1.0) * 100.0) if cash > 0 else -100.0
    )
    post_tax_val = (
        post_tax_pnl if post_tax_pnl is not None else (net_pnl * 0.80 if net_pnl > 0 else net_pnl)
    )
    post_tax_end_val = initial_capital + post_tax_val
    post_tax_xirr_pct = (
        float((((post_tax_end_val / initial_capital) ** (1.0 / years)) - 1.0) * 100.0)
        if post_tax_end_val > 0 and initial_capital > 0
        else -100.0
    )
    calmar_ratio = float(cagr_pct / max_drawdown) if max_drawdown > 0 else 0.0

    # 4. Max Underwater Duration (calendar days below equity peak)
    max_underwater_days = 0
    if daily_records:
        first_dt = daily_records[0].get("timestamp") or daily_records[0].get("date")
        peak_date = pd.Timestamp(first_dt) if first_dt is not None else pd.Timestamp.now()
        peak_val = initial_capital
        for d in daily_records:
            curr_dt_val = d.get("timestamp") or d.get("date")
            dt = pd.Timestamp(curr_dt_val) if curr_dt_val is not None else peak_date
            eq = d["equity"]
            if eq >= peak_val:
                peak_val = eq
                peak_date = dt
            else:
                curr_uw = (dt - peak_date).days
                if curr_uw > max_underwater_days:
                    max_underwater_days = curr_uw

    # 5. Consecutive Wins and Losses
    max_consec_losses = 0
    max_consec_wins = 0
    curr_l = 0
    curr_w = 0
    for t in completed_trades:
        if t.net_pnl > 0:
            curr_w += 1
            curr_l = 0
            if curr_w > max_consec_wins:
                max_consec_wins = curr_w
        else:
            curr_l += 1
            curr_w = 0
            if curr_l > max_consec_losses:
                max_consec_losses = curr_l

    # 6. Payoff Ratio & Recovery Factor
    avg_win = (total_gain / len(wins)) if wins else 0.0
    avg_loss = (total_loss / len(losses)) if losses else 0.0
    payoff_ratio = (avg_win / avg_loss) if avg_loss > 0 else 0.0
    max_dd_rupees = initial_capital * (max_drawdown / 100.0)
    recovery_factor = (net_pnl / max_dd_rupees) if max_dd_rupees > 0 else 0.0

    return {
        "annualized_sharpe": round(annualized_sharpe, 2),
        "annualized_sortino": round(annualized_sortino, 2),
        "cagr_pct": round(cagr_pct, 2),
        "post_tax_xirr_pct": round(post_tax_xirr_pct, 2),
        "calmar_ratio": round(calmar_ratio, 2),
        "max_underwater_days": int(max_underwater_days),
        "max_consecutive_losses": int(max_consec_losses),
        "max_consecutive_wins": int(max_consec_wins),
        "payoff_ratio": round(payoff_ratio, 2),
        "recovery_factor": round(recovery_factor, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
    }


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
        trail_requires_profit_pct: float | None = None,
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
        strategy_type: str | None = None,
        min_dist_to_52w_high_pct: float | None = None,
        min_dist_from_52w_low_pct: float | None = None,
        sma_200_slope_positive: bool | None = None,
        min_daily_turnover_cr: float | None = None,
        max_holding_days: int | None = None,
        rsi2_entry_threshold: float | None = None,
        rsi2_exit_threshold: float | None = None,
        rsi2_sma_exit_period: int | None = None,
        rsi2_max_holding_days: int | None = None,
        max_extension_pct: float | None = None,
    ):
        self.initial_capital = float(initial_capital)
        self.trail_ema_period = int(trail_ema_period)
        self.trail_requires_profit_pct = float(
            trail_requires_profit_pct
            if trail_requires_profit_pct is not None
            else getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.04)
        )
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

        self.strategy_type = (
            (strategy_type or getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT"))
            .upper()
            .strip()
        )
        self.min_dist_to_52w_high_pct = float(
            min_dist_to_52w_high_pct
            if min_dist_to_52w_high_pct is not None
            else getattr(config, "SWING_MIN_DIST_TO_52W_HIGH_PCT", 0.80)
        )
        self.min_dist_from_52w_low_pct = float(
            min_dist_from_52w_low_pct
            if min_dist_from_52w_low_pct is not None
            else getattr(config, "SWING_MIN_DIST_FROM_52W_LOW_PCT", 0.15)
        )
        self.sma_200_slope_positive = bool(
            sma_200_slope_positive
            if sma_200_slope_positive is not None
            else getattr(config, "SWING_SMA_200_SLOPE_POSITIVE", True)
        )
        self.min_daily_turnover_cr = float(
            min_daily_turnover_cr
            if min_daily_turnover_cr is not None
            else getattr(config, "SWING_MIN_DAILY_TURNOVER_CR", 1.0)
        )
        self.max_holding_days = int(
            max_holding_days
            if max_holding_days is not None
            else getattr(config, "SWING_MAX_HOLDING_DAYS", 30)
        )
        self.failure_stop_days = int(getattr(config, "SWING_FAILURE_STOP_DAYS", 6))
        self.time_stop_mode = str(getattr(config, "SWING_TIME_STOP_MODE", "fixed")).lower()
        self.review_grace_bars = int(getattr(config, "SWING_REVIEW_GRACE_BARS", 3))
        self.review_structure_ema = int(getattr(config, "SWING_REVIEW_STRUCTURE_EMA", 20))
        self.review_atr_pace_mult = float(getattr(config, "SWING_REVIEW_ATR_PACE_MULT", 0.5))
        self.review_exit_score_threshold = float(
            getattr(config, "SWING_REVIEW_EXIT_SCORE_THRESHOLD", 60.0)
        )
        self.review_exit_confirm_days = int(getattr(config, "SWING_REVIEW_EXIT_CONFIRM_DAYS", 2))
        self.sector_blacklist = list(getattr(config, "SECTOR_BLACKLIST", []))
        self.max_extension_pct = float(
            max_extension_pct
            if max_extension_pct is not None
            else getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10)
        )
        self.rsi2_entry_threshold = float(
            rsi2_entry_threshold
            if rsi2_entry_threshold is not None
            else getattr(config, "SWING_RSI2_ENTRY_THRESHOLD", 10.0)
        )
        self.rsi2_exit_threshold = float(
            rsi2_exit_threshold
            if rsi2_exit_threshold is not None
            else getattr(config, "SWING_RSI2_EXIT_THRESHOLD", 70.0)
        )
        self.rsi2_sma_exit_period = int(
            rsi2_sma_exit_period
            if rsi2_sma_exit_period is not None
            else getattr(config, "SWING_RSI2_SMA_EXIT_PERIOD", 5)
        )
        self.rsi2_max_holding_days = int(
            rsi2_max_holding_days
            if rsi2_max_holding_days is not None
            else getattr(config, "SWING_RSI2_MAX_HOLDING_DAYS", 7)
        )

    def prepare_indicators(
        self, df: pd.DataFrame, benchmark_df: pd.DataFrame | None = None
    ) -> pd.DataFrame:
        """Precomputes all indicators needed for Stage 2 momentum and Connors RSI-2."""
        data = df.copy()
        close = data["Close"]
        high = data["High"]
        low = data["Low"]
        volume = data["Volume"]

        # 50 EMA & 200 SMA (Strict 200-day rolling mean without silent truncation)
        data["EMA_20"] = close.ewm(span=20, adjust=False).mean()
        data["EMA_20_5d_ago"] = data["EMA_20"].shift(5)
        data["EMA_50"] = close.ewm(span=self.trail_ema_period, adjust=False).mean()
        data["EMA_REVIEW"] = close.ewm(span=self.review_structure_ema, adjust=False).mean()
        data["SMA_200"] = close.rolling(200).mean()

        # Andreas Clenow Momentum Score (annualized exp. regression slope * R^2)
        clenow_win = int(getattr(config, "SWING_CLENOW_WINDOW", 90))
        data["Clenow_Score"] = calculate_clenow_momentum(close, window=clenow_win)

        # Bar range & 10-day average range for VCP tightness detection
        bar_range = (high - low).replace(0.0, np.nan)
        data["Range"] = bar_range
        data["Avg_Range_10d"] = bar_range.rolling(10, min_periods=5).mean().shift(1)
        data["Prev_Close"] = close.shift(1)

        # 5-day SMA & RSI(2) for Connors Mean-Reversion
        data["SMA_5"] = close.rolling(self.rsi2_sma_exit_period).mean()
        data["RSI_2"] = calculate_rsi(data, period=2)

        # 20-Day High (Breakout Level) computed on prior bars to avoid lookahead
        data["High_20d"] = high.rolling(20, min_periods=5).max().shift(1)

        # 50-Day Volume SMA & RVol
        data["Vol_SMA_50"] = volume.rolling(50, min_periods=5).mean().shift(1)
        data["RVol"] = np.where(data["Vol_SMA_50"] > 0, data["Volume"] / data["Vol_SMA_50"], 1.0)

        # ADX(14)
        adx_series = calculate_adx(data, period=14)
        data["ADX"] = adx_series

        # Minervini 52-Week High & Low proximity (using rolling 250 bars shifted by 1)
        data["High_52w"] = high.rolling(250, min_periods=20).max().shift(1)
        data["Low_52w"] = low.rolling(250, min_periods=20).min().shift(1)

        # 200-Day SMA Slope (20 sessions ago)
        data["SMA_200_20d_ago"] = data["SMA_200"].shift(20)

        # 20-Day Daily Turnover in INR
        data["Turnover_20d"] = (close * volume).rolling(20, min_periods=5).mean()

        # ATR(14) for volatility-adaptive trailing runner stops
        tr1 = high - low
        tr2 = (high - close.shift(1)).abs()
        tr3 = (low - close.shift(1)).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        data["ATR_14"] = tr.rolling(14, min_periods=5).mean()

        # RS Alpha vs Benchmark (60-day window)
        if benchmark_df is not None and not benchmark_df.empty:
            bench_aligned = benchmark_df.reindex(data.index).ffill()
            stock_ret = close.pct_change(60) * 100
            bench_ret = bench_aligned["Close"].pct_change(60) * 100
            data["RS_Alpha"] = (stock_ret - bench_ret).fillna(0.0)
        else:
            data["RS_Alpha"] = 0.0  # Fail closed if benchmark unavailable (matches live engine)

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
        signal_strat = "STAGE2_BREAKOUT"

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
        volumes = data["Volume"].values if "Volume" in data.columns else np.zeros(n)
        ema_50s = data["EMA_50"].values
        ema_reviews = data["EMA_REVIEW"].values
        atr_14s = data["ATR_14"].values
        sma_200s = data["SMA_200"].values
        sma_5s = data["SMA_5"].values
        rsi_2s = data["RSI_2"].values
        high_20ds = data["High_20d"].values
        rvols = data["RVol"].values
        adxs = data["ADX"].values
        rs_alphas = data["RS_Alpha"].values
        high_52ws = data["High_52w"].values
        low_52ws = data["Low_52w"].values
        sma_200_20d_agos = data["SMA_200_20d_ago"].values
        turnover_20ds = data["Turnover_20d"].values
        atr_14s = data["ATR_14"].values if "ATR_14" in data.columns else np.zeros(n)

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
            sma_5 = float(sma_5s[i]) if not np.isnan(sma_5s[i]) else close_p
            rsi2 = float(rsi_2s[i]) if not np.isnan(rsi_2s[i]) else 50.0
            high_20d = float(high_20ds[i]) if not np.isnan(high_20ds[i]) else high_p
            rvol = float(rvols[i]) if not np.isnan(rvols[i]) else 1.0
            adx = float(adxs[i]) if not np.isnan(adxs[i]) else 20.0
            rs_alpha = float(rs_alphas[i]) if not np.isnan(rs_alphas[i]) else 0.0
            high_52w = float(high_52ws[i]) if not np.isnan(high_52ws[i]) else high_p
            low_52w = float(low_52ws[i]) if not np.isnan(low_52ws[i]) else low_p
            sma_200_20d_ago = (
                float(sma_200_20d_agos[i]) if not np.isnan(sma_200_20d_agos[i]) else sma_200
            )
            turnover_20d = float(turnover_20ds[i]) if not np.isnan(turnover_20ds[i]) else 0.0

            # -----------------------------------------------------------------
            # 1. EXECUTE PENDING ENTRY FROM PRIOR BAR SIGNAL (Next-Day Open Fill)
            # -----------------------------------------------------------------
            if pending_signal and position is None:
                # Circuit Lock Check (Frozen in circuit: zero liquidity / no counterparty)
                if (open_p == high_p == low_p == close_p) or (high_p == low_p):
                    pending_signal = False
                    signal_strat = None
                    continue

                entry_fill = snap_to_tick(open_p * (1 + self.slippage_pct))
                score_val = float(signal_score) if signal_score > 0 else 70.0
                risk_pct = 0.018 if score_val >= 85.0 else 0.012
                risk_budget = self.initial_capital * risk_pct
                sl_ratio = (
                    min(self.stop_loss_pct, 0.05)
                    if signal_strat == "RSI2_MEAN_REVERSION"
                    else self.stop_loss_pct
                )
                risk_per_share = entry_fill * sl_ratio
                risk_qty = int(risk_budget // risk_per_share) if risk_per_share > 0 else 1

                alloc_pct = 0.30 if score_val >= 85.0 else 0.20
                alloc_budget = min(cash, self.initial_capital * alloc_pct)
                cap_qty = int(alloc_budget // entry_fill)
                qty = min(risk_qty, cap_qty) if risk_qty > 0 else cap_qty

                # Liquidity & Volume Participation Cap (Max 2% of day volume)
                day_vol = float(volumes[i]) if not np.isnan(volumes[i]) else 0.0
                if day_vol > 0:
                    max_allowed_qty = int(day_vol * 0.02)
                    if max_allowed_qty > 0 and qty > max_allowed_qty:
                        qty = max_allowed_qty

                if qty > 0:
                    if signal_strat == "RSI2_MEAN_REVERSION":
                        init_sl = snap_to_tick(entry_fill * (1 - min(self.stop_loss_pct, 0.05)))
                        t1 = snap_to_tick(entry_fill * 1.05)
                        t2 = snap_to_tick(entry_fill * 1.08)
                    else:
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
                        strategy=signal_strat,
                    )
                pending_signal = False

            # -----------------------------------------------------------------
            # 2. EVALUATE EXITS ON CURRENT BAR FOR ACTIVE POSITION
            # -----------------------------------------------------------------
            if position is not None:
                pos_strat = position.strategy
                position.days_held += 1
                position.highest_price = max(position.highest_price, high_p)
                position.trail_ema = ema_50

                exit_price = None
                exit_reason = None
                qty_to_close = position.quantity

                if pos_strat == "RSI2_MEAN_REVERSION":
                    # Strategy 2: Connors RSI(2) Exits
                    if low_p <= position.current_stop_loss:
                        if open_p < position.current_stop_loss:
                            exit_price = snap_to_tick(
                                min(open_p, position.current_stop_loss) * (1 - self.slippage_pct)
                            )
                        else:
                            exit_price = snap_to_tick(
                                position.current_stop_loss * (1 - self.slippage_pct)
                            )
                        exit_reason = f"RSI(2) Stop-Loss Hit (₹{exit_price:,.2f} <= ₹{position.current_stop_loss:,.2f})"
                    elif close_p >= sma_5:
                        exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                        exit_reason = f"RSI(2) Mean-Reversion Target Hit (Close ₹{close_p:,.2f} >= 5-SMA ₹{sma_5:,.2f})"
                    elif rsi2 >= self.rsi2_exit_threshold:
                        exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                        exit_reason = f"RSI(2) Overbought Target Hit (RSI(2) {rsi2:.1f} >= {self.rsi2_exit_threshold:.1f})"
                    elif (
                        self.rsi2_max_holding_days > 0
                        and position.days_held >= self.rsi2_max_holding_days
                    ):
                        exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                        exit_reason = f"RSI(2) Time-Stop Hit (Held {position.days_held}d >= {self.rsi2_max_holding_days}d)"
                else:
                    # Strategy 1 & 4: Breakout & Sector Rotation Exits
                    atr_val = (
                        float(atr_14s[i])
                        if not np.isnan(atr_14s[i]) and atr_14s[i] > 0
                        else (position.entry_price * 0.02)
                    )
                    # Ratchet Stop to Breakeven (+ charges buffer) once peak gain hits configured trigger
                    _be_trig = float(getattr(config, "SWING_BREAKEVEN_TRIGGER_PCT", 0.04))
                    _be_buf = float(getattr(config, "SWING_BREAKEVEN_BUFFER_PCT", 0.0035))
                    if position.highest_price >= position.entry_price * (1.0 + _be_trig):
                        position.current_stop_loss = max(
                            position.current_stop_loss,
                            snap_to_tick(position.entry_price * (1.0 + _be_buf)),
                        )

                    # Update Trailing ATR Runner stop for the runner after Target 1 is locked
                    if position.target_1_hit:
                        atr_trail = snap_to_tick(position.highest_price - (2.5 * atr_val))
                        position.current_stop_loss = max(position.current_stop_loss, atr_trail)
                        # Option A: Dynamic Profit Ratchet (Lock in +8.0% gain once runner reaches >= +12.0%)
                        if position.highest_price >= position.entry_price * 1.12:
                            position.current_stop_loss = max(
                                position.current_stop_loss,
                                snap_to_tick(position.entry_price * 1.08),
                            )

                    # Check A: Target 2 Runner Hit
                    if high_p >= position.target_2:
                        exit_price = snap_to_tick(position.target_2 * (1 - self.slippage_pct))
                        exit_reason = f"Target 2 Runner Achieved (+{self.target_2_pct * 100:.1f}%)"

                    # Check B: Stop-Loss Hit (Initial SL, Breakeven SL, or Trailing ATR Stop)
                    elif low_p <= position.current_stop_loss:
                        if open_p < position.current_stop_loss:
                            exit_price = snap_to_tick(
                                min(open_p, position.current_stop_loss) * (1 - self.slippage_pct)
                            )
                        else:
                            exit_price = snap_to_tick(
                                position.current_stop_loss * (1 - self.slippage_pct)
                            )
                        if position.target_1_hit:
                            exit_reason = "Trailing ATR Runner Stop Hit"
                        elif position.current_stop_loss >= position.entry_price:
                            exit_reason = "Breakeven Trailing Stop Hit"
                        else:
                            exit_reason = (
                                f"Initial Stop-Loss Hit (-{self.stop_loss_pct * 100:.1f}%)"
                            )

                    # Check C: Target 1 Scale-Out / Breakeven Stop Adjustment (+15%)
                    elif high_p >= position.target_1 and not position.target_1_hit:
                        position.target_1_hit = True
                        position.current_stop_loss = max(
                            position.current_stop_loss, position.entry_price
                        )

                        if self.use_partial_profit and position.quantity >= 2:
                            part_qty = int(position.quantity * self.partial_ratio)
                            if part_qty > 0:
                                part_exit_p = snap_to_tick(
                                    position.target_1 * (1 - self.slippage_pct)
                                )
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
                                    reason=f"Target 1 Partial Scale-Out (+{self.target_1_pct * 100:.1f}%)",
                                    conviction_score=position.conviction_score,
                                    sector=position.sector,
                                    conglomerate=position.conglomerate,
                                    target_1_hit=True,
                                    regime=position.regime,
                                    charges_breakdown=fee,
                                    strategy=pos_strat,
                                    position_id=position.position_id,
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
                    elif self.time_stop_mode == "dynamic":
                        position.bars_held += 1
                        rev_ema = float(ema_reviews[i]) if not np.isnan(ema_reviews[i]) else close_p
                        rev_atr = (
                            float(atr_14s[i])
                            if not np.isnan(atr_14s[i]) and atr_14s[i] > 0
                            else (position.entry_price * 0.02)
                        )
                        rev_adx = float(adxs[i]) if not np.isnan(adxs[i]) else 0.0
                        rev = evaluate_daily_position_health(
                            entry_price=position.entry_price,
                            close_price=close_p,
                            bars_held=position.bars_held,
                            target_1_hit=position.target_1_hit,
                            structure_ema=rev_ema,
                            atr=rev_atr,
                            adx=rev_adx,
                            prev_weak_streak=position.weak_streak,
                            grace_bars=self.review_grace_bars,
                            atr_pace_mult=self.review_atr_pace_mult,
                            exit_score_threshold=self.review_exit_score_threshold,
                            exit_confirm_days=self.review_exit_confirm_days,
                        )
                        position.weak_streak = rev.weak_streak
                        if rev.should_exit:
                            exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                            exit_reason = rev.reason
                    elif (
                        self.failure_stop_days > 0
                        and position.days_held >= self.failure_stop_days
                        and not position.target_1_hit
                        and close_p < position.entry_price
                    ):
                        exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                        exit_reason = (
                            f"Breakout Failure Stop Hit "
                            f"(Held {position.days_held}d >= {self.failure_stop_days}d with return < 0.0%)"
                        )
                    elif (
                        self.max_holding_days > 0
                        and position.days_held >= self.max_holding_days
                        and not position.target_1_hit
                        and close_p < position.entry_price * 1.05
                    ):
                        exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                        exit_reason = f"Stagnant Time-Stop Hit (Held {position.days_held}d >= {self.max_holding_days}d with return < 5%)"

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
                        strategy=pos_strat,
                        position_id=position.position_id,
                    )
                    trades.append(rec)
                    cash += (exit_price * qty_to_close) - fee["total_charges"]
                    position = None

            # -----------------------------------------------------------------
            # 3. EVALUATE ENTRY SIGNAL ON COMPLETED BAR
            # -----------------------------------------------------------------
            if position is None and not pending_signal:
                is_stage_2 = (close_p > ema_50) and (ema_50 >= sma_200 * 0.98)
                is_breakout = close_p >= (high_20d * 0.99)
                adx_pass = adx >= self.min_adx
                rvol_pass = rvol >= self.min_rvol
                rs_pass = rs_alpha > 0.0

                h_52w_val = high_52w if high_52w > 0 else close_p
                l_52w_val = low_52w if low_52w > 0 else close_p
                within_52w_high = (close_p / h_52w_val) >= self.min_dist_to_52w_high_pct
                above_52w_low = (
                    (close_p - l_52w_val) / l_52w_val
                ) >= self.min_dist_from_52w_low_pct

                if self.sma_200_slope_positive and sma_200_20d_ago > 0:
                    sma_200_slope_pass = sma_200 >= sma_200_20d_ago * 0.995
                else:
                    sma_200_slope_pass = True

                turnover_floor = self.min_daily_turnover_cr * 10_000_000.0
                turnover_pass = turnover_20d >= turnover_floor if turnover_20d > 0 else True
                extension_pass = close_p <= (ema_50 * (1.0 + self.max_extension_pct))

                qualifies_breakout = (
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
                )

                is_rsi2 = (
                    (close_p > sma_200)
                    and (close_p < sma_5)
                    and (rsi2 <= self.rsi2_entry_threshold)
                    and turnover_pass
                )

                ema_20 = float(data["EMA_20"].iloc[i]) if "EMA_20" in data.columns else close_p
                ema_20_5d_ago = (
                    float(data["EMA_20_5d_ago"].iloc[i])
                    if "EMA_20_5d_ago" in data.columns
                    and not np.isnan(data["EMA_20_5d_ago"].iloc[i])
                    else ema_20
                )
                bar_range = (
                    float(data["Range"].iloc[i])
                    if "Range" in data.columns and not np.isnan(data["Range"].iloc[i])
                    else 0.0
                )
                avg_range_10d = (
                    float(data["Avg_Range_10d"].iloc[i])
                    if "Avg_Range_10d" in data.columns
                    and not np.isnan(data["Avg_Range_10d"].iloc[i])
                    else bar_range
                )
                prev_close = (
                    float(data["Prev_Close"].iloc[i])
                    if "Prev_Close" in data.columns and not np.isnan(data["Prev_Close"].iloc[i])
                    else close_p
                )
                ema_20_rising = ema_20 >= ema_20_5d_ago * 0.998
                ema_20_dist_pct = ((close_p / ema_20) - 1.0) if ema_20 > 0 else 1.0
                pullback_to_ema20_pass = -0.015 <= ema_20_dist_pct <= 0.03
                is_vcp_tight = avg_range_10d > 0 and bar_range <= avg_range_10d * 0.90
                is_pullback_vcp = (
                    is_stage_2
                    and sma_200_slope_pass
                    and turnover_pass
                    and rs_pass
                    and adx_pass
                    and ema_20_rising
                    and pullback_to_ema20_pass
                    and is_vcp_tight
                    and (close_p > prev_close)
                )

                if self.strategy_type == "STAGE2_BREAKOUT" and qualifies_breakout:
                    score = 0.0
                    score += 30.0 if is_stage_2 else 0.0
                    score += 20.0 if is_breakout else 0.0
                    score += min(15.0, (adx / 25.0) * 15.0) if adx_pass else 5.0
                    score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
                    score += min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
                    if within_52w_high and above_52w_low:
                        score += 5.0
                    if sma_200_slope_pass:
                        score += 5.0
                    signal_score = round(min(100.0, score), 1)
                    signal_strat = "STAGE2_BREAKOUT"
                    pending_signal = True

                elif self.strategy_type == "STAGE2_PULLBACK_VCP" and is_pullback_vcp:
                    score = 0.0
                    score += 30.0 if is_stage_2 else 0.0
                    score += 15.0
                    score += min(15.0, (adx / 25.0) * 15.0) if adx_pass else 5.0
                    score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
                    score += min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
                    if within_52w_high and above_52w_low:
                        score += 5.0
                    if sma_200_slope_pass:
                        score += 5.0
                    signal_score = round(min(100.0, score), 1)
                    signal_strat = "STAGE2_PULLBACK_VCP"
                    pending_signal = True

                elif self.strategy_type == "RSI2_MEAN_REVERSION" and is_rsi2:
                    sma_dist = ((close_p - sma_200) / sma_200) * 50.0
                    rsi_bonus = max(0.0, (10.0 - rsi2)) * 3.0
                    signal_score = round(min(100.0, 50.0 + rsi_bonus + min(20.0, sma_dist)), 1)
                    signal_strat = "RSI2_MEAN_REVERSION"
                    pending_signal = True

                elif self.strategy_type in ("SECTOR_ROTATION", "MULTI_STRATEGY"):
                    if self.strategy_type == "MULTI_STRATEGY" and is_rsi2:
                        sma_dist = ((close_p - sma_200) / sma_200) * 50.0
                        rsi_bonus = max(0.0, (10.0 - rsi2)) * 3.0
                        signal_score = round(min(100.0, 50.0 + rsi_bonus + min(20.0, sma_dist)), 1)
                        signal_strat = "RSI2_MEAN_REVERSION"
                        pending_signal = True
                    elif qualifies_breakout:
                        score = 0.0
                        score += 30.0 if is_stage_2 else 0.0
                        score += 20.0 if is_breakout else 0.0
                        score += min(15.0, (adx / 25.0) * 15.0) if adx_pass else 5.0
                        score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
                        score += min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
                        if within_52w_high and above_52w_low:
                            score += 5.0
                        if sma_200_slope_pass:
                            score += 5.0
                        signal_score = round(min(100.0, score), 1)
                        signal_strat = (
                            "SECTOR_ROTATION"
                            if self.strategy_type == "SECTOR_ROTATION"
                            else "STAGE2_BREAKOUT"
                        )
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
                strategy=position.strategy,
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
        post_tax_pnl = net_pnl * 0.80 if net_pnl > 0 else net_pnl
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

        inst_metrics = compute_advanced_institutional_metrics(
            completed_trades=trades,
            daily_records=equity_curve,
            initial_capital=self.initial_capital,
            cash=cash,
            max_drawdown=max_dd,
            timeline=dates,
            post_tax_pnl=post_tax_pnl,
        )

        return {
            "symbol": clean_sym,
            "strategy": self.strategy_type,
            "strategy_type": self.strategy_type,
            "initial_capital": self.initial_capital,
            "ending_equity": round(cash, 2),
            "total_trades": total_trades,
            "trades": trades,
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
            "annualized_sharpe": inst_metrics["annualized_sharpe"],
            "annualized_sortino": inst_metrics["annualized_sortino"],
            "cagr_pct": inst_metrics["cagr_pct"],
            "post_tax_xirr_pct": inst_metrics["post_tax_xirr_pct"],
            "calmar_ratio": inst_metrics["calmar_ratio"],
            "max_underwater_days": inst_metrics["max_underwater_days"],
            "max_consecutive_losses": inst_metrics["max_consecutive_losses"],
            "max_consecutive_wins": inst_metrics["max_consecutive_wins"],
            "payoff_ratio": inst_metrics["payoff_ratio"],
            "recovery_factor": inst_metrics["recovery_factor"],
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
      - Macro regime filter (NIFTY_SMA200, HYBRID_VOL_SMA200, REALIZED_VOL, HALF_SIZE_WEAK, BREADTH_50DMA)
      - Optional compounding slot_cap & risk budget (compound_sizing=True)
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
        trail_requires_profit_pct: float | None = None,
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
        strategy_type: str | None = None,
        min_dist_to_52w_high_pct: float | None = None,
        min_dist_from_52w_low_pct: float | None = None,
        sma_200_slope_positive: bool | None = None,
        min_daily_turnover_cr: float | None = None,
        max_holding_days: int | None = None,
        rsi2_entry_threshold: float | None = None,
        rsi2_exit_threshold: float | None = None,
        rsi2_sma_exit_period: int | None = None,
        rsi2_max_holding_days: int | None = None,
        sector_rotation_top_n: int | None = None,
        sector_rotation_min_rs: float | None = None,
        max_extension_pct: float | None = None,
        min_conviction_score: float = 0.0,
        min_position_notional: float = 0.0,
        risk_pct_override: float | None = None,
        require_positive_rs: bool = True,
        require_stage2: bool = True,
        require_breakout: bool = True,
        require_sector_rs: bool = True,
        require_extension_cap: bool = True,
        regime_mode: str = "NIFTY_SMA200",
        breadth_threshold: float = 0.50,
        vol_threshold_pct: float = 18.0,
        high_vol_cap_pct: float = 22.0,
        weak_size_mult: float = 0.50,
        compound_sizing: bool = False,
        exit_mode: str = "DEFAULT",
        atr_trail_mult: float = 2.5,
        pit_eligible_symbols_by_date: dict[Any, set[str]] | None = None,
    ):
        self.initial_capital = float(initial_capital)
        self.max_open_positions = int(max_open_positions)
        self.max_allocation_per_stock = float(max_allocation_per_stock)
        self.max_sector_allocation = int(max_sector_allocation)
        self.max_conglomerate_allocation = int(max_conglomerate_allocation)
        self.max_portfolio_risk_pct = float(max_portfolio_risk_pct)
        self.max_daily_loss = float(max_daily_loss)
        self.trail_ema_period = int(trail_ema_period)
        self.trail_requires_profit_pct = float(
            trail_requires_profit_pct
            if trail_requires_profit_pct is not None
            else getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.04)
        )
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
        self.min_conviction_score = float(min_conviction_score)
        self.min_position_notional = float(min_position_notional)
        self.risk_pct_override = float(risk_pct_override) if risk_pct_override is not None else None
        self.require_positive_rs = bool(require_positive_rs)
        self.require_stage2 = bool(require_stage2)
        self.require_breakout = bool(require_breakout)
        self.require_sector_rs = bool(require_sector_rs)
        self.require_extension_cap = bool(require_extension_cap)
        self.regime_mode = str(regime_mode).upper()
        self.breadth_threshold = float(breadth_threshold)
        self.vol_threshold_pct = float(vol_threshold_pct)
        self.high_vol_cap_pct = float(high_vol_cap_pct)
        self.weak_size_mult = float(weak_size_mult)
        self.compound_sizing = bool(compound_sizing)
        self.exit_mode = str(exit_mode).upper()
        self.atr_trail_mult = float(atr_trail_mult)
        self.pit_eligible_symbols_by_date = pit_eligible_symbols_by_date

        self.strategy_type = (
            str(strategy_type).upper()
            if strategy_type is not None
            else getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT").upper()
        )
        self.min_dist_to_52w_high_pct = float(
            min_dist_to_52w_high_pct
            if min_dist_to_52w_high_pct is not None
            else getattr(config, "SWING_MIN_DIST_TO_52W_HIGH_PCT", 0.75)
        )
        self.min_dist_from_52w_low_pct = float(
            min_dist_from_52w_low_pct
            if min_dist_from_52w_low_pct is not None
            else getattr(config, "SWING_MIN_DIST_FROM_52W_LOW_PCT", 0.30)
        )
        self.sma_200_slope_positive = bool(
            sma_200_slope_positive
            if sma_200_slope_positive is not None
            else getattr(config, "SWING_SMA_200_SLOPE_POSITIVE", True)
        )
        self.min_daily_turnover_cr = float(
            min_daily_turnover_cr
            if min_daily_turnover_cr is not None
            else getattr(config, "SWING_MIN_DAILY_TURNOVER_CR", 1.0)
        )
        self.max_holding_days = int(
            max_holding_days
            if max_holding_days is not None
            else getattr(config, "SWING_MAX_HOLDING_DAYS", 30)
        )
        self.failure_stop_days = int(getattr(config, "SWING_FAILURE_STOP_DAYS", 6))
        self.time_stop_mode = str(getattr(config, "SWING_TIME_STOP_MODE", "fixed")).lower()
        self.review_grace_bars = int(getattr(config, "SWING_REVIEW_GRACE_BARS", 3))
        self.review_structure_ema = int(getattr(config, "SWING_REVIEW_STRUCTURE_EMA", 20))
        self.review_atr_pace_mult = float(getattr(config, "SWING_REVIEW_ATR_PACE_MULT", 0.5))
        self.review_exit_score_threshold = float(
            getattr(config, "SWING_REVIEW_EXIT_SCORE_THRESHOLD", 60.0)
        )
        self.review_exit_confirm_days = int(getattr(config, "SWING_REVIEW_EXIT_CONFIRM_DAYS", 2))
        self.sector_blacklist = list(getattr(config, "SECTOR_BLACKLIST", []))
        self.max_extension_pct = float(
            max_extension_pct
            if max_extension_pct is not None
            else getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10)
        )
        self.rsi2_entry_threshold = float(
            rsi2_entry_threshold
            if rsi2_entry_threshold is not None
            else getattr(config, "SWING_RSI2_ENTRY_THRESHOLD", 10.0)
        )
        self.rsi2_exit_threshold = float(
            rsi2_exit_threshold
            if rsi2_exit_threshold is not None
            else getattr(config, "SWING_RSI2_EXIT_THRESHOLD", 70.0)
        )
        self.rsi2_sma_exit_period = int(
            rsi2_sma_exit_period
            if rsi2_sma_exit_period is not None
            else getattr(config, "SWING_RSI2_SMA_EXIT_PERIOD", 5)
        )
        self.rsi2_max_holding_days = int(
            rsi2_max_holding_days
            if rsi2_max_holding_days is not None
            else getattr(config, "SWING_RSI2_MAX_HOLDING_DAYS", 7)
        )
        self.sector_rotation_top_n = int(
            sector_rotation_top_n
            if sector_rotation_top_n is not None
            else getattr(config, "SWING_SECTOR_ROTATION_TOP_N", 2)
        )
        self.sector_rotation_min_rs = float(
            sector_rotation_min_rs
            if sector_rotation_min_rs is not None
            else getattr(config, "SWING_SECTOR_ROTATION_MIN_RS", 0.0)
        )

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
            strategy_type=self.strategy_type,
            min_dist_to_52w_high_pct=self.min_dist_to_52w_high_pct,
            min_dist_from_52w_low_pct=self.min_dist_from_52w_low_pct,
            sma_200_slope_positive=self.sma_200_slope_positive,
            min_daily_turnover_cr=self.min_daily_turnover_cr,
            max_holding_days=self.max_holding_days,
            max_extension_pct=self.max_extension_pct,
            rsi2_entry_threshold=self.rsi2_entry_threshold,
            rsi2_exit_threshold=self.rsi2_exit_threshold,
            rsi2_sma_exit_period=self.rsi2_sma_exit_period,
            rsi2_max_holding_days=self.rsi2_max_holding_days,
        )
        prepared = {}
        for sym, df in watchlist_dfs.items():
            if df is not None:
                clean_sym = sym.upper().strip()
                work_df = df
                # Exclude pre-demerger bars for SIEMENS (unadjusted Siemens Energy demerger on 2025-04-07)
                if clean_sym == "SIEMENS":
                    demerger_dt = pd.Timestamp("2025-04-07")
                    if work_df.index.tz is not None:
                        demerger_dt = demerger_dt.tz_localize(work_df.index.tz)
                    pre_count = int((work_df.index < demerger_dt).sum())
                    if pre_count > 0:
                        work_df = work_df[work_df.index >= demerger_dt]
                        print(
                            f"⚠️  [Data Fix] {clean_sym}: Excluded {pre_count} pre-demerger bars before 2025-04-07 "
                            f"(unadjusted Siemens Energy demerger gap; {len(work_df)} bars retained)."
                        )
                if len(work_df) < self.min_required_bars:
                    raise ValueError(
                        f"Insufficient historical data for {sym}: {len(work_df)} bars provided. "
                        f"Requires at least {self.min_required_bars} bars "
                        f"({self.min_warmup_bars}-day indicator warm-up for 200-SMA + {self.min_test_window}-day minimum test window). "
                        f"Refusing to run."
                    )
                if len(work_df) < 600:
                    first_dt = str(work_df.index[0])[:10]
                    print(
                        f"ℹ️  [Short History] {clean_sym:<10} | {len(work_df)} bars (starts {first_dt} < 600 full-history threshold)."
                    )
                prepared[sym] = single_tester.prepare_indicators(work_df, benchmark_df)
        return prepared

    def _run_clenow_rotation(
        self,
        prepared_dfs: dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame | None = None,
        test_start_date: Any | None = None,
        test_end_date: Any | None = None,
    ) -> dict[str, Any]:
        """Runs monthly Andreas Clenow momentum rotation with hysteresis & LIQUIDCASE sweep."""
        all_timestamps: set[Any] = set()
        for df in prepared_dfs.values():
            all_timestamps.update(df.index)
        timeline = sorted(all_timestamps)
        if len(timeline) < self.min_required_bars:
            raise ValueError(
                f"Insufficient historical timeline: {len(timeline)} unique daily bars provided. "
                f"Requires at least {self.min_required_bars} bars. Refusing to run."
            )

        start_idx = self.min_warmup_bars
        if test_start_date is not None:
            t_start = pd.Timestamp(test_start_date)
            if timeline[0].tzinfo is not None and t_start.tzinfo is None:
                t_start = t_start.tz_localize(timeline[0].tzinfo)
            for idx, ts in enumerate(timeline):
                if ts >= t_start:
                    start_idx = max(start_idx, idx)
                    break

        end_idx = len(timeline) - 1
        if test_end_date is not None:
            t_end = pd.Timestamp(test_end_date)
            if timeline[0].tzinfo is not None and t_end.tzinfo is None:
                t_end = t_end.tz_localize(timeline[0].tzinfo)
            for idx in range(len(timeline) - 1, -1, -1):
                if timeline[idx] <= t_end:
                    end_idx = idx
                    break
        test_timeline = timeline[start_idx : end_idx + 1]
        if not test_timeline:
            return {"error": "Empty out-of-sample test window for CLENOW_MOMENTUM backtest."}

        # Benchmark 200-SMA for macro gate
        bench_close_map: dict[Any, float] = {}
        bench_sma200_map: dict[Any, float] = {}
        if benchmark_df is not None and not benchmark_df.empty:
            b_close = benchmark_df["Close"]
            b_sma200 = b_close.rolling(200).mean()
            for ts in timeline:
                if ts in b_close.index:
                    c_v = float(b_close.loc[ts])
                    s_v = (
                        float(b_sma200.loc[ts])
                        if (ts in b_sma200.index and pd.notna(b_sma200.loc[ts]))
                        else c_v
                    )
                    bench_close_map[ts] = c_v
                    bench_sma200_map[ts] = s_v

        # Optional LIQUIDCASE idle-cash sweep returns
        liquid_ret_map: dict[Any, float] = {}
        enable_liq = bool(getattr(config, "SWING_ENABLE_LIQUID_CASH_SWEEP", True))
        min_park = float(getattr(config, "SWING_LIQUID_CASH_MIN_PARK", 15000.0))
        cash_buf = float(getattr(config, "SWING_LIQUID_CASH_BUFFER", 2000.0))
        if enable_liq:
            liq_sym = str(getattr(config, "SWING_LIQUID_CASH_SYMBOL", "LIQUIDCASE"))
            liq_path = (
                Path(__file__).resolve().parent.parent.parent
                / "data"
                / "historical"
                / f"{liq_sym}_3y_1d.csv"
            )
            if liq_path.exists():
                ldf = pd.read_csv(liq_path)
                dt_col = "Datetime" if "Datetime" in ldf.columns else ldf.columns[0]
                ldf[dt_col] = pd.to_datetime(ldf[dt_col])
                ldf = ldf.set_index(dt_col).sort_index()
                lret = pd.to_numeric(ldf["Close"], errors="coerce").pct_change().fillna(0.0)
                for ts, val in lret.items():
                    liquid_ret_map[ts] = float(val)

        top_k = max(1, int(getattr(config, "SWING_CLENOW_TOP_K", 8)))
        hold_rank = max(top_k, int(getattr(config, "SWING_CLENOW_HOLD_RANK", 16)))
        rebal_days = max(1, int(getattr(config, "SWING_CLENOW_REBALANCE_DAYS", 21)))
        max_52w_dist = float(getattr(config, "SWING_CLENOW_MAX_52W_DIST_PCT", 0.10))
        trail_stop_pct = float(getattr(config, "SWING_CLENOW_TRAIL_STOP_PCT", 0.12))
        turnover_floor = self.min_daily_turnover_cr * 10_000_000.0
        dp_fee = 15.93
        slip = 0.0005

        cash = self.initial_capital
        parked = 0.0
        peak_eq = self.initial_capital
        max_drawdown = 0.0
        total_charges = 0.0
        gross_pnl = 0.0
        liquid_cash_yield_earned = 0.0
        positions: dict[str, dict[str, Any]] = {}
        pending_exits: set[str] = set()
        pending_entries: list[str] = []
        completed_trades: list[SwingTradeRecord] = []
        completed_positions: list[SwingPositionRecord] = []
        equity_curve: list[dict[str, Any]] = []
        daily_records: list[dict[str, Any]] = []
        pos_counter = 0

        def _sell(sym: str, raw_p: float, dt: Any, reason: str, regime_lbl: str) -> None:
            nonlocal cash, total_charges, gross_pnl, pos_counter
            p = positions.pop(sym)
            ep = snap_to_tick(raw_p * (1.0 - slip))
            chg = calculate_indian_delivery_charges(p["entry"], ep, p["qty"])
            fee = float(chg["total_charges"])
            g_pnl = (ep - p["entry"]) * p["qty"]
            n_pnl = g_pnl - fee
            pt_pnl = n_pnl * (1.0 - 0.20) if n_pnl > 0 else n_pnl
            roi = (n_pnl / (p["entry"] * p["qty"])) * 100.0 if p["entry"] * p["qty"] > 0 else 0.0
            h_days = max(1, (dt - p["dt"]).days)
            cash += ep * p["qty"] - fee
            total_charges += fee
            gross_pnl += g_pnl
            pos_counter += 1
            pid = f"CLENOW_{pos_counter}"
            leg = SwingTradeRecord(
                symbol=sym,
                entry_date=p["dt"],
                exit_date=dt,
                entry_price=p["entry"],
                exit_price=ep,
                quantity=p["qty"],
                gross_pnl=round(g_pnl, 2),
                charges=round(fee, 2),
                net_pnl=round(n_pnl, 2),
                post_tax_pnl=round(pt_pnl, 2),
                roi_pct=round(roi, 2),
                holding_days=h_days,
                reason=reason,
                conviction_score=p["score"],
                sector=get_stock_sector(sym),
                regime=regime_lbl,
                strategy="CLENOW_MOMENTUM",
                position_id=pid,
            )
            completed_trades.append(leg)
            completed_positions.append(
                SwingPositionRecord(
                    position_id=pid,
                    symbol=sym,
                    entry_date=p["dt"],
                    exit_date=dt,
                    entry_price=p["entry"],
                    avg_exit_price=ep,
                    entry_quantity=p["qty"],
                    leg_count=1,
                    gross_pnl=round(g_pnl, 2),
                    charges=round(fee, 2),
                    net_pnl=round(n_pnl, 2),
                    post_tax_pnl=round(pt_pnl, 2),
                    roi_pct=round(roi, 2),
                    holding_days=h_days,
                    reason=reason,
                    conviction_score=p["score"],
                    sector=get_stock_sector(sym),
                    regime=regime_lbl,
                    strategy="CLENOW_MOMENTUM",
                    legs=[leg],
                )
            )

        def _buy(sym: str, raw_p: float, dt: Any, score: float) -> None:
            nonlocal cash, parked, total_charges
            if sym in positions or len(positions) >= top_k:
                return
            eq_est = cash + sum(x["last"] * x["qty"] for x in positions.values())
            budget = min(cash, eq_est / top_k)
            ep = snap_to_tick(raw_p * (1.0 + slip))
            qty = int(budget // ep) if ep > 0 else 0
            if qty <= 0:
                return
            cost = qty * ep
            if parked > 0 and cost > (cash - parked):
                redeem = min(parked, cost - (cash - parked) + 500.0)
                parked -= redeem
                cash -= dp_fee
                total_charges += dp_fee
            cash -= cost
            positions[sym] = {
                "qty": qty,
                "entry": ep,
                "dt": dt,
                "last": ep,
                "peak": ep,
                "score": score,
            }

        pending_scores: dict[str, float] = {}
        prev_eq = self.initial_capital
        for i, dt in enumerate(test_timeline):
            if parked > 0 and dt in liquid_ret_map:
                gain = parked * liquid_ret_map[dt]
                parked += gain
                cash += gain
                liquid_cash_yield_earned += gain

            bc = bench_close_map.get(dt, 0.0)
            bs = bench_sma200_map.get(dt, bc)
            bull = (bc >= bs) if (self.use_macro_filter and bs > 0) else True
            regime_lbl = "BULL" if bull else "BEAR"

            for sym in list(pending_exits):
                if sym in positions and dt in prepared_dfs[sym].index:
                    _sell(
                        sym,
                        float(prepared_dfs[sym].loc[dt, "Open"]),
                        dt,
                        "Clenow Monthly Rebalance / Regime Exit",
                        regime_lbl,
                    )
            pending_exits.clear()

            for sym in pending_entries:
                if dt in prepared_dfs[sym].index:
                    _buy(
                        sym,
                        float(prepared_dfs[sym].loc[dt, "Open"]),
                        dt,
                        pending_scores.get(sym, 0.0),
                    )
            pending_entries.clear()
            pending_scores.clear()

            for sym, p in positions.items():
                if dt in prepared_dfs[sym].index:
                    row_p = prepared_dfs[sym].loc[dt]
                    c_p = float(row_p["Close"])
                    p["last"] = c_p
                    p["peak"] = max(p["peak"], float(row_p["High"]))
                    if trail_stop_pct > 0.0 and c_p <= p["peak"] * (1.0 - trail_stop_pct):
                        pending_exits.add(sym)

            if i % rebal_days == 0:
                if not bull:
                    pending_exits.update(positions.keys())
                else:
                    ranked: list[tuple[float, str]] = []
                    for sym, df in prepared_dfs.items():
                        if dt not in df.index:
                            continue
                        row = df.loc[dt]
                        sc = row.get("Clenow_Score")
                        c = float(row["Close"])
                        s200 = row.get("SMA_200")
                        e50 = row.get("EMA_50")
                        to20 = row.get("Turnover_20d")
                        if pd.isna(sc) or pd.isna(s200) or pd.isna(e50) or pd.isna(to20):
                            continue
                        if float(to20) < turnover_floor or c <= float(s200) or c <= float(e50):
                            continue
                        if max_52w_dist > 0.0:
                            h52 = row.get("High_52w")
                            if (
                                pd.notna(h52)
                                and float(h52) > 0.0
                                and c < float(h52) * (1.0 - max_52w_dist)
                            ):
                                continue
                        if float(sc) <= 0.0:
                            continue
                        ranked.append((float(sc), sym))
                    ranked.sort(reverse=True)
                    keep = {s for _, s in ranked[:hold_rank]}
                    for sym in positions:
                        if sym not in keep:
                            pending_exits.add(sym)
                    slots = top_k - (len(positions) - len(pending_exits & set(positions.keys())))
                    for sc_val, sym in ranked:
                        if slots <= 0:
                            break
                        if sym not in positions:
                            pending_entries.append(sym)
                            pending_scores[sym] = round(sc_val, 2)
                            slots -= 1

            idle = max(0.0, cash - cash_buf)
            parked = idle if idle >= min_park else (0.0 if cash < cash_buf else parked)
            deployed = sum(p["last"] * p["qty"] for p in positions.values())
            eq = cash + deployed
            peak_eq = max(peak_eq, eq)
            dd = ((peak_eq - eq) / peak_eq * 100.0) if peak_eq > 0 else 0.0
            max_drawdown = max(max_drawdown, dd)
            equity_curve.append(
                {
                    "timestamp": dt,
                    "equity": round(eq, 2),
                    "cash": round(cash, 2),
                    "deployed_capital": round(deployed, 2),
                    "drawdown_pct": round(dd, 2),
                }
            )
            daily_records.append(
                {
                    "timestamp": dt,
                    "equity": round(eq, 2),
                    "daily_pnl": round(eq - prev_eq, 2),
                    "open_positions": len(positions),
                }
            )
            prev_eq = eq

        last_dt = test_timeline[-1]
        for sym in list(positions.keys()):
            if last_dt in prepared_dfs[sym].index:
                _sell(
                    sym,
                    float(prepared_dfs[sym].loc[last_dt, "Close"]),
                    last_dt,
                    "End of Backtest Period Final Square-Off",
                    "END",
                )
        if equity_curve:
            equity_curve[-1]["equity"] = round(cash, 2)

        net_pnl = cash - self.initial_capital
        post_tax_pnl = net_pnl * (1.0 - 0.20) if net_pnl > 0 else net_pnl
        roi_pct = (net_pnl / self.initial_capital) * 100.0
        total_trades = len(completed_positions)
        wins = [p for p in completed_positions if p.net_pnl > 0]
        losses = [p for p in completed_positions if p.net_pnl <= 0]
        gw = sum(p.net_pnl for p in wins)
        gl = abs(sum(p.net_pnl for p in losses))
        profit_factor = (gw / gl) if gl > 0 else (99.0 if gw > 0 else 0.0)
        win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
        expectancy = (net_pnl / total_trades) if total_trades > 0 else 0.0
        avg_holding_days = (
            sum(p.holding_days for p in completed_positions) / total_trades
            if total_trades > 0
            else 0.0
        )

        inst_metrics = compute_advanced_institutional_metrics(
            completed_trades=completed_positions,  # type: ignore[arg-type]
            daily_records=daily_records,
            initial_capital=self.initial_capital,
            cash=cash,
            max_drawdown=max_drawdown,
            timeline=test_timeline,
            post_tax_pnl=post_tax_pnl,
        )

        bench_start = bench_close_map.get(test_timeline[0], 0.0)
        bench_end = bench_close_map.get(test_timeline[-1], 0.0)
        bench_ret_pct = (
            round(((bench_end - bench_start) / bench_start) * 100.0, 2) if bench_start > 0 else 0.0
        )
        sample_ok = total_trades >= 30
        sector_pnl: dict[str, float] = {}
        for p in completed_positions:
            sector_pnl[p.sector or "General"] = (
                sector_pnl.get(p.sector or "General", 0.0) + p.net_pnl
            )
        regime_breakdown: dict[str, dict[str, Any]] = {}
        for reg in ("BULL", "BEAR", "END"):
            rp = [p for p in completed_positions if p.regime == reg]
            if rp:
                rw = [p for p in rp if p.net_pnl > 0]
                regime_breakdown[reg] = {
                    "trades": len(rp),
                    "win_rate": round(len(rw) / len(rp) * 100.0, 2),
                    "net_pnl": round(sum(p.net_pnl for p in rp), 2),
                }

        return {
            "strategy": "CLENOW_MOMENTUM",
            "strategy_type": "CLENOW_MOMENTUM",
            "strategy_breakdown": {
                "CLENOW_MOMENTUM": {
                    "trades": total_trades,
                    "winning_trades": len(wins),
                    "win_rate": round(win_rate, 2),
                    "net_pnl": round(sum(p.net_pnl for p in completed_positions), 2),
                    "gross_pnl": round(gross_pnl, 2),
                    "charges": round(total_charges, 2),
                }
            },
            "initial_capital": self.initial_capital,
            "ending_equity": round(cash, 2),
            "total_trades": total_trades,
            "total_legs": len(completed_trades),
            "positions": completed_positions,
            "legs": completed_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "gross_pnl": round(gross_pnl, 2),
            "total_charges": round(total_charges, 2),
            "equity_net_pnl": round(sum(t.net_pnl for t in completed_trades), 2),
            "liquid_cash_yield_earned": round(liquid_cash_yield_earned, 2),
            "net_pnl": round(net_pnl, 2),
            "post_tax_pnl": round(post_tax_pnl, 2),
            "regime_mode": "NIFTY_SMA200",
            "compound_sizing": self.compound_sizing,
            "roi_pct": round(roi_pct, 2),
            "expectancy_per_trade": round(expectancy, 2),
            "max_drawdown_pct": round(max_drawdown, 2),
            "annualized_sharpe": inst_metrics["annualized_sharpe"],
            "annualized_sortino": inst_metrics["annualized_sortino"],
            "cagr_pct": inst_metrics["cagr_pct"],
            "post_tax_xirr_pct": inst_metrics["post_tax_xirr_pct"],
            "calmar_ratio": inst_metrics["calmar_ratio"],
            "max_underwater_days": inst_metrics["max_underwater_days"],
            "max_consecutive_losses": inst_metrics["max_consecutive_losses"],
            "max_consecutive_wins": inst_metrics["max_consecutive_wins"],
            "payoff_ratio": inst_metrics["payoff_ratio"],
            "recovery_factor": inst_metrics["recovery_factor"],
            "avg_holding_days": round(avg_holding_days, 1),
            "exposure_pct": round(
                sum(1 for d in daily_records if d["open_positions"] > 0)
                / max(1, len(daily_records))
                * 100.0,
                2,
            ),
            "avg_capital_deployed_pct": round(
                sum(
                    e["deployed_capital"] / e["equity"] * 100.0
                    for e in equity_curve
                    if e["equity"] > 0
                )
                / max(1, len(equity_curve)),
                2,
            ),
            "total_rejections": 0,
            "sector_pnl": {k: round(v, 2) for k, v in sector_pnl.items()},
            "sample_size_sufficient": sample_ok,
            "sample_verdict": "SUFFICIENT SAMPLE" if sample_ok else "INSUFFICIENT SAMPLE",
            "verdict": (
                "INSUFFICIENT SAMPLE (< 30 closed positions: statistical edge cannot be confirmed)"
                if not sample_ok
                else ("PROFITABLE" if net_pnl > 0 else "UNPROFITABLE")
            ),
            "benchmark_buy_and_hold_pct": bench_ret_pct,
            "alpha_pct": round(roi_pct - bench_ret_pct, 2),
            "regime_breakdown": regime_breakdown,
            "limitation_notice": (
                "Survivorship and selection bias present — backtest evaluated on current fixed watchlist "
                "without point-in-time constituent reconstitution."
            ),
            "trades": completed_trades,
            "rejections": [],
            "equity_curve": equity_curve,
            "daily_records": daily_records,
        }

    def run(
        self,
        watchlist_dfs: dict[str, pd.DataFrame],
        benchmark_df: pd.DataFrame | None = None,
        test_start_date: Any | None = None,
        test_end_date: Any | None = None,
    ) -> dict[str, Any]:
        """Runs chronological shared-capital multi-symbol portfolio simulation."""
        prepared_dfs = self.prepare_data(watchlist_dfs, benchmark_df)
        if not prepared_dfs:
            return {"error": "No valid candle data available for backtest."}

        if self.strategy_type == "CLENOW_MOMENTUM":
            return self._run_clenow_rotation(
                prepared_dfs=prepared_dfs,
                benchmark_df=benchmark_df,
                test_start_date=test_start_date,
                test_end_date=test_end_date,
            )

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

        # Benchmark 200 SMA, 50 EMA, and 20d annualized realized volatility for macro filter
        bench_close_map = {}
        bench_sma200_map = {}
        bench_ema50_map = {}
        bench_vol20_map = {}
        if benchmark_df is not None and not benchmark_df.empty:
            b_close = benchmark_df["Close"]
            b_sma200 = b_close.rolling(200).mean()
            b_ema50 = b_close.ewm(span=50, adjust=False).mean()
            b_vol20 = b_close.pct_change().rolling(20).std() * np.sqrt(252) * 100.0
            for ts in timeline:
                if ts in b_close.index:
                    c_val = float(b_close.loc[ts])
                    s_val = (
                        float(b_sma200.loc[ts])
                        if (ts in b_sma200.index and not np.isnan(b_sma200.loc[ts]))
                        else c_val
                    )
                    e50_val = (
                        float(b_ema50.loc[ts])
                        if (ts in b_ema50.index and not np.isnan(b_ema50.loc[ts]))
                        else c_val
                    )
                    v_val = (
                        float(b_vol20.loc[ts])
                        if (ts in b_vol20.index and not np.isnan(b_vol20.loc[ts]))
                        else 15.0
                    )
                    bench_close_map[ts] = c_val
                    bench_sma200_map[ts] = s_val
                    bench_ema50_map[ts] = e50_val
                    bench_vol20_map[ts] = v_val

        # Portfolio State
        cash = self.initial_capital
        liquid_cash_yield_earned = 0.0
        peak_equity = self.initial_capital
        max_drawdown = 0.0

        open_positions: dict[str, SwingActivePosition] = {}
        last_exit_date: dict[str, Any] = {}
        completed_trades: list[SwingTradeRecord] = []
        rejections: list[SwingRejectionRecord] = []
        daily_records: list[dict[str, Any]] = []
        equity_curve: list[dict[str, Any]] = []

        # Pending orders generated on Day T close to be executed on Day T+1 Open
        pending_orders: list[dict[str, Any]] = []

        start_idx = self.min_warmup_bars
        if test_start_date is not None:
            t_start_ts = pd.Timestamp(test_start_date)
            # Find index of first date >= test_start_date (while respecting indicator warmup)
            for idx, ts in enumerate(timeline):
                ts_cmp = pd.Timestamp(ts)
                if t_start_ts.tzinfo is not None and ts_cmp.tzinfo is None:
                    ts_cmp = ts_cmp.tz_localize(t_start_ts.tzinfo)
                elif t_start_ts.tzinfo is None and ts_cmp.tzinfo is not None:
                    t_start_ts = t_start_ts.tz_localize(ts_cmp.tzinfo)
                if ts_cmp >= t_start_ts and idx >= self.min_warmup_bars:
                    start_idx = idx
                    break

        t_end_ts = pd.Timestamp(test_end_date) if test_end_date is not None else None
        test_timeline: list[Any] = []
        # Replay Timeline Day-by-Day (warm-up through index start_idx)
        for i in range(start_idx, len(timeline)):
            curr_date = timeline[i]
            if t_end_ts is not None:
                c_cmp = pd.Timestamp(curr_date)
                if t_end_ts.tzinfo is not None and c_cmp.tzinfo is None:
                    c_cmp = c_cmp.tz_localize(t_end_ts.tzinfo)
                elif t_end_ts.tzinfo is None and c_cmp.tzinfo is not None:
                    t_end_ts = t_end_ts.tz_localize(c_cmp.tzinfo)
                if c_cmp > t_end_ts:
                    break
            test_timeline.append(curr_date)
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
                                reason=f"MAX_OPEN_POSITIONS_REACHED ({self.max_open_positions} Slots Full)",
                                score=po["score"],
                                price=po["target_open"],
                            )
                        )
                        continue

                    df = prepared_dfs.get(sym)
                    if df is None or curr_date not in df.index:
                        continue

                    open_price = float(df.loc[curr_date, "Open"])
                    high_price = float(df.loc[curr_date, "High"])
                    low_price = float(df.loc[curr_date, "Low"])
                    close_price = float(df.loc[curr_date, "Close"])

                    # Circuit Lock Check (Frozen in circuit: zero liquidity / no counterparty)
                    if (open_price == high_price == low_price == close_price) or (
                        high_price == low_price
                    ):
                        rejections.append(
                            SwingRejectionRecord(
                                timestamp=curr_date,
                                symbol=sym,
                                reason="CIRCUIT_LOCKED (Frozen in Circuit: Zero Counterparty Liquidity)",
                                score=po["score"],
                                price=open_price,
                            )
                        )
                        continue

                    entry_fill = snap_to_tick(open_price * (1 + self.slippage_pct))

                    pos_strat = po.get("strategy", "STAGE2_BREAKOUT")

                    # Position sizing: Institutional Risk-Parity with Conviction Multiplier
                    score_val = float(po.get("score", 70.0))
                    regime_size_mult = float(po.get("regime_size_mult", 1.0))
                    if self.risk_pct_override is not None:
                        risk_pct = self.risk_pct_override
                    else:
                        risk_pct = 0.040 if score_val >= 85.0 else 0.030
                    realized_portfolio_value = cash + sum(
                        p.quantity * p.entry_price for p in open_positions.values()
                    )
                    current_portfolio_value = (
                        max(0.0, realized_portfolio_value)
                        if self.compound_sizing
                        else max(self.initial_capital, realized_portfolio_value)
                    )
                    risk_budget = current_portfolio_value * risk_pct * regime_size_mult

                    sl_ratio = (
                        min(self.stop_loss_pct, 0.05)
                        if pos_strat == "RSI2_MEAN_REVERSION"
                        else self.stop_loss_pct
                    )
                    risk_per_share = entry_fill * sl_ratio
                    risk_qty = int(risk_budget // risk_per_share) if risk_per_share > 0 else 1

                    # Capital Allocation Cap (compounds with realized portfolio equity when compound_sizing=True)
                    alloc_pct = (
                        self.max_allocation_per_stock
                        if score_val >= 85.0
                        else round(self.max_allocation_per_stock * 0.90, 2)
                    )
                    cap_base = (
                        current_portfolio_value if self.compound_sizing else self.initial_capital
                    )
                    slot_cap = (
                        cap_base * self.max_allocation_per_stock
                        if self.max_allocation_per_stock <= 1.0
                        else self.max_allocation_per_stock
                    )
                    base_alloc = (
                        min(
                            (
                                current_portfolio_value * alloc_pct
                                if alloc_pct <= 1.0
                                else alloc_pct
                            ),
                            slot_cap,
                        )
                        * regime_size_mult
                    )
                    budget_alloc = min(cash, base_alloc)
                    cap_qty = int(budget_alloc // entry_fill)

                    qty = min(risk_qty, cap_qty) if risk_qty > 0 else cap_qty

                    # Liquidity & Volume Participation Cap (Max 2% of day volume)
                    day_vol = float(df.loc[curr_date, "Volume"]) if "Volume" in df.columns else 0.0
                    if day_vol > 0:
                        max_allowed_qty = int(day_vol * 0.02)
                        if max_allowed_qty > 0 and qty > max_allowed_qty:
                            qty = max_allowed_qty

                    if qty <= 0 or (
                        self.min_position_notional > 0
                        and (qty * entry_fill) < self.min_position_notional
                    ):
                        rejections.append(
                            SwingRejectionRecord(
                                timestamp=curr_date,
                                symbol=sym,
                                reason=(
                                    f"BELOW_MIN_NOTIONAL (₹{qty * entry_fill:,.2f} < ₹{self.min_position_notional:,.2f})"
                                    if qty > 0
                                    else f"INSUFFICIENT_CASH (Available ₹{cash:,.2f} < ₹{entry_fill:,.2f})"
                                ),
                                score=po["score"],
                                price=entry_fill,
                            )
                        )
                        continue

                    # PreTrade Risk Validator Checks:
                    # Sector Blacklist check (inherits global risk governance)
                    pos_sector = get_stock_sector(sym)
                    if self.sector_blacklist and pos_sector in self.sector_blacklist:
                        rejections.append(
                            SwingRejectionRecord(
                                timestamp=curr_date,
                                symbol=sym,
                                reason=f"SECTOR_BLACKLISTED ({pos_sector})",
                                score=po["score"],
                                price=entry_fill,
                            )
                        )
                        continue

                    # Sector Cap check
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
                    if pos_strat == "RSI2_MEAN_REVERSION":
                        sl_pct = min(self.stop_loss_pct, 0.05)
                        init_sl = snap_to_tick(entry_fill * (1.0 - sl_pct))
                        t1 = snap_to_tick(entry_fill * 1.05)
                        t2 = snap_to_tick(entry_fill * 1.08)
                    else:
                        init_sl = snap_to_tick(entry_fill * (1 - self.stop_loss_pct))
                        t1 = snap_to_tick(entry_fill * (1 + self.target_1_pct))
                        t2 = snap_to_tick(entry_fill * (1 + self.target_2_pct))

                    new_risk = (entry_fill - init_sl) * qty
                    current_open_risk = sum(
                        (p.entry_price - p.current_stop_loss) * p.quantity
                        for p in open_positions.values()
                    )
                    risk_cap_base = (
                        max(
                            0.0,
                            cash + sum(p.quantity * p.entry_price for p in open_positions.values()),
                        )
                        if self.compound_sizing
                        else self.initial_capital
                    )
                    max_allowed_risk = risk_cap_base * self.max_portfolio_risk_pct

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
                        strategy=pos_strat,
                        position_id=f"{sym}_{str(curr_date)[:10]}",
                        entry_quantity=qty,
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
                pos_strat = getattr(pos, "strategy", "STAGE2_BREAKOUT")

                if pos_strat == "RSI2_MEAN_REVERSION":
                    rsi2_val = float(df.loc[curr_date, "RSI_2"]) if "RSI_2" in df.columns else 50.0
                    sma_5_val = (
                        float(df.loc[curr_date, "SMA_5"]) if "SMA_5" in df.columns else close_p
                    )

                    # Check A: Stop-Loss Hit
                    if low_p <= pos.current_stop_loss:
                        if open_p < pos.current_stop_loss:
                            exit_price = snap_to_tick(
                                min(open_p, pos.current_stop_loss) * (1 - self.slippage_pct)
                            )
                        else:
                            exit_price = snap_to_tick(
                                pos.current_stop_loss * (1 - self.slippage_pct)
                            )
                        exit_reason = (
                            f"RSI(2) Stop-Loss Hit (-{min(self.stop_loss_pct, 0.05) * 100:.1f}%)"
                        )

                    # Check B: 5-day SMA mean-reversion target
                    elif high_p >= sma_5_val:
                        if open_p >= sma_5_val:
                            exit_price = snap_to_tick(open_p * (1 - self.slippage_pct))
                        else:
                            exit_price = snap_to_tick(sma_5_val * (1 - self.slippage_pct))
                        exit_reason = "RSI(2) Mean-Reversion Target Hit (5-SMA)"

                    # Check C: RSI(2) Overbought
                    elif rsi2_val >= self.rsi2_exit_threshold:
                        exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                        exit_reason = (
                            f"RSI(2) Overbought Target Hit (>={self.rsi2_exit_threshold:.1f})"
                        )

                    # Check D: RSI(2) Time-Stop
                    elif (
                        self.rsi2_max_holding_days > 0
                        and pos.days_held >= self.rsi2_max_holding_days
                    ):
                        exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                        exit_reason = f"RSI(2) Time-Stop Hit ({pos.days_held}d >= {self.rsi2_max_holding_days}d)"

                else:
                    # Stage 2 Breakout / Sector Rotation Exits
                    atr_val = (
                        float(df.loc[curr_date, "ATR_14"])
                        if "ATR_14" in df.columns
                        and not np.isnan(df.loc[curr_date, "ATR_14"])
                        and df.loc[curr_date, "ATR_14"] > 0
                        else (pos.entry_price * 0.02)
                    )
                    if self.exit_mode == "ATR_ONLY":
                        atr_trail = snap_to_tick(
                            pos.highest_price - (self.atr_trail_mult * atr_val)
                        )
                        pos.current_stop_loss = max(pos.current_stop_loss, atr_trail)
                        if low_p <= pos.current_stop_loss:
                            if open_p < pos.current_stop_loss:
                                exit_price = snap_to_tick(
                                    min(open_p, pos.current_stop_loss) * (1 - self.slippage_pct)
                                )
                            else:
                                exit_price = snap_to_tick(
                                    pos.current_stop_loss * (1 - self.slippage_pct)
                                )
                            exit_reason = f"ATR Trailing Stop Hit ({self.atr_trail_mult:.1f}x ATR)"
                    elif self.exit_mode == "TIME_STOP_ONLY":
                        if low_p <= pos.current_stop_loss:
                            if open_p < pos.current_stop_loss:
                                exit_price = snap_to_tick(
                                    min(open_p, pos.current_stop_loss) * (1 - self.slippage_pct)
                                )
                            else:
                                exit_price = snap_to_tick(
                                    pos.current_stop_loss * (1 - self.slippage_pct)
                                )
                            exit_reason = (
                                f"Initial Stop-Loss Hit (-{self.stop_loss_pct * 100:.1f}%)"
                            )
                        elif self.max_holding_days > 0 and pos.days_held >= self.max_holding_days:
                            exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                            exit_reason = (
                                f"Time-Stop Only Hit ({pos.days_held}d >= {self.max_holding_days}d)"
                            )
                    else:
                        # Ratchet Stop to Breakeven (+ charges buffer) once peak gain hits configured trigger
                        _be_trig = float(getattr(config, "SWING_BREAKEVEN_TRIGGER_PCT", 0.04))
                        _be_buf = float(getattr(config, "SWING_BREAKEVEN_BUFFER_PCT", 0.0035))
                        if pos.highest_price >= pos.entry_price * (1.0 + _be_trig):
                            pos.current_stop_loss = max(
                                pos.current_stop_loss,
                                snap_to_tick(pos.entry_price * (1.0 + _be_buf)),
                            )

                        # Update Trailing ATR Runner stop for the runner after Target 1 is locked
                        if pos.target_1_hit:
                            atr_trail = snap_to_tick(pos.highest_price - (2.5 * atr_val))
                            pos.current_stop_loss = max(pos.current_stop_loss, atr_trail)
                            # Option A: Dynamic Profit Ratchet (Lock in +8.0% gain once runner reaches >= +12.0%)
                            if pos.highest_price >= pos.entry_price * 1.12:
                                pos.current_stop_loss = max(
                                    pos.current_stop_loss, snap_to_tick(pos.entry_price * 1.08)
                                )

                        # Check A: Target 2 Runner Hit (+16%)
                        if high_p >= pos.target_2:
                            exit_price = snap_to_tick(pos.target_2 * (1 - self.slippage_pct))
                            exit_reason = (
                                f"Target 2 Runner Achieved (+{self.target_2_pct * 100:.1f}%)"
                            )

                        # Check B: Stop-Loss Hit (Initial SL, Breakeven SL, or Trailing ATR Stop)
                        elif low_p <= pos.current_stop_loss:
                            if open_p < pos.current_stop_loss:
                                exit_price = snap_to_tick(
                                    min(open_p, pos.current_stop_loss) * (1 - self.slippage_pct)
                                )
                            else:
                                exit_price = snap_to_tick(
                                    pos.current_stop_loss * (1 - self.slippage_pct)
                                )
                            if pos.target_1_hit:
                                exit_reason = "Trailing ATR Runner Stop Hit"
                            elif pos.current_stop_loss >= pos.entry_price:
                                exit_reason = "Breakeven Trailing Stop Hit"
                            else:
                                exit_reason = (
                                    f"Initial Stop-Loss Hit (-{self.stop_loss_pct * 100:.1f}%)"
                                )

                        # Check C: Target 1 Scale-out / Breakeven Move (+15%)
                        elif high_p >= pos.target_1 and not pos.target_1_hit:
                            pos.target_1_hit = True
                            pos.current_stop_loss = max(pos.current_stop_loss, pos.entry_price)

                            if self.use_partial_profit and pos.quantity >= 2:
                                part_qty = int(pos.quantity * self.partial_ratio)
                                if part_qty > 0:
                                    part_exit_p = snap_to_tick(
                                        pos.target_1 * (1 - self.slippage_pct)
                                    )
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
                                        reason=f"Target 1 Partial Scale-Out (+{self.target_1_pct * 100:.1f}%)",
                                        conviction_score=pos.conviction_score,
                                        sector=pos.sector,
                                        conglomerate=pos.conglomerate,
                                        target_1_hit=True,
                                        regime=pos.regime,
                                        charges_breakdown=fee,
                                        strategy=pos_strat,
                                        position_id=pos.position_id,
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

                        # Check E: Dynamic Daily Position Health Review (no max_holding_days ceiling)
                        elif self.time_stop_mode == "dynamic":
                            pos.bars_held += 1
                            rev_ema = (
                                float(df.loc[curr_date, "EMA_REVIEW"])
                                if "EMA_REVIEW" in df.columns
                                and not np.isnan(df.loc[curr_date, "EMA_REVIEW"])
                                else close_p
                            )
                            rev_adx = (
                                float(df.loc[curr_date, "ADX"])
                                if "ADX" in df.columns and not np.isnan(df.loc[curr_date, "ADX"])
                                else 0.0
                            )
                            rev = evaluate_daily_position_health(
                                entry_price=pos.entry_price,
                                close_price=close_p,
                                bars_held=pos.bars_held,
                                target_1_hit=pos.target_1_hit,
                                structure_ema=rev_ema,
                                atr=atr_val,
                                adx=rev_adx,
                                prev_weak_streak=pos.weak_streak,
                                grace_bars=self.review_grace_bars,
                                atr_pace_mult=self.review_atr_pace_mult,
                                exit_score_threshold=self.review_exit_score_threshold,
                                exit_confirm_days=self.review_exit_confirm_days,
                            )
                            pos.weak_streak = rev.weak_streak
                            if rev.should_exit:
                                exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                                exit_reason = rev.reason

                        # Check E1: Fast Failure Stop for Breakouts held >= failure_stop_days with negative return
                        elif (
                            self.failure_stop_days > 0
                            and pos.days_held >= self.failure_stop_days
                            and not pos.target_1_hit
                            and close_p < pos.entry_price
                        ):
                            exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                            exit_reason = f"Breakout Failure Stop Hit (Held {pos.days_held}d >= {self.failure_stop_days}d with return < 0.0%)"

                        # Check E2: Time-Stop for Stagnant Trades (<+5% gain after max_holding_days)
                        elif (
                            self.max_holding_days > 0
                            and pos.days_held >= self.max_holding_days
                            and not pos.target_1_hit
                            and close_p < pos.entry_price * 1.05
                        ):
                            exit_price = snap_to_tick(close_p * (1 - self.slippage_pct))
                            exit_reason = f"Time-Stop Hit (Held {pos.days_held}d >= {self.max_holding_days}d with stagnant return <+5.0%)"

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
                        strategy=pos_strat,
                        position_id=pos.position_id,
                    )
                    completed_trades.append(rec)
                    day_realized_pnl += net
                    cash += (exit_price * qty_to_close) - fee["total_charges"]
                    closed_syms.append(sym)
                    last_exit_date[sym] = curr_date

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

            # Check Macro Regime Filter
            macro_ok = True
            regime_size_mult = 1.0
            if self.use_macro_filter:
                if self.regime_mode == "BREADTH_50DMA":
                    above_50 = 0
                    total_active = 0
                    for _sym_b, df_b in prepared_dfs.items():
                        if curr_date in df_b.index:
                            total_active += 1
                            if float(df_b.loc[curr_date, "Close"]) > float(
                                df_b.loc[curr_date, "EMA_50"]
                            ):
                                above_50 += 1
                    breadth_ratio = (above_50 / total_active) if total_active > 0 else 1.0
                    macro_ok = breadth_ratio >= self.breadth_threshold
                elif self.regime_mode == "REALIZED_VOL":
                    vol_val = bench_vol20_map.get(curr_date, 15.0)
                    macro_ok = vol_val <= self.vol_threshold_pct
                elif self.regime_mode == "HYBRID_VOL_SMA200":
                    if curr_date in bench_close_map and curr_date in bench_sma200_map:
                        c_b = bench_close_map[curr_date]
                        s200_b = bench_sma200_map[curr_date]
                        e50_b = bench_ema50_map.get(curr_date, c_b)
                        v20_b = bench_vol20_map.get(curr_date, 15.0)
                        if c_b >= s200_b * 0.98:
                            macro_ok = True
                            if v20_b > self.high_vol_cap_pct:
                                regime_size_mult = self.weak_size_mult
                        elif c_b >= e50_b and v20_b <= self.vol_threshold_pct:
                            macro_ok = True
                            regime_size_mult = self.weak_size_mult
                        else:
                            macro_ok = False
                elif self.regime_mode == "HALF_SIZE_WEAK":
                    if curr_date in bench_close_map and curr_date in bench_sma200_map:
                        if bench_close_map[curr_date] < bench_sma200_map[curr_date] * 0.98:
                            regime_size_mult = self.weak_size_mult
                    macro_ok = True
                else:
                    if curr_date in bench_close_map and curr_date in bench_sma200_map:
                        macro_ok = bench_close_map[curr_date] >= bench_sma200_map[curr_date] * 0.98

            candidates_today = []
            if not daily_loss_halt and macro_ok and len(open_positions) < self.max_open_positions:
                sec_scores: dict[str, list[float]] = {}
                for sym_c, df_c in prepared_dfs.items():
                    if curr_date in df_c.index:
                        sec_name = get_stock_sector(sym_c)
                        if sec_name and "RS_Alpha" in df_c.columns:
                            rs_val = float(df_c.loc[curr_date, "RS_Alpha"])
                            sec_scores.setdefault(sec_name, []).append(rs_val)
                sec_rankings = {s: sum(vals) / len(vals) for s, vals in sec_scores.items() if vals}
                sorted_sec = sorted(sec_rankings.items(), key=lambda x: x[1], reverse=True)
                leading_sectors = {
                    s
                    for s, avg_rs in sorted_sec[: self.sector_rotation_top_n]
                    if avg_rs >= self.sector_rotation_min_rs
                }

                for sym, df in prepared_dfs.items():
                    if sym in open_positions:
                        continue  # Already held
                    if curr_date not in df.index:
                        continue
                    if (
                        self.pit_eligible_symbols_by_date is not None
                        and sym not in self.pit_eligible_symbols_by_date.get(curr_date, set())
                    ):
                        continue

                    sec_name = get_stock_sector(sym)
                    if self.sector_blacklist and sec_name in self.sector_blacklist:
                        continue

                    close_p = float(df.loc[curr_date, "Close"])
                    ema_50 = float(df.loc[curr_date, "EMA_50"])
                    sma_200 = float(df.loc[curr_date, "SMA_200"])
                    sma_5 = float(df.loc[curr_date, "SMA_5"]) if "SMA_5" in df.columns else close_p
                    rsi2 = float(df.loc[curr_date, "RSI_2"]) if "RSI_2" in df.columns else 50.0
                    high_20d = float(df.loc[curr_date, "High_20d"])
                    rvol = float(df.loc[curr_date, "RVol"])
                    adx = float(df.loc[curr_date, "ADX"])
                    rs_alpha = float(df.loc[curr_date, "RS_Alpha"])
                    high_52w = (
                        float(df.loc[curr_date, "High_52w"])
                        if "High_52w" in df.columns
                        else close_p
                    )
                    low_52w = (
                        float(df.loc[curr_date, "Low_52w"]) if "Low_52w" in df.columns else close_p
                    )
                    sma_200_20d_ago = (
                        float(df.loc[curr_date, "SMA_200_20d_ago"])
                        if "SMA_200_20d_ago" in df.columns
                        else 0.0
                    )
                    turnover_20d = (
                        float(df.loc[curr_date, "Turnover_20d"])
                        if "Turnover_20d" in df.columns
                        else 0.0
                    )

                    is_stage_2 = (
                        ((close_p > ema_50) and (ema_50 >= sma_200 * 0.98))
                        if self.require_stage2
                        else True
                    )
                    is_breakout = (close_p >= (high_20d * 0.99)) if self.require_breakout else True
                    adx_pass = adx >= self.min_adx
                    rvol_pass = rvol >= self.min_rvol
                    rs_pass = (rs_alpha > 0.0) if self.require_positive_rs else True

                    h_52w_val = high_52w if high_52w > 0 else close_p
                    l_52w_val = low_52w if low_52w > 0 else close_p
                    within_52w_high = (close_p / h_52w_val) >= self.min_dist_to_52w_high_pct
                    above_52w_low = (
                        (close_p - l_52w_val) / l_52w_val
                    ) >= self.min_dist_from_52w_low_pct

                    if self.sma_200_slope_positive and sma_200_20d_ago > 0:
                        sma_200_slope_pass = sma_200 >= sma_200_20d_ago * 0.995
                    else:
                        sma_200_slope_pass = True

                    turnover_floor = self.min_daily_turnover_cr * 10_000_000.0
                    turnover_pass = turnover_20d >= turnover_floor if turnover_20d > 0 else True
                    extension_pass = (
                        (close_p <= (ema_50 * (1.0 + self.max_extension_pct)))
                        if self.require_extension_cap
                        else True
                    )

                    stock_sec = get_stock_sector(sym)
                    sec_rs = sec_rankings.get(stock_sec, 0.0)
                    sector_rs_pass = (
                        ((sec_rs >= self.sector_rotation_min_rs) if sec_rankings else True)
                        if self.require_sector_rs
                        else True
                    )

                    qualifies_breakout = (
                        is_stage_2
                        and is_breakout
                        and adx_pass
                        and rvol_pass
                        and rs_pass
                        and sector_rs_pass
                        and within_52w_high
                        and above_52w_low
                        and sma_200_slope_pass
                        and turnover_pass
                        and extension_pass
                    )

                    is_rsi2 = (
                        (close_p > sma_200)
                        and (close_p < sma_5)
                        and (rsi2 <= self.rsi2_entry_threshold)
                        and turnover_pass
                    )

                    ema_20 = (
                        float(df.loc[curr_date, "EMA_20"]) if "EMA_20" in df.columns else close_p
                    )
                    raw_ema_20_5d = (
                        df.loc[curr_date, "EMA_20_5d_ago"]
                        if "EMA_20_5d_ago" in df.columns
                        else ema_20
                    )
                    ema_20_5d_ago = float(raw_ema_20_5d) if pd.notna(raw_ema_20_5d) else ema_20
                    raw_range = df.loc[curr_date, "Range"] if "Range" in df.columns else 0.0
                    bar_range = float(raw_range) if pd.notna(raw_range) else 0.0
                    raw_avg_r = (
                        df.loc[curr_date, "Avg_Range_10d"]
                        if "Avg_Range_10d" in df.columns
                        else bar_range
                    )
                    avg_range_10d = float(raw_avg_r) if pd.notna(raw_avg_r) else bar_range
                    raw_prev_c = (
                        df.loc[curr_date, "Prev_Close"] if "Prev_Close" in df.columns else close_p
                    )
                    prev_close = float(raw_prev_c) if pd.notna(raw_prev_c) else close_p
                    ema_20_rising = ema_20 >= ema_20_5d_ago * 0.998
                    ema_20_dist_pct = ((close_p / ema_20) - 1.0) if ema_20 > 0 else 1.0
                    pullback_to_ema20_pass = -0.015 <= ema_20_dist_pct <= 0.03
                    is_vcp_tight = avg_range_10d > 0 and bar_range <= avg_range_10d * 0.90
                    is_pullback_vcp = (
                        is_stage_2
                        and sma_200_slope_pass
                        and turnover_pass
                        and rs_pass
                        and adx_pass
                        and sector_rs_pass
                        and ema_20_rising
                        and pullback_to_ema20_pass
                        and is_vcp_tight
                        and (close_p > prev_close)
                    )

                    stock_sec = get_stock_sector(sym)
                    is_qualified = False
                    cand_score = 0.0
                    cand_strat = "STAGE2_BREAKOUT"

                    if self.strategy_type == "STAGE2_BREAKOUT":
                        if qualifies_breakout:
                            is_qualified = True
                            cand_strat = "STAGE2_BREAKOUT"
                            score = 0.0
                            score += 30.0 if is_stage_2 else 0.0
                            score += 20.0 if is_breakout else 0.0
                            score += min(15.0, (adx / 25.0) * 15.0) if adx_pass else 5.0
                            score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
                            score += (
                                min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
                            )
                            if within_52w_high and above_52w_low:
                                score += 5.0
                            if sma_200_slope_pass:
                                score += 5.0
                            cand_score = round(min(100.0, score), 1)

                    elif self.strategy_type == "STAGE2_PULLBACK_VCP":
                        if is_pullback_vcp:
                            is_qualified = True
                            cand_strat = "STAGE2_PULLBACK_VCP"
                            score = 0.0
                            score += 30.0 if is_stage_2 else 0.0
                            score += 15.0
                            score += min(15.0, (adx / 25.0) * 15.0) if adx_pass else 5.0
                            score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
                            score += (
                                min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
                            )
                            if within_52w_high and above_52w_low:
                                score += 5.0
                            if sma_200_slope_pass:
                                score += 5.0
                            cand_score = round(min(100.0, score), 1)

                    elif self.strategy_type == "RSI2_MEAN_REVERSION":
                        if is_rsi2:
                            is_qualified = True
                            cand_strat = "RSI2_MEAN_REVERSION"
                            sma_dist = ((close_p - sma_200) / sma_200) * 50.0
                            rsi_bonus = max(0.0, (10.0 - rsi2)) * 3.0
                            cand_score = round(
                                min(100.0, 50.0 + rsi_bonus + min(20.0, sma_dist)), 1
                            )

                    elif self.strategy_type == "SECTOR_ROTATION":
                        is_in_leading = (not leading_sectors) or (stock_sec in leading_sectors)
                        if qualifies_breakout and is_in_leading:
                            is_qualified = True
                            cand_strat = "SECTOR_ROTATION"
                            score = 0.0
                            score += 30.0 if is_stage_2 else 0.0
                            score += 20.0 if is_breakout else 0.0
                            score += min(15.0, (adx / 25.0) * 15.0) if adx_pass else 5.0
                            score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
                            score += (
                                min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
                            )
                            if within_52w_high and above_52w_low:
                                score += 5.0
                            if sma_200_slope_pass:
                                score += 5.0
                            cand_score = round(min(100.0, score + 10.0), 1)

                    elif self.strategy_type == "MULTI_STRATEGY":
                        if is_rsi2:
                            is_qualified = True
                            cand_strat = "RSI2_MEAN_REVERSION"
                            sma_dist = ((close_p - sma_200) / sma_200) * 50.0
                            rsi_bonus = max(0.0, (10.0 - rsi2)) * 3.0
                            cand_score = round(
                                min(100.0, 50.0 + rsi_bonus + min(20.0, sma_dist)), 1
                            )
                        elif qualifies_breakout:
                            is_qualified = True
                            score = 0.0
                            score += 30.0 if is_stage_2 else 0.0
                            score += 20.0 if is_breakout else 0.0
                            score += min(15.0, (adx / 25.0) * 15.0) if adx_pass else 5.0
                            score += min(15.0, (rvol / 2.0) * 15.0) if rvol_pass else 5.0
                            score += (
                                min(10.0, max(0.0, (rs_alpha / 10.0) * 10.0)) if rs_pass else 0.0
                            )
                            if within_52w_high and above_52w_low:
                                score += 5.0
                            if sma_200_slope_pass:
                                score += 5.0
                            if stock_sec in leading_sectors:
                                cand_strat = "SECTOR_ROTATION"
                                cand_score = round(min(100.0, score + 10.0), 1)
                            else:
                                cand_strat = "STAGE2_BREAKOUT"
                                cand_score = round(min(100.0, score), 1)

                    if is_qualified and cand_score >= self.min_conviction_score:
                        candidates_today.append(
                            {
                                "symbol": sym,
                                "score": cand_score,
                                "target_open": close_p,
                                "strategy": cand_strat,
                                "regime_size_mult": regime_size_mult,
                            }
                        )

                # Sort by conviction score descending (Top setups prioritized)
                candidates_today.sort(key=lambda x: x["score"], reverse=True)
                available_slots = self.max_open_positions - len(open_positions)
                pending_orders = candidates_today[:available_slots]

            elif not macro_ok:
                if self.regime_mode == "HYBRID_VOL_SMA200":
                    veto_reason = "MACRO_REGIME_VETO (HYBRID_VOL_SMA200: Downtrend / High Vol)"
                elif self.regime_mode == "REALIZED_VOL":
                    veto_reason = (
                        f"MACRO_REGIME_VETO (REALIZED_VOL > {self.vol_threshold_pct:.1f}%)"
                    )
                elif self.regime_mode == "BREADTH_50DMA":
                    veto_reason = (
                        f"MACRO_REGIME_VETO (BREADTH_50DMA < {self.breadth_threshold:.2f})"
                    )
                else:
                    veto_reason = "MACRO_REGIME_VETO (NIFTY 50 < 200-SMA)"
                rejections.append(
                    SwingRejectionRecord(
                        timestamp=curr_date,
                        symbol="PORTFOLIO",
                        reason=veto_reason,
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
            # Idle-cash LIQUIDCASE yield accrual (matches PAPER LiquidCashSweepManager)
            if bool(getattr(config, "SWING_ENABLE_LIQUID_CASH_SWEEP", False)):
                _liq_min = float(getattr(config, "SWING_LIQUID_CASH_MIN_PARK", 15000.0))
                _liq_buf = float(getattr(config, "SWING_LIQUID_CASH_BUFFER", 2000.0))
                _investable_cash = cash - _liq_buf
                if _investable_cash >= _liq_min:
                    _liq_yld = _investable_cash * (0.063 / 252.0)
                    cash += _liq_yld
                    liquid_cash_yield_earned += _liq_yld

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
        final_date = test_timeline[-1] if test_timeline else timeline[-1]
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
                strategy=pos.strategy,
                position_id=pos.position_id,
            )
            completed_trades.append(rec)
            cash += (exit_p * pos.quantity) - fee["total_charges"]

        # Aggregate exit legs into position-level records (one per entry)
        legs_by_pos: dict[str, list[SwingTradeRecord]] = {}
        for t in completed_trades:
            pid = t.position_id or f"{t.symbol}_{str(t.entry_date)[:10]}"
            legs_by_pos.setdefault(pid, []).append(t)

        completed_positions: list[SwingPositionRecord] = []
        for pid, pos_legs in legs_by_pos.items():
            first_leg = pos_legs[0]
            last_leg = pos_legs[-1]
            total_qty = sum(leg.quantity for leg in pos_legs)
            p_gross = round(sum(leg.gross_pnl for leg in pos_legs), 2)
            p_charges = round(sum(leg.charges for leg in pos_legs), 2)
            p_net = round(sum(leg.net_pnl for leg in pos_legs), 2)
            p_post_tax = round(p_net * 0.80 if p_net > 0 else p_net, 2)
            avg_exit_px = (
                round(sum(leg.exit_price * leg.quantity for leg in pos_legs) / total_qty, 2)
                if total_qty > 0
                else last_leg.exit_price
            )
            entry_notional = first_leg.entry_price * total_qty
            p_roi = round((p_net / entry_notional) * 100, 2) if entry_notional > 0 else 0.0
            p_reason = (
                first_leg.reason
                if len(pos_legs) == 1
                else " -> ".join(leg.reason for leg in pos_legs)
            )
            completed_positions.append(
                SwingPositionRecord(
                    position_id=pid,
                    symbol=first_leg.symbol,
                    entry_date=first_leg.entry_date,
                    exit_date=last_leg.exit_date,
                    entry_price=first_leg.entry_price,
                    avg_exit_price=avg_exit_px,
                    entry_quantity=total_qty,
                    leg_count=len(pos_legs),
                    gross_pnl=p_gross,
                    charges=p_charges,
                    net_pnl=p_net,
                    post_tax_pnl=p_post_tax,
                    roi_pct=p_roi,
                    holding_days=last_leg.holding_days,
                    reason=p_reason,
                    conviction_score=first_leg.conviction_score,
                    sector=first_leg.sector,
                    conglomerate=first_leg.conglomerate,
                    target_1_hit=any(leg.target_1_hit for leg in pos_legs),
                    regime=first_leg.regime,
                    strategy=first_leg.strategy,
                    legs=pos_legs,
                )
            )

        total_trades = len(completed_positions)
        wins = [p for p in completed_positions if p.net_pnl > 0]
        losses = [p for p in completed_positions if p.net_pnl <= 0]
        win_rate = (len(wins) / total_trades * 100) if total_trades > 0 else 0.0
        gross_pnl = sum(t.gross_pnl for t in completed_trades)
        total_charges = sum(t.charges for t in completed_trades)
        net_pnl = sum(t.net_pnl for t in completed_trades) + liquid_cash_yield_earned
        post_tax_pnl = net_pnl * 0.80 if net_pnl > 0 else net_pnl
        roi_pct = ((cash - self.initial_capital) / self.initial_capital) * 100

        total_gain = sum(p.net_pnl for p in wins)
        total_loss = abs(sum(p.net_pnl for p in losses))
        profit_factor = (
            (total_gain / total_loss) if total_loss > 0 else (99.0 if total_gain > 0 else 0.0)
        )
        expectancy = (net_pnl / total_trades) if total_trades > 0 else 0.0

        # Benchmark buy-and-hold return strictly over the out-of-sample test window
        bench_ret_pct = None
        alpha_pct = None
        if benchmark_df is not None and not benchmark_df.empty:
            b_close = benchmark_df["Close"]
            bench_window = test_timeline if test_timeline else timeline[start_idx:]
            b_aligned = b_close.reindex(bench_window).ffill().bfill().dropna()
            if len(b_aligned) >= 2:
                b_start = float(b_aligned.iloc[0])
                b_end = float(b_aligned.iloc[-1])
                if b_start > 0:
                    bench_ret_pct = round(((b_end - b_start) / b_start) * 100, 2)
                    alpha_pct = round(roi_pct - bench_ret_pct, 2)

        # Market regime performance breakdown (Bull vs Bear) on position level
        regime_breakdown: dict[str, dict[str, Any]] = {}
        for reg in ("BULL", "BEAR"):
            reg_positions = [p for p in completed_positions if p.regime == reg]
            if reg_positions:
                r_wins = [p for p in reg_positions if p.net_pnl > 0]
                regime_breakdown[reg] = {
                    "trades": len(reg_positions),
                    "winning_trades": len(r_wins),
                    "win_rate": round(len(r_wins) / len(reg_positions) * 100, 2),
                    "net_pnl": round(sum(p.net_pnl for p in reg_positions), 2),
                }

        # Statistical sample-size gating (< 30 closed positions suppresses edge verdict)
        sample_size_sufficient = total_trades >= 30
        sample_verdict = "SUFFICIENT SAMPLE" if sample_size_sufficient else "INSUFFICIENT SAMPLE"
        verdict = (
            "INSUFFICIENT SAMPLE (< 30 closed positions: statistical edge cannot be confirmed)"
            if not sample_size_sufficient
            else ("PROFITABLE" if net_pnl > 0 else "UNPROFITABLE")
        )

        # Sector PnL Breakdown
        sector_pnl: dict[str, float] = {}
        for p in completed_positions:
            sec = p.sector or "General"
            sector_pnl[sec] = sector_pnl.get(sec, 0.0) + p.net_pnl

        # Average holding days (per position)
        avg_holding_days = (
            sum(p.holding_days for p in completed_positions) / total_trades
            if total_trades > 0
            else 0.0
        )

        # Strategy performance breakdown (per position)
        strategy_breakdown: dict[str, dict[str, Any]] = {}
        unique_strats = {getattr(p, "strategy", "STAGE2_BREAKOUT") for p in completed_positions}
        for st in sorted(list(unique_strats)):
            st_pos = [
                p for p in completed_positions if getattr(p, "strategy", "STAGE2_BREAKOUT") == st
            ]
            st_wins = [p for p in st_pos if p.net_pnl > 0]
            strategy_breakdown[st] = {
                "trades": len(st_pos),
                "winning_trades": len(st_wins),
                "win_rate": (round(len(st_wins) / len(st_pos) * 100, 2) if st_pos else 0.0),
                "net_pnl": round(sum(p.net_pnl for p in st_pos), 2),
                "gross_pnl": round(sum(p.gross_pnl for p in st_pos), 2),
                "charges": round(sum(p.charges for p in st_pos), 2),
            }

        inst_timeline = test_timeline if test_timeline else timeline[start_idx:]
        inst_metrics = compute_advanced_institutional_metrics(
            completed_trades=completed_positions,  # type: ignore[arg-type]
            daily_records=daily_records,
            initial_capital=self.initial_capital,
            cash=cash,
            max_drawdown=max_drawdown,
            timeline=inst_timeline,
            post_tax_pnl=post_tax_pnl,
        )

        exposure_pct = (
            round(
                sum(1 for d in daily_records if d.get("open_positions", 0) > 0)
                / len(daily_records)
                * 100.0,
                2,
            )
            if daily_records
            else 0.0
        )
        avg_capital_deployed_pct = (
            round(
                sum(
                    (e["deployed_capital"] / e["equity"] * 100.0)
                    for e in equity_curve
                    if e.get("equity", 0) > 0
                )
                / len(equity_curve),
                2,
            )
            if equity_curve
            else 0.0
        )

        return {
            "strategy": self.strategy_type,
            "strategy_type": self.strategy_type,
            "strategy_breakdown": strategy_breakdown,
            "initial_capital": self.initial_capital,
            "ending_equity": round(cash, 2),
            "total_trades": total_trades,
            "total_legs": len(completed_trades),
            "positions": completed_positions,
            "legs": completed_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "gross_pnl": round(gross_pnl, 2),
            "total_charges": round(total_charges, 2),
            "equity_net_pnl": round(sum(t.net_pnl for t in completed_trades), 2),
            "liquid_cash_yield_earned": round(liquid_cash_yield_earned, 2),
            "net_pnl": round(net_pnl, 2),
            "post_tax_pnl": round(post_tax_pnl, 2),
            "regime_mode": self.regime_mode,
            "compound_sizing": self.compound_sizing,
            "roi_pct": round(roi_pct, 2),
            "expectancy_per_trade": round(expectancy, 2),
            "max_drawdown_pct": round(max_drawdown, 2),
            "annualized_sharpe": inst_metrics["annualized_sharpe"],
            "annualized_sortino": inst_metrics["annualized_sortino"],
            "cagr_pct": inst_metrics["cagr_pct"],
            "post_tax_xirr_pct": inst_metrics["post_tax_xirr_pct"],
            "calmar_ratio": inst_metrics["calmar_ratio"],
            "max_underwater_days": inst_metrics["max_underwater_days"],
            "max_consecutive_losses": inst_metrics["max_consecutive_losses"],
            "max_consecutive_wins": inst_metrics["max_consecutive_wins"],
            "payoff_ratio": inst_metrics["payoff_ratio"],
            "recovery_factor": inst_metrics["recovery_factor"],
            "avg_holding_days": round(avg_holding_days, 1),
            "exposure_pct": exposure_pct,
            "avg_capital_deployed_pct": avg_capital_deployed_pct,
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
        import json

        out = output_dir or DATA_DIR
        out.mkdir(parents=True, exist_ok=True)

        raw_strat = str(results.get("strategy_type", "stage2")).lower()
        strat_name = f"swing_{raw_strat}"

        # 1. Position-level CSV & JSON (primary) and per-leg CSV & JSON (secondary)
        positions_list = [
            {k: v for k, v in asdict(p).items() if k != "legs"}
            for p in results.get("positions", [])
        ]
        if positions_list:
            pos_df = pd.DataFrame(positions_list)
            pos_df.to_csv(out / f"positions_{strat_name}.csv", index=False)
            with open(out / f"positions_{strat_name}.json", "w", encoding="utf-8") as f:
                json.dump(positions_list, f, indent=2, default=str)

        trades_list = [asdict(t) for t in results.get("trades", [])]
        if trades_list:
            trades_df = pd.DataFrame(trades_list)
            trades_df.to_csv(out / f"trades_{strat_name}.csv", index=False)
            with open(out / f"trades_{strat_name}.json", "w", encoding="utf-8") as f:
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
            "position_sizing": (
                "Compounding realized equity slot_cap & risk budget"
                if self.compound_sizing
                else "Static initial-capital slot_cap"
            ),
            "regime_gate": self.regime_mode,
            "stop_loss_gap": "Conservative gap-down execution at min(Open, stop_loss) * (1 - slippage)",
            "lookahead_prevention": "Signals generated on Day T Close execute on Day T+1 Open",
        }
        with open(out / f"summary_{strat_name}.json", "w", encoding="utf-8") as f:
            import json

            json.dump(summary, f, indent=2, default=str)
