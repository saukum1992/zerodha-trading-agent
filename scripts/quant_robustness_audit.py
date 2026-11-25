import json
import random
import sys
from pathlib import Path

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from src.common import config
from src.common.data_loader import get_historical_candles
from src.swing.backtester import SwingPortfolioBacktester

def main():
    print("=" * 100)
    print("🔬 QUANTITATIVE ROBUSTNESS AUDIT: TOP-WINNER SENSITIVITY, PATH DEPENDENCY & BOOTSTRAP")
    print("=" * 100)

    # 1. Load Watchlist & Benchmark
    stocks = config.load_watchlist_from_file()
    print(f"Loaded {len(stocks)} symbols from watchlist.")
    
    benchmark_df = get_historical_candles("NIFTY 50", period="3y", interval="1d")
    print(f"Loaded NIFTY 50 benchmark: {len(benchmark_df)} bars.")

    watchlist_dfs = {}
    for sym in stocks:
        df = get_historical_candles(sym, period="3y", interval="1d")
        if df is not None and len(df) >= 230:
            watchlist_dfs[sym] = df
    print(f"Successfully loaded {len(watchlist_dfs)} stock DataFrames.")

    # 2. Determine Timeline and Split using union timeline
    from src.intraday.portfolio_backtester import split_watchlist_dfs_by_time

    _, out_sample_dfs = split_watchlist_dfs_by_time(watchlist_dfs, train_ratio=0.50)
    test_start_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[0]
    test_end_dt = out_sample_dfs[list(out_sample_dfs.keys())[0]].index[-1]

    # Benchmark return over test window
    bench_sub = benchmark_df.loc[
        (benchmark_df.index >= test_start_dt) & (benchmark_df.index <= test_end_dt)
    ]
    b_start_px = float(bench_sub.iloc[0]["Close"])
    b_end_px = float(bench_sub.iloc[-1]["Close"])
    nifty_bnh_roi = round(((b_end_px - b_start_px) / b_start_px) * 100, 2)
    print(f"\n📅 Full Out-of-Sample Window: {test_start_dt.strftime('%Y-%m-%d')} to {test_end_dt.strftime('%Y-%m-%d')} ({len(bench_sub)} bars)")
    print(f"📈 NIFTY 50 Buy-and-Hold Return: {nifty_bnh_roi:+.2f}% (₹{b_start_px:,.2f} -> ₹{b_end_px:,.2f})")

    # Global timeline for start date shifting
    all_dates = sorted(list(set.union(*(set(df.index) for df in watchlist_dfs.values()))))
    test_start_idx = all_dates.index(test_start_dt)

    # 3. Configurations to Test
    configs_to_run = [
        {"name": "50% Cap (2 Slots)", "max_pos": 2, "max_alloc": 0.50},
        {"name": "25% Cap (3 Slots)", "max_pos": 3, "max_alloc": 0.25},
        {"name": "25% Cap (4 Slots)", "max_pos": 4, "max_alloc": 0.25},
    ]

    all_results = {}

    for cfg in configs_to_run:
        c_name = cfg["name"]
        print(f"\n>>> Running Backtest for Configuration: {c_name} ...")
        tester = SwingPortfolioBacktester(
            initial_capital=100000.0,
            max_open_positions=cfg["max_pos"],
            max_allocation_per_stock=cfg["max_alloc"],
            max_sector_allocation=2,
            max_conglomerate_allocation=1,
            max_portfolio_risk_pct=0.08,
            max_daily_loss=3000.0,
            trail_ema_period=50,
            trail_requires_profit_pct=0.05,
            stop_loss_pct=0.08,
            target_1_pct=0.15,
            target_2_pct=0.25,
            min_adx=20.0,
            min_rvol=1.3,
            partial_ratio=0.50,
            use_partial_profit=True,
            max_holding_days=11,
            max_extension_pct=0.10,
            sector_rotation_top_n=4,
            sector_rotation_min_rs=0.0,
            strategy_type="STAGE2_BREAKOUT",
        )
        res = tester.run(
            watchlist_dfs,
            benchmark_df=benchmark_df,
            test_start_date=test_start_dt,
            test_end_date=test_end_dt,
        )

        positions = res.get("positions", [])
        trades = res.get("trades", [])
        print(f"    Completed {len(positions)} positions ({len(trades)} legs) | Net P&L: ₹{res['net_pnl']:+,.2f} | Max DD: {res['max_drawdown_pct']:.2f}% | PF: {res.get('profit_factor', 0):.2f}")

        # Store serializable positions (one per entry) and legs
        pos_dicts = []
        for p in positions:
            pos_dicts.append({
                "position_id": p.position_id,
                "symbol": p.symbol,
                "entry_date": p.entry_date.strftime("%Y-%m-%d") if hasattr(p.entry_date, "strftime") else str(p.entry_date)[:10],
                "exit_date": p.exit_date.strftime("%Y-%m-%d") if hasattr(p.exit_date, "strftime") else str(p.exit_date)[:10],
                "entry_price": round(p.entry_price, 2),
                "avg_exit_price": round(p.avg_exit_price, 2),
                "entry_quantity": p.entry_quantity,
                "leg_count": p.leg_count,
                "gross_pnl": round(p.gross_pnl, 2),
                "charges": round(p.charges, 2),
                "net_pnl": round(p.net_pnl, 2),
                "roi_pct": round(p.roi_pct, 2),
                "holding_days": p.holding_days,
                "reason": p.reason,
                "sector": p.sector,
            })

        trade_dicts = []
        for t in trades:
            trade_dicts.append({
                "position_id": t.position_id,
                "symbol": t.symbol,
                "entry_date": t.entry_date.strftime("%Y-%m-%d") if hasattr(t.entry_date, "strftime") else str(t.entry_date)[:10],
                "exit_date": t.exit_date.strftime("%Y-%m-%d") if hasattr(t.exit_date, "strftime") else str(t.exit_date)[:10],
                "entry_price": round(t.entry_price, 2),
                "exit_price": round(t.exit_price, 2),
                "quantity": t.quantity,
                "gross_pnl": round(t.gross_pnl, 2),
                "charges": round(t.charges, 2),
                "net_pnl": round(t.net_pnl, 2),
                "roi_pct": round(t.roi_pct, 2),
                "holding_days": t.holding_days,
                "reason": t.reason,
                "sector": t.sector,
            })

        # --- A. Top-Winner Removal Analysis (Position-Level, ranked by Net P&L) ---
        sorted_by_net = sorted(pos_dicts, key=lambda x: x["net_pnl"], reverse=True)
        baseline_net = sum(p["net_pnl"] for p in pos_dicts)
        baseline_wins = [p for p in pos_dicts if p["net_pnl"] > 0]
        baseline_losses = [p for p in pos_dicts if p["net_pnl"] <= 0]
        baseline_win_rate = (len(baseline_wins) / len(pos_dicts) * 100) if pos_dicts else 0.0
        gross_win = sum(p["net_pnl"] for p in baseline_wins)
        gross_loss = abs(sum(p["net_pnl"] for p in baseline_losses))
        baseline_pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else 99.0

        top_removal = {
            "baseline": {
                "net_pnl": round(baseline_net, 2),
                "roi_pct": round((baseline_net / 100000.0) * 100, 2),
                "win_rate": round(baseline_win_rate, 2),
                "profit_factor": baseline_pf,
                "positions": len(pos_dicts),
            }
        }

        for k in [1, 2, 3]:
            if len(sorted_by_net) >= k:
                removed_positions = sorted_by_net[:k]
                rem_list = sorted_by_net[k:]
                rem_net = sum(p["net_pnl"] for p in rem_list)
                rem_wins = [p for p in rem_list if p["net_pnl"] > 0]
                rem_losses = [p for p in rem_list if p["net_pnl"] <= 0]
                rem_wr = (len(rem_wins) / len(rem_list) * 100) if rem_list else 0.0
                g_win = sum(p["net_pnl"] for p in rem_wins)
                g_loss = abs(sum(p["net_pnl"] for p in rem_losses))
                rem_pf = round(g_win / g_loss, 2) if g_loss > 0 else 99.0
                top_removal[f"minus_top_{k}"] = {
                    "removed_positions": [
                        {"symbol": p["symbol"], "entry_date": p["entry_date"], "exit_date": p["exit_date"], "net_pnl": p["net_pnl"], "roi_pct": p["roi_pct"]}
                        for p in removed_positions
                    ],
                    "net_pnl": round(rem_net, 2),
                    "roi_pct": round((rem_net / 100000.0) * 100, 2),
                    "win_rate": round(rem_wr, 2),
                    "profit_factor": rem_pf,
                }

        # --- B. Monte Carlo Block Bootstrap on Position-Level Returns ---
        pos_pnls = [p["net_pnl"] for p in pos_dicts]
        mc_rois = []
        mc_max_dds = []

        if pos_pnls:
            random.seed(42)
            np.random.seed(42)
            n_sims = 2500
            n_p = len(pos_pnls)
            block_size = min(3, n_p)
            blocks = [
                pos_pnls[i : i + block_size]
                for i in range(max(1, n_p - block_size + 1))
            ]

            for _ in range(n_sims):
                sampled_pnls: list[float] = []
                while len(sampled_pnls) < n_p:
                    blk = blocks[int(np.random.randint(0, len(blocks)))]
                    sampled_pnls.extend(blk)
                sampled_pnls = sampled_pnls[:n_p]

                curr_eq = 100000.0
                peak = 100000.0
                max_dd_val = 0.0

                for pnl in sampled_pnls:
                    curr_eq += pnl
                    if curr_eq > peak:
                        peak = curr_eq
                    dd = (peak - curr_eq) / peak if peak > 0 else 0.0
                    if dd > max_dd_val:
                        max_dd_val = dd

                final_roi = ((curr_eq - 100000.0) / 100000.0) * 100
                mc_rois.append(final_roi)
                mc_max_dds.append(max_dd_val * 100)

            mc_stats = {
                "method": f"Moving Block Bootstrap (position-level, block_size={block_size})",
                "sample_size_positions": n_p,
                "simulations": n_sims,
                "caveat": (
                    f"Bootstrap resamples only N={n_p} observed positions; it cannot create statistical "
                    "information beyond the observed sample or capture unseen market regimes."
                ),
                "median_roi": round(float(np.median(mc_rois)), 2),
                "p5_roi": round(float(np.percentile(mc_rois, 5)), 2),
                "p25_roi": round(float(np.percentile(mc_rois, 25)), 2),
                "p75_roi": round(float(np.percentile(mc_rois, 75)), 2),
                "p95_roi": round(float(np.percentile(mc_rois, 95)), 2),
                "median_max_dd": round(float(np.median(mc_max_dds)), 2),
                "p95_max_dd": round(float(np.percentile(mc_max_dds, 95)), 2),
                "prob_of_loss_pct": round(float(np.mean([1 if r < 0 else 0 for r in mc_rois])) * 100, 2),
            }
        else:
            mc_stats = {}

        all_results[c_name] = {
            "config": cfg,
            "metrics": {
                "positions_count": len(pos_dicts),
                "legs_count": len(trade_dicts),
                "win_rate": res.get("win_rate", 0),
                "profit_factor": res.get("profit_factor", 0),
                "net_pnl": res.get("net_pnl", 0),
                "roi_pct": res.get("roi_pct", 0),
                "max_drawdown_pct": res.get("max_drawdown_pct", 0),
                "total_charges": res.get("total_charges", 0),
                "benchmark_roi_pct": res.get("benchmark_buy_and_hold_pct", nifty_bnh_roi),
                "alpha_pct": res.get("alpha_pct", 0),
            },
            "top_removal": top_removal,
            "monte_carlo": mc_stats,
            "positions": pos_dicts,
            "trades": trade_dicts,
        }

    # 4. Path Dependency Sweep across 7 Shifted Start Dates (~21 trading days apart)
    print("\n>>> Running Start-Date Sensitivity Sweep across 7 monthly offsets...")
    path_dependency_results = {}
    offsets = [0, 21, 42, 63, 84, 105, 126]  # roughly 0 to 6 months offset

    for cfg in configs_to_run:
        c_name = cfg["name"]
        path_dependency_results[c_name] = []
        for off in offsets:
            start_idx = test_start_idx + off
            if start_idx >= len(all_dates) - 40:
                break
            shifted_start_dt = all_dates[start_idx]
            
            # Benchmark for this window
            b_slice = benchmark_df.loc[
                (benchmark_df.index >= shifted_start_dt) & (benchmark_df.index <= test_end_dt)
            ]
            if len(b_slice) > 1:
                b_ret = ((float(b_slice.iloc[-1]["Close"]) - float(b_slice.iloc[0]["Close"])) / float(b_slice.iloc[0]["Close"])) * 100
            else:
                b_ret = 0.0

            tester = SwingPortfolioBacktester(
                initial_capital=100000.0,
                max_open_positions=cfg["max_pos"],
                max_allocation_per_stock=cfg["max_alloc"],
                max_sector_allocation=2,
                max_conglomerate_allocation=1,
                max_portfolio_risk_pct=0.08,
                max_daily_loss=3000.0,
                trail_ema_period=50,
                trail_requires_profit_pct=0.05,
                stop_loss_pct=0.08,
                target_1_pct=0.15,
                target_2_pct=0.25,
                min_adx=20.0,
                min_rvol=1.3,
                partial_ratio=0.50,
                use_partial_profit=True,
                max_holding_days=11,
                max_extension_pct=0.10,
                sector_rotation_top_n=4,
                sector_rotation_min_rs=0.0,
                strategy_type="STAGE2_BREAKOUT",
            )
            shift_res = tester.run(
                watchlist_dfs,
                benchmark_df=benchmark_df,
                test_start_date=shifted_start_dt,
                test_end_date=test_end_dt,
            )
            path_dependency_results[c_name].append({
                "start_date": shifted_start_dt.strftime("%Y-%m-%d"),
                "end_date": test_end_dt.strftime("%Y-%m-%d"),
                "trades": len(shift_res.get("trades", [])),
                "win_rate": shift_res.get("win_rate_pct", 0),
                "net_pnl": round(shift_res.get("net_pnl", 0), 2),
                "roi_pct": round(shift_res.get("roi_pct", 0), 2),
                "max_dd_pct": round(shift_res.get("max_drawdown_pct", 0), 2),
                "benchmark_roi": round(b_ret, 2),
                "alpha": round(shift_res.get("roi_pct", 0) - b_ret, 2),
            })

    output_payload = {
        "benchmark_summary": {
            "test_start_date": test_start_dt.strftime("%Y-%m-%d"),
            "test_end_date": test_end_dt.strftime("%Y-%m-%d"),
            "nifty_bnh_roi": nifty_bnh_roi,
        },
        "configurations": all_results,
        "path_dependency": path_dependency_results,
    }

    out_file = Path("data/backtest/swing/robustness_audit_results.json")
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(output_payload, f, indent=2)
    print(f"\n✅ Audit complete! Full report written to {out_file}")

if __name__ == "__main__":
    main()
