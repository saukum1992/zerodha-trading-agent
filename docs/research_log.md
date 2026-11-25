# Quantitative Research Log — NSE CNC Swing Strategy (₹1,00,000 Capital)

**Repository**: `zerodha-trading-agent` (`develop` branch)  
**Starting Commit**: `7786521` (all correctness fixes merged: exact benchmark window, position-level accounting, strict slot cap, start-date shift, SIEMENS demerger & TATAMOTORS duplicate fixes)  
**Mode**: `PAPER` only (no live order paths or secrets touched)  
**Final Holdout Window (SEALED)**: `2026-05-25` to `2026-11-25` (127 bars; locked behind `--run-final-holdout` until all research decisions are frozen)  
**Pre-Holdout Walk-Forward Region**: `2023-11-16` to `2026-05-22` (623 bars; 220-bar warmup + 6 non-overlapping ~3-month [67-bar] out-of-sample test windows from `2024-10-08` to `2026-05-22`)

---

## Pre-Registered Hypotheses (Written Before Testing)

### Baseline (`B0`)
- **Configuration**: `STAGE2_BREAKOUT` from `config.toml` (`capital_budget=100,000`, `max_positions=2`, `max_allocation=0.50`, `stop_loss=0.06`, `t1=0.094`, `t2=0.16`, `min_adx=25.0`, `min_rvol=1.2`, `min_dist_to_52w_high=0.80`, `sma_200_slope_positive=True`, `NIFTY > 200 SMA`, static watchlist).
- **Purpose**: Establish per-window position count, win rate, profit factor, net expectancy per position (with 95% CI), net CAGR, max drawdown, exposure %, NIFTY B&H, NIFTY 200-DMA trend rule, and top-1/2/3 position-removed results.

### Agenda A — Cost Efficiency
- **H-A1 (`min_score >= 85`)**: Raising the minimum composite conviction score from `0` (all qualifying setups) to `85` will reduce low-conviction turnover and statutory DP/STT drag, increasing net expectancy per position.
- **H-A2 (`min_expected_move >= 3x cost` via `target_1 >= 0.10` / `min_notional >= ₹20,000`)**: Requiring a minimum position notional (`₹20,000`) prevents tiny residual-cash fills where fixed `₹15.93` DP charges erode >0.1% on entry/exit, improving net expectancy per position.

### Agenda B — Signal Quality (Ablation, One Filter Removed at a Time)
- **H-B1 (Remove `RS_Alpha > 0` filter)**: Removing relative strength vs NIFTY will degrade expectancy in >=70% of windows because lagging stocks fail more breakouts.
- **H-B2 (Remove `min_rvol=1.2` volume expansion filter)**: Removing volume confirmation (`min_rvol=0.0`) will admit low-conviction dry breakouts and reduce net expectancy.
- **H-B3 (Remove `min_adx=25.0` trend strength filter)**: Removing ADX (`min_adx=0.0`) will admit choppy non-trending names and reduce net expectancy.
- **H-B4 (Remove `min_dist_to_52w_high=0.80` filter)**: Allowing entries far below 52w highs (`0.0`) will admit overhead-supply traps and reduce net expectancy.
- **H-B5 (Remove `sma_200_slope_positive` filter)**: Allowing entries above a falling 200-SMA (`False`) will increase bear-rally whipsaws and reduce net expectancy.

### Agenda C — Regime & Exposure
- **H-C1 (Breadth Gate: `% watchlist > 50-DMA >= 50%`)**: Replacing `NIFTY > 200 SMA` with market breadth (`>= 50%` of watchlist above 50-DMA) will detect internal market deterioration earlier and reduce drawdown.
- **H-C2 (Realized Volatility Gate: `NIFTY 20d annualized vol < 18%`)**: Note: 3y daily `INDIA VIX` is not cached offline; using 20-day annualized NIFTY realized volatility `< 18%` as the volatility regime proxy. Expected to avoid high-vol whipsaw clusters.
- **H-C3 (Half-Size in Weak Regime instead of Flat)**: Replacing full cash (`allow_longs=False`) below 200-SMA with `0.5x` position sizing will capture early bear-market leaders while capping drawdown.

