"""
Disciplined Rolling Walk-Forward Quantitative Research Harness
==============================================================
Evaluates STAGE2_BREAKOUT and Agenda A-G hypotheses on pre-holdout data (< 2026-05-25).
The final 6 months (2026-05-25 to 2026-11-25) is strictly sealed unless --run-final-holdout
is passed explicitly for the single final configuration.

Usage:
  python scripts/research_walkforward.py --experiment B0
  python scripts/research_walkforward.py --suite A
  python scripts/research_walkforward.py --suite B
  python scripts/research_walkforward.py --suite C
  python scripts/research_walkforward.py --suite D
  python scripts/research_walkforward.py --suite E
  python scripts/research_walkforward.py --suite F
  python scripts/research_walkforward.py --experiment FINAL --run-final-holdout
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common import config  # noqa: E402
from src.common.data_loader import get_historical_candles  # noqa: E402
from src.swing.backtester import SwingPortfolioBacktester, SwingPositionRecord  # noqa: E402

HIST_DIR = ROOT / "data" / "historical"
HOLDOUT_START = pd.Timestamp("2026-05-25")
WARMUP_BARS = 220
NUM_WF_WINDOWS = 6


def get_git_commit() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True
        )
        return out.strip()
    except Exception:
        return "unknown"


def _norm_index(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if not isinstance(out.index, pd.DatetimeIndex):
        if "Date" in out.columns:
            out.index = pd.to_datetime(out["Date"])
        elif "timestamp" in out.columns:
            out.index = pd.to_datetime(out["timestamp"])
        else:
            out.index = pd.to_datetime(out.index)
    if out.index.tz is not None:
        out.index = out.index.tz_localize(None)
    return out.sort_index()


def load_cached_universe(include_holdout: bool = False) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    bench_df = _norm_index(get_historical_candles("NIFTY 50", period="3y", interval="1d"))
    if not include_holdout:
        bench_df = bench_df[bench_df.index < HOLDOUT_START].copy()

    stock_dfs: dict[str, pd.DataFrame] = {}
    for sym in config.load_watchlist_from_file():
        df = get_historical_candles(sym, period="3y", interval="1d")
        if df is None or df.empty:
            continue
        df = _norm_index(df)
        if not include_holdout:
            df = df[df.index < HOLDOUT_START].copy()
        if not df.empty:
            stock_dfs[sym] = df

    return stock_dfs, bench_df


def build_walkforward_windows(bench_df: pd.DataFrame) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    dates = bench_df.index[WARMUP_BARS:]
    n = len(dates)
    step = n // NUM_WF_WINDOWS
    windows: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    for k in range(NUM_WF_WINDOWS):
        start_i = k * step
        end_i = (k + 1) * step - 1 if k < NUM_WF_WINDOWS - 1 else n - 1
        windows.append((pd.Timestamp(dates[start_i]), pd.Timestamp(dates[end_i])))
    return windows


def compute_nifty_sma200_trend_pct(
    bench_df: pd.DataFrame, start_ts: pd.Timestamp, end_ts: pd.Timestamp
) -> float:
    b = bench_df[bench_df.index <= end_ts].copy()
    b["SMA200"] = b["Close"].rolling(200).mean()
    b["Signal"] = (b["Close"].shift(1) >= b["SMA200"].shift(1) * 0.98).astype(float)
    b["Ret"] = b["Close"].pct_change().fillna(0.0)
    win = b[(b.index >= start_ts) & (b.index <= end_ts)]
    if win.empty:
        return 0.0
    eq = (1.0 + win["Ret"] * win["Signal"]).cumprod()
    return round((float(eq.iloc[-1]) - 1.0) * 100.0, 2)


def build_pit_turnover_universe(
    stock_dfs: dict[str, pd.DataFrame],
    bench_dates: pd.DatetimeIndex,
    top_n: int = 50,
    lookback_days: int = 126,
    rebalance_bars: int = 63,
) -> dict[pd.Timestamp, set[str]]:
    """Quarterly point-in-time top-N universe by trailing 126-day median rupee turnover."""
    turnover_panel = pd.DataFrame(index=bench_dates)
    for sym, df in stock_dfs.items():
        if "Close" in df.columns and "Volume" in df.columns:
            tv = (df["Close"] * df["Volume"]).reindex(bench_dates)
            turnover_panel[sym] = tv.rolling(lookback_days, min_periods=60).median()

    pit_map: dict[pd.Timestamp, set[str]] = {}
    current_set: set[str] = set()
    for i, ts in enumerate(bench_dates):
        if i % rebalance_bars == 0 or not current_set:
            row = turnover_panel.loc[ts].dropna()
            if not row.empty:
                current_set = set(row.nlargest(top_n).index.tolist())
        pit_map[ts] = current_set
    return pit_map


def baseline_kwargs() -> dict[str, Any]:
    return {
        "initial_capital": float(config.SWING_CAPITAL_BUDGET),
        "max_open_positions": int(getattr(config, "SWING_MAX_POSITIONS", 2)),
        "max_allocation_per_stock": float(getattr(config, "SWING_MAX_ALLOCATION_PER_STOCK", 0.50)),
        "max_sector_allocation": int(config.SWING_MAX_SECTOR_POSITIONS),
        "max_conglomerate_allocation": int(config.SWING_MAX_CONGLOMERATE_POSITIONS),
        "max_portfolio_risk_pct": float(getattr(config, "SWING_MAX_PORTFOLIO_RISK_PCT", 0.08)),
        "max_daily_loss": float(getattr(config, "SWING_MAX_DAILY_LOSS", 3000.0)),
        "trail_ema_period": int(config.SWING_TRAIL_EMA_PERIOD),
        "trail_requires_profit_pct": float(getattr(config, "SWING_TRAIL_REQUIRES_PROFIT_PCT", 0.04)),
        "stop_loss_pct": float(config.SWING_STOP_LOSS_PCT),
        "target_1_pct": float(config.SWING_TAKE_PROFIT_TARGET_1),
        "target_2_pct": float(config.SWING_TAKE_PROFIT_TARGET_2),
        "min_adx": float(config.SWING_MIN_ADX),
        "min_rvol": float(config.SWING_MIN_RVOL),
        "partial_ratio": 0.50,
        "use_partial_profit": True,
        "min_warmup_bars": WARMUP_BARS,
        "min_test_window": 30,
        "strategy_type": str(getattr(config, "SWING_STRATEGY_TYPE", "STAGE2_BREAKOUT")).upper(),
        "min_dist_to_52w_high_pct": float(getattr(config, "SWING_MIN_DIST_TO_52W_HIGH_PCT", 0.80)),
        "min_dist_from_52w_low_pct": float(getattr(config, "SWING_MIN_DIST_FROM_52W_LOW_PCT", 0.15)),
        "sma_200_slope_positive": bool(getattr(config, "SWING_SMA_200_SLOPE_POSITIVE", True)),
        "min_daily_turnover_cr": float(getattr(config, "SWING_MIN_DAILY_TURNOVER_CR", 1.0)),
        "max_holding_days": int(getattr(config, "SWING_MAX_HOLDING_DAYS", 11)),
        "sector_rotation_top_n": int(getattr(config, "SWING_SECTOR_ROTATION_TOP_N", 4)),
        "sector_rotation_min_rs": float(getattr(config, "SWING_SECTOR_ROTATION_MIN_RS", 0.0)),
        "max_extension_pct": float(getattr(config, "SWING_MAX_EXTENSION_PCT", 0.10)),
    }


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def deflated_sharpe_ratio(
    daily_returns: np.ndarray, num_trials: int, sr_benchmark: float = 0.0
) -> float:
    """Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio."""
    n = len(daily_returns)
    if n < 10 or np.std(daily_returns, ddof=1) == 0:
        return 0.0
    sr_hat = float(np.mean(daily_returns) / np.std(daily_returns, ddof=1) * np.sqrt(252))
    sr_daily = float(np.mean(daily_returns) / np.std(daily_returns, ddof=1))
    z = (daily_returns - np.mean(daily_returns)) / np.std(daily_returns, ddof=1)
    skew = float(np.mean(z**3))
    kurt = float(np.mean(z**4))
    euler_gamma = 0.5772156649
    if num_trials <= 1:
        sr_star = sr_benchmark
    else:
        # Expected maximum annualized SR across num_trials independent trials (assuming trial SR variance ~ 1.0)
        z1 = math.sqrt(2.0 * math.log(num_trials))
        sr_star = sr_benchmark + (
            (1.0 - euler_gamma) * _inv_norm_approx(1.0 - 1.0 / num_trials)
            + euler_gamma * _inv_norm_approx(1.0 - 1.0 / (num_trials * math.e))
        ) * 0.5
        _ = z1
    denom_sq = max(1e-9, 1.0 - skew * sr_daily + ((kurt - 1.0) / 4.0) * (sr_daily**2))
    stat = ((sr_hat - sr_star) * math.sqrt(n - 1)) / math.sqrt(denom_sq * 252.0)
    return round(_norm_cdf(stat), 4)


def _inv_norm_approx(p: float) -> float:
    # Acklam rational approximation for standard normal inverse CDF
    if p <= 0.0:
        return -5.0
    if p >= 1.0:
        return 5.0
    a = [-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02, 1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00]
    b = [-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02, 6.680131188771972e01, -1.328068155288572e01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00, -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00, 3.754408661907416e00]
    plow = 0.02425
    phigh = 1 - plow
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p <= phigh:
        q = p - 0.5
        r = q * q
        return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)
    q = math.sqrt(-2 * math.log(1 - p))
    return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)


def summarize_positions(positions: list[SwingPositionRecord]) -> dict[str, Any]:
    n = len(positions)
    if n == 0:
        return {
            "n": 0,
            "win_rate": 0.0,
            "pf": 0.0,
            "net_pnl": 0.0,
            "exp": 0.0,
            "ci95": (0.0, 0.0),
        }
    pnls = np.array([p.net_pnl for p in positions], dtype=float)
    wins = pnls[pnls > 0]
    losses = pnls[pnls <= 0]
    pf = float(wins.sum() / abs(losses.sum())) if losses.sum() < 0 else (99.9 if wins.sum() > 0 else 0.0)
    mean_exp = float(np.mean(pnls))
    se = float(np.std(pnls, ddof=1) / math.sqrt(n)) if n > 1 else 0.0
    ci_low = round(mean_exp - 1.96 * se, 2)
    ci_high = round(mean_exp + 1.96 * se, 2)
    return {
        "n": n,
        "win_rate": round(len(wins) / n * 100.0, 2),
        "pf": round(pf, 2),
        "net_pnl": round(float(pnls.sum()), 2),
        "exp": round(mean_exp, 2),
        "ci95": (ci_low, ci_high),
    }


def outlier_removal_table(positions: list[SwingPositionRecord]) -> list[tuple[str, dict[str, Any]]]:
    sorted_pos = sorted(positions, key=lambda p: p.net_pnl, reverse=True)
    out = []
    for k, label in [(0, "All"), (1, "-Top1"), (2, "-Top2"), (3, "-Top3")]:
        subset = sorted_pos[k:] if len(sorted_pos) > k else []
        out.append((label, summarize_positions(subset)))
    return out


def run_walkforward_experiment(
    name: str,
    overrides: dict[str, Any],
    stock_dfs: dict[str, pd.DataFrame],
    bench_df: pd.DataFrame,
    windows: list[tuple[pd.Timestamp, pd.Timestamp]],
    num_trials_for_dsr: int = 1,
    baseline_window_exps: list[float] | None = None,
) -> dict[str, Any]:
    params = baseline_kwargs()
    params.update(overrides)

    all_positions: list[SwingPositionRecord] = []
    all_daily_rets: list[float] = []
    win_rows: list[dict[str, Any]] = []

    for idx, (w_start, w_end) in enumerate(windows, 1):
        # Strictly truncate all data at w_end (no future bars in this window)
        sub_stocks: dict[str, pd.DataFrame] = {}
        for sym, df in stock_dfs.items():
            sub_df = df[df.index <= w_end].copy()
            effective_len = (
                len(sub_df[sub_df.index >= "2025-04-07"])
                if sym.upper() == "SIEMENS"
                else len(sub_df)
            )
            if effective_len >= WARMUP_BARS + 30:
                sub_stocks[sym] = sub_df
        sub_bench = bench_df[bench_df.index <= w_end].copy()

        bt = SwingPortfolioBacktester(**params)
        res = bt.run(
            watchlist_dfs=sub_stocks,
            benchmark_df=sub_bench,
            test_start_date=w_start,
        )
        pos_list: list[SwingPositionRecord] = res["positions"]
        all_positions.extend(pos_list)

        d_recs = res.get("daily_records", [])
        if len(d_recs) > 1:
            eq_s = pd.Series([d["equity"] for d in d_recs], dtype=float)
            rets = eq_s.pct_change().dropna().values
            all_daily_rets.extend(rets.tolist())

        trend_bh = compute_nifty_sma200_trend_pct(bench_df, w_start, w_end)
        win_rows.append(
            {
                "window": f"W{idx}",
                "start": w_start.strftime("%Y-%m-%d"),
                "end": w_end.strftime("%Y-%m-%d"),
                "positions": res["total_trades"],
                "win_rate": res["win_rate"],
                "pf": res["profit_factor"],
                "exp": res["expectancy_per_trade"],
                "net_pnl": res["net_pnl"],
                "roi_pct": res["roi_pct"],
                "cagr_pct": res["cagr_pct"],
                "max_dd": res["max_drawdown_pct"],
                "exposure_pct": res["exposure_pct"],
                "nifty_bh": res["benchmark_buy_and_hold_pct"],
                "nifty_trend": trend_bh,
            }
        )

    agg = summarize_positions(all_positions)
    outliers = outlier_removal_table(all_positions)
    max_dd_worst = max(r["max_dd"] for r in win_rows) if win_rows else 0.0
    avg_exp_pct = round(sum(r["exposure_pct"] for r in win_rows) / len(win_rows), 2)
    dsr = deflated_sharpe_ratio(np.array(all_daily_rets, dtype=float), num_trials=num_trials_for_dsr)

    wins_vs_base = None
    if baseline_window_exps is not None:
        wins_vs_base = sum(
            1 for r, b_exp in zip(win_rows, baseline_window_exps) if r["exp"] > b_exp
        )

    print(f"\n=== EXPERIMENT {name} ===")
    print(
        f"Pooled Pos={agg['n']} | WR={agg['win_rate']:.2f}% | PF={agg['pf']:.2f} | "
        f"NetPnL=Rs.{agg['net_pnl']:,.2f} | Exp=Rs.{agg['exp']:,.2f}/pos "
        f"(95% CI [{agg['ci95'][0]:,.1f}, {agg['ci95'][1]:,.1f}]) | "
        f"WorstWinDD={max_dd_worst:.2f}% | AvgExp={avg_exp_pct:.1f}% | DSR(N={num_trials_for_dsr})={dsr:.4f}"
        + (f" | BeatBase={wins_vs_base}/{len(win_rows)}" if wins_vs_base is not None else "")
    )
    print(
        "Win  | Range                 | Pos | WR%   | PF   | Exp(Rs) | NetPnL(Rs) | ROI%   | MaxDD% | Exp%  | NIFTY% | Trend%"
    )
    for r in win_rows:
        print(
            f"{r['window']:<4} | {r['start']}..{r['end']} | {r['positions']:>3} | "
            f"{r['win_rate']:>5.1f} | {r['pf']:>4.2f} | {r['exp']:>7.1f} | "
            f"{r['net_pnl']:>10.1f} | {r['roi_pct']:>6.2f} | {r['max_dd']:>6.2f} | "
            f"{r['exposure_pct']:>5.1f} | {r['nifty_bh']:>6.2f} | {r['nifty_trend']:>6.2f}"
        )
    out_str = " | ".join(
        f"{lbl}: n={d['n']}, PnL={d['net_pnl']:,.1f}, WR={d['win_rate']:.1f}%, PF={d['pf']:.2f}"
        for lbl, d in outliers
    )
    print(f"Outliers -> {out_str}")

    return {
        "name": name,
        "windows": win_rows,
        "agg": agg,
        "outliers": outliers,
        "max_dd_worst": max_dd_worst,
        "avg_exposure_pct": avg_exp_pct,
        "dsr": dsr,
        "wins_vs_base": wins_vs_base,
    }


def get_experiment_catalog(stock_dfs: dict[str, pd.DataFrame], bench_df: pd.DataFrame) -> dict[str, dict[str, Any]]:
    pit_top50 = build_pit_turnover_universe(stock_dfs, bench_df.index, top_n=50)
    return {
        "B0": {},
        # Agenda A: Cost Efficiency
        "A1_SCORE85": {"min_conviction_score": 85.0},
        "A1_SCORE90": {"min_conviction_score": 90.0},
        "A2_MIN25K": {"min_position_notional": 25_000.0},
        # Agenda B: Signal Quality Ablation
        "B1_NO_RS": {"require_positive_rs": False},
        "B2_NO_RVOL": {"min_rvol": 0.0},
        "B3_NO_ADX": {"min_adx": 0.0},
        "B4_NO_52WH": {"min_dist_to_52w_high_pct": 0.0},
        "B5_NO_SECRS": {"require_sector_rs": False},
        # Agenda C: Regime & Exposure
        "C1_BREADTH50": {"regime_mode": "BREADTH_50DMA", "breadth_threshold": 0.50},
        "C2_RVOL18": {"regime_mode": "REALIZED_VOL", "vol_threshold_pct": 18.0},
        "C3_HALFSIZE": {"regime_mode": "HALF_SIZE_WEAK"},
        "C4_NOMACRO": {"use_macro_filter": False},
        # Agenda D: Exits
        "D1_ATR_ONLY_25": {"exit_mode": "ATR_ONLY", "atr_trail_mult": 2.5},
        "D2_TIME_STOP": {"exit_mode": "TIME_STOP_ONLY"},
        "D3_NO_PARTIAL": {"use_partial_profit": False},
        # Agenda E: Sizing (25% cap + 0.5-1.0% risk, 2/3/4 slots)
        "E1_2S_25C_1R": {"max_open_positions": 2, "max_allocation_per_stock": 0.25, "risk_pct_override": 0.010},
        "E2_3S_25C_1R": {"max_open_positions": 3, "max_allocation_per_stock": 0.25, "risk_pct_override": 0.010},
        "E3_4S_25C_1R": {"max_open_positions": 4, "max_allocation_per_stock": 0.25, "risk_pct_override": 0.010},
        "E4_4S_25C_05R": {"max_open_positions": 4, "max_allocation_per_stock": 0.25, "risk_pct_override": 0.005},
        # Agenda F: Point-in-time Universe
        "F1_PIT_TOP50": {"pit_eligible_symbols_by_date": pit_top50},
    }


def run_final_holdout(exp_name: str, overrides: dict[str, Any]) -> None:
    print("\n" + "=" * 90)
    print(f"SEALED ONE-TIME HOLDOUT EVALUATION (2026-05-25 to 2026-11-25) | Config={exp_name}")
    print(f"Git Commit: {get_git_commit()}")
    print("=" * 90)
    stock_dfs, bench_df = load_cached_universe(include_holdout=True)
    stock_dfs = {
        sym: df
        for sym, df in stock_dfs.items()
        if (len(df[df.index >= "2025-04-07"]) if sym.upper() == "SIEMENS" else len(df))
        >= WARMUP_BARS + 30
    }
    params = baseline_kwargs()
    params.update(overrides)
    bt = SwingPortfolioBacktester(**params)
    res = bt.run(
        watchlist_dfs=stock_dfs,
        benchmark_df=bench_df,
        test_start_date=HOLDOUT_START,
    )
    pos_list: list[SwingPositionRecord] = res["positions"]
    agg = summarize_positions(pos_list)
    outliers = outlier_removal_table(pos_list)
    trend_bh = compute_nifty_sma200_trend_pct(bench_df, HOLDOUT_START, bench_df.index[-1])
    print(
        f"Holdout Pos={agg['n']} | WR={agg['win_rate']:.2f}% | PF={agg['pf']:.2f} | "
        f"NetPnL=Rs.{agg['net_pnl']:,.2f} | ROI={res['roi_pct']:.2f}% | CAGR={res['cagr_pct']:.2f}% | "
        f"MaxDD={res['max_drawdown_pct']:.2f}% | Exp=Rs.{agg['exp']:,.2f}/pos "
        f"(95% CI [{agg['ci95'][0]:,.1f}, {agg['ci95'][1]:,.1f}]) | "
        f"Exposure={res['exposure_pct']:.1f}% | NIFTY B&H={res['benchmark_buy_and_hold_pct']:.2f}% | "
        f"NIFTY Trend={trend_bh:.2f}%"
    )
    out_str = " | ".join(
        f"{lbl}: n={d['n']}, PnL={d['net_pnl']:,.1f}, WR={d['win_rate']:.1f}%, PF={d['pf']:.2f}"
        for lbl, d in outliers
    )
    print(f"Holdout Outliers -> {out_str}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Walk-forward quantitative research harness")
    parser.add_argument("--experiment", type=str, default="B0")
    parser.add_argument("--suite", type=str, default="", help="Run suite: A, B, C, D, E, F, or ALL")
    parser.add_argument("--run-final-holdout", action="store_true")
    parser.add_argument("--trials", type=int, default=20, help="Total trials N for DSR calculation")
    args = parser.parse_args()

    print(f"Git Commit: {get_git_commit()} | Mode: {config.TRADING_MODE} | Budget: Rs.{config.SWING_CAPITAL_BUDGET:,.0f}")
    if args.run_final_holdout:
        stock_dfs, bench_df = load_cached_universe(include_holdout=True)
        catalog = get_experiment_catalog(stock_dfs, bench_df)
        if args.experiment not in catalog:
            raise ValueError(f"Unknown experiment: {args.experiment}")
        run_final_holdout(args.experiment, catalog[args.experiment])
        return

    stock_dfs, bench_df = load_cached_universe(include_holdout=False)
    windows = build_walkforward_windows(bench_df)
    print(f"Pre-Holdout Data: {bench_df.index[0].strftime('%Y-%m-%d')} to {bench_df.index[-1].strftime('%Y-%m-%d')} ({len(bench_df)} bars)")
    print(f"Walk-Forward Windows ({len(windows)}): " + ", ".join(f"W{i+1}[{s.strftime('%Y-%m-%d')}..{e.strftime('%Y-%m-%d')}]" for i, (s, e) in enumerate(windows)))

    catalog = get_experiment_catalog(stock_dfs, bench_df)
    base_res = run_walkforward_experiment("B0", catalog["B0"], stock_dfs, bench_df, windows, num_trials_for_dsr=1)
    base_exps = [r["exp"] for r in base_res["windows"]]

    if args.suite:
        s = args.suite.upper()
        if s == "ALL":
            keys = [k for k in catalog if k != "B0"]
        else:
            keys = [k for k in catalog if k.startswith(s) and k != "B0"]
    elif args.experiment != "B0":
        keys = [args.experiment]
    else:
        keys = []

    for k in keys:
        if k not in catalog:
            raise ValueError(f"Unknown experiment: {k}")
        run_walkforward_experiment(
            k,
            catalog[k],
            stock_dfs,
            bench_df,
            windows,
            num_trials_for_dsr=args.trials,
            baseline_window_exps=base_exps,
        )


if __name__ == "__main__":
    main()