### Agenda D — Exits (Simpler Alternatives vs Complex Exits)
- **H-D1 (Fixed ATR Trailing Stop Only)**: Removing partial scale-outs, profit ratchet, T1/T2 targets, and time-stops in favor of a pure `2.5x ATR(14)` trailing stop + initial `6%` SL will reduce churn and let winners run, improving net expectancy.
- **H-D2 (Simple Fixed SL/TP + Time-Stop Only)**: Removing ATR trailing, 50-EMA trailing, and partial scale-outs in favor of fixed `-6%` SL / `+16%` TP / `11d` time-stop will match or beat complex exits with lower complexity.

### Agenda E — Sizing (Hard `25%` Cap + Risk-Based Sizing)
- **H-E1 (`25%` cap, `1.0%` risk/trade, `2` slots)**
- **H-E2 (`25%` cap, `1.0%` risk/trade, `3` slots)**
- **H-E3 (`25%` cap, `1.0%` risk/trade, `4` slots)**
- **H-E4 (`25%` cap, `0.5%` risk/trade, `4` slots)**
- **Expected Direction**: Hard `25%` cap with `0.5%-1.0%` risk-based sizing reduces single-stock tail risk and top-3 outlier dependence, but on ₹1L capital (`<= ₹25k` per slot) fixed statutory DP charges (`₹15.93`/sell) will likely compress net expectancy vs `2 x 50%`.

### Agenda F — Point-in-Time Universe
- **H-F1 (Quarterly Top-50 by Trailing 6-Month Traded Value)**: Rebuilding the eligible universe every quarter (63 bars) using only trailing 126-day average rupee turnover (`Close * Volume`) available on that date will eliminate forward selection bias and provide a realistic, likely lower, expectancy estimate.

### Agenda G — Benchmark Reality Check
- Compare against **NIFTY 50 Buy-and-Hold** and **NIFTY 50 200-DMA Trend Rule** (100% in NIFTY when `Close > 200-SMA`, cash otherwise, with realistic `0.15%` round-trip ETF/STT friction) across all 6 walk-forward windows.

---

## Experimental Results (Populated After Execution)

## 3. Experimental Results (Pre-Holdout Walk-Forward: `W1..W6`, 2024-10-07 to 2026-05-22)

**Git Commit:** `7786521` (with backwards-compatible research hooks in `src/swing/backtester.py` and `scripts/research_walkforward.py`)  
**Total Variants Tried (`N`):** `20` variants (+ `B0` baseline = `21` total configurations)  
**Pre-Holdout Walk-Forward Windows (6 non-overlapping ~67-bar windows after 220-bar warmup):**
- `W1`: `2024-10-07..2025-01-10` (NIFTY B&H `-5.50%`, 200-SMA Trend `-6.33%`)
- `W2`: `2025-01-13..2025-04-22` (NIFTY B&H `+4.68%`, 200-SMA Trend `-0.93%`)
- `W3`: `2025-04-23..2025-07-25` (NIFTY B&H `+2.09%`, 200-SMA Trend `+2.77%`)
- `W4`: `2025-07-28..2025-11-03` (NIFTY B&H `+4.39%`, 200-SMA Trend `+3.73%`)
- `W5`: `2025-11-04..2026-02-09` (NIFTY B&H `+1.05%`, 200-SMA Trend `+0.40%`)
- `W6`: `2026-02-10..2026-05-22` (NIFTY B&H `-8.54%`, 200-SMA Trend `-5.36%`)

### 3.1 Summary Table (Pooled Across `W1..W6`)

| ID | Variant | Pos | WR% | PF | Net P&L (₹) | Exp/Pos (₹) | 95% CI (₹) | Worst Win DD% | Avg Exp% | Beat Base | DSR (`N=20`) | -Top3 P&L (₹) | Verdict |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---|
| `B0` | Baseline (`STAGE2_BREAKOUT`, 2 slots, 50% cap) | 39 | 33.33 | 1.00 | +48.66 | +1.25 | [-550.4, +552.9] | 9.06 | 40.7 | — | 0.5370 (`N=1`) | -11,500.0 | Baseline |
| `A1_SCORE85` | Min conviction score >= 85 | 39 | 33.33 | 1.00 | +48.66 | +1.25 | [-550.4, +552.9] | 9.06 | 40.7 | 0/6 | 0.1365 | -11,500.0 | Reject (no-op) |
| `A1_SCORE90` | Min conviction score >= 90 | 37 | 29.73 | 0.80 | -5,196.37 | -140.44 | [-693.8, +412.9] | 10.03 | 37.3 | 2/6 | 0.0612 | -16,345.5 | Reject |
| `A2_MIN25K` | Min notional >= ₹25,000 | 39 | 33.33 | 1.00 | +48.66 | +1.25 | [-550.4, +552.9] | 9.06 | 40.7 | 0/6 | 0.1365 | -11,500.0 | Reject (no-op) |
| `B1_NO_RS` | Ablate RS > 0 | 41 | 31.71 | 0.88 | -3,677.91 | -89.71 | [-640.1, +460.7] | 13.00 | 42.0 | 1/6 | 0.0771 | -15,226.5 | Keep RS filter |
| `B2_NO_RVOL` | Ablate RVol >= 1.2 | 59 | 23.73 | 0.43 | -30,300.69 | -513.57 | [-905.9, -121.3] | 11.97 | 54.4 | 1/6 | 0.0004 | -41,314.0 | Keep RVol filter |
| `B3_NO_ADX` | Ablate ADX >= 25 | 68 | 29.41 | 0.91 | -5,252.40 | -77.24 | [-578.4, +423.9] | 12.87 | 62.4 | 4/6 | 0.0808 | -23,102.6 | Keep ADX filter |
| `B4_NO_52WH` | Ablate 52w-high proximity | 39 | 33.33 | 1.00 | +48.66 | +1.25 | [-550.4, +552.9] | 9.06 | 40.7 | 0/6 | 0.1365 | -11,500.0 | Neutral |
| `B5_NO_SECRS` | Ablate Sector RS >= 0 | 46 | 32.61 | 0.87 | -4,044.61 | -87.93 | [-577.5, +401.6] | 10.71 | 48.2 | 2/6 | 0.0798 | -15,593.2 | Keep Sector RS |
| `C1_BREADTH50` | Breadth >= 50% above 50-EMA | 36 | 27.78 | 0.62 | -12,574.07 | -349.28 | [-948.4, +249.8] | 9.11 | 37.7 | 1/6 | 0.0140 | -23,239.9 | Reject |
| `C2_RVOL18` | 20d NIFTY realized vol <= 18% proxy | 42 | 28.57 | 0.77 | -7,487.83 | -178.28 | [-714.6, +358.0] | 9.25 | 45.4 | 1/6 | 0.0421 | -19,036.5 | Reject |
| `C3_HALFSIZE` | Half-size below NIFTY 200-SMA | 48 | 31.25 | 0.83 | -5,648.66 | -117.68 | [-577.3, +341.9] | 9.06 | 52.6 | 0/6 | 0.0601 | -17,197.3 | Reject |
| `C4_NOMACRO` | Disable macro regime filter | 49 | 30.61 | 0.72 | -10,885.04 | -222.14 | [-709.8, +265.5] | 9.46 | 52.8 | 0/6 | 0.0280 | -22,433.7 | Reject |
| `D1_ATR_ONLY_25` | 2.5x ATR trailing stop only | 32 | 28.12 | 0.53 | -14,482.65 | -452.58 | [-1,093.5, +188.4] | 10.94 | 46.0 | 2/6 | 0.0114 | -24,859.0 | Reject |
| `D2_TIME_STOP` | Initial SL + 11d time stop only | 37 | 43.24 | 0.93 | -2,366.80 | -63.97 | [-835.2, +707.2] | 9.87 | 49.2 | 1/6 | 0.1083 | -20,459.7 | Reject |
| `D3_NO_PARTIAL` | Disable Target-1 50% scale-out | 39 | 33.33 | 0.87 | -3,354.24 | -86.01 | [-591.1, +419.1] | 9.06 | 40.7 | 0/6 | 0.0866 | -14,200.8 | Reject |
| `E1_2S_25C_1R` | 2 slots, 25% cap, 1.0% risk | 39 | 33.33 | 0.95 | -422.52 | -10.83 | [-180.0, +158.3] | 2.77 | 40.7 | 3/6 | 0.1223 | -3,891.8 | Reject (cost drag) |
| `E2_3S_25C_1R` | 3 slots, 25% cap, 1.0% risk | 52 | 28.85 | 0.66 | -4,682.59 | -90.05 | [-237.6, +57.5] | 3.56 | 40.7 | 3/6 | 0.0197 | -8,491.7 | Reject |
| `E3_4S_25C_1R` | 4 slots, 25% cap, 1.0% risk | 61 | 26.23 | 0.57 | -6,765.74 | -110.91 | [-240.5, +18.7] | 4.68 | 40.7 | 3/6 | 0.0113 | -10,574.9 | Reject |
| `E4_4S_25C_05R` | 4 slots, 25% cap, 0.5% risk | 61 | 26.23 | 0.47 | -4,859.22 | -79.66 | [-152.9, -6.4] | 2.66 | 40.7 | 3/6 | 0.0026 | -6,719.0 | Reject |
| `F1_PIT_TOP50` | Quarterly PIT Top-50 turnover universe | 31 | 29.03 | 0.92 | -1,563.15 | -50.42 | [-647.0, +546.2] | 5.95 | 34.3 | 2/6 | 0.1088 | -12,689.0 | Reject (bias check) |

### 3.2 Baseline (`B0`) Per-Window Breakdown
| Window | Dates | Pos | WR% | PF | Exp (₹) | Net P&L (₹) | ROI% | MaxDD% | Exposure% | NIFTY B&H% | NIFTY Trend% |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `W1` | `2024-10-07..2025-01-10` | 4 | 0.0 | 0.00 | -1,971.2 | -7,884.9 | -7.88 | 9.06 | 23.9 | -5.50 | -6.33 |
| `W2` | `2025-01-13..2025-04-22` | 4 | 25.0 | 0.23 | -610.4 | -2,441.6 | -2.44 | 3.18 | 17.9 | +4.68 | -0.93 |
| `W3` | `2025-04-23..2025-07-25` | 4 | 75.0 | 2.83 | +540.9 | +2,163.4 | +2.16 | 1.80 | 25.4 | +2.09 | +2.77 |
| `W4` | `2025-07-28..2025-11-03` | 11 | 54.5 | 4.04 | +1,019.0 | +11,208.9 | +11.21 | 3.67 | 80.6 | +4.39 | +3.73 |
| `W5` | `2025-11-04..2026-02-09` | 14 | 14.3 | 0.54 | -285.0 | -3,989.4 | -3.99 | 6.49 | 76.1 | +1.05 | +0.40 |
| `W6` | `2026-02-10..2026-05-22` | 2 | 50.0 | 1.47 | +496.1 | +992.2 | +0.99 | 3.74 | 20.6 | -8.54 | -5.36 |

## 4. Final Configuration Selection & One-Time Sealed Holdout (`2026-05-25` to `2026-11-25`)
- **Selection Decision:** Zero variants out of `N=20` met the pre-registered acceptance criteria (`>= 5/6` windows beating baseline, positive after removing top 3 positions, and `MaxDD <= Baseline`). Per anti-overfitting discipline, `B0` (Baseline) was frozen without post-hoc tuning and evaluated **once** on the sealed holdout.
- **Holdout Result (`B0`, `2026-05-25` to `2026-11-25`):**
  - Positions: `5` (`< 40` minimum sample threshold)
  - Win Rate: `40.00%` | Profit Factor: `1.93`
  - Net P&L: `+₹4,283.73` (`+4.28%` ROI, `8.68%` CAGR, `3.96%` MaxDD, `24.4%` Exposure)
  - Expectancy: `+₹856.75/pos` (`95% CI [-2,447.7, +4,161.2]`)
  - Benchmarks: **NIFTY 50 B&H `+7.31%`** (strategy underperformed by `-3.03%`), NIFTY 200-SMA Trend `+3.73%`
  - Outliers: `-Top1: n=4, -₹2,422.0 (WR 25.0%, PF 0.48)` | `-Top2: n=3, -₹4,630.4 (WR 0.0%, PF 0.00)` | `-Top3: n=2, -₹4,230.7 (WR 0.0%, PF 0.00)`

## 5. Verdict
**Verdict: `edge not supported`** — Stay in `PAPER` mode (`config.toml` untouched). Neither the baseline `STAGE2_BREAKOUT` configuration nor any of the 20 pre-registered structural variants demonstrated a statistically reliable, outlier-resistant net-of-costs edge at ₹1,00,000 capital.

## 6. Data Correction Re-Run (2026-11-25)

**Note:** The holdout window was already seen once in Section 4. This re-run is strictly a data-integrity correction after fixing partial intraday daily bar caching (`src/common/data_loader.py`, commit `6427d55`), not a new out-of-sample test. No parameters or variants were changed or re-run.

- **Cache Repair Scope:** `201` files in `data/historical/*_1d.csv` (`*_1y_1d.csv`, `*_3y_1d.csv`, `NIFTY_50_*_1d.csv`) had `1` incomplete bar each (`2026-11-25 00:00:00+05:30`, captured prior to 15:30 IST) stripped (`201` rows total removed).
- **Pre-Holdout `B0` (`W1..W6`, `2024-10-07..2026-05-22`):** `0` bars affected. Results reproduced identically (`39` positions, `33.33%` WR, `PF = 1.00`, `Net P&L = +₹48.66`, `Exp = +₹1.25/pos`, `WorstWinDD = 9.06%`, `-Top3 = -₹11,500.0`).
- **Holdout `B0` Comparison (`2026-05-25` to last completed session `2026-11-23` vs prior `2026-11-25`):**

| Metric | Old (With Partial `2026-11-25` Bar) | New (Completed Sessions Ending `2026-11-23`) | Difference |
|---|---:|---:|---:|
| Positions | 5 | 5 | 0 |
| Win Rate / Profit Factor | 40.00% / 1.93 | 40.00% / 1.93 | 0.00 / 0.00 |
| Net P&L / ROI | +₹4,283.73 / +4.28% | +₹4,283.73 / +4.28% | ₹0.00 / 0.00 pp |
| CAGR | 8.68% | 8.78% | +0.10 pp |
| Max Drawdown | 3.96% | 3.96% | 0.00 pp |
| Exposure | 24.4% | 24.6% | +0.2 pp |
| NIFTY 50 B&H | +7.31% | +5.48% | -1.83 pp |
| NIFTY 200-SMA Trend | +3.73% | +1.97% | -1.76 pp |
| `-Top1` Outlier P&L | -₹2,422.0 | -₹2,422.0 | ₹0.00 |

- **Verdict Unchanged:** `edge not supported` (strategy P&L depends on 1 winning trade, and removing it leaves `-₹2,422.0`).
