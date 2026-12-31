# 🤖 AGENT SPECIFICATION & OPERATIONAL ARCHITECTURE

## 1. Identity & Mandate

* **Agent Name**: Zerodha Algorithmic Trading Agent
* **Target Markets**: National Stock Exchange of India (NSE) Cash Equities
* **Broker API**: Zerodha Kite Connect v3 (`kiteconnect` Python SDK)
* **Dual-Engine Architecture**:
  * **⭐ PRIMARY ENGINE (Swing Momentum)**: Multi-day Stage 2 trend breakouts on daily candles (`1d`), held for 3–15 days using Cash & Carry delivery (`CNC`). Slashes transaction friction to <3-5% of gross profits, avoids intraday 15:15 forced square-offs, and qualifies for flat **20.0% Short-Term Capital Gains (STCG Sec 111A)** tax treatment (saving >11% over 31.2% speculative tax).
  * **⚡ SECONDARY ENGINE (Intraday Scalper)**: 15-minute multi-factor ensemble (`15m`) with strict single-trade daily discipline (max 1 trade/day, whole-margin sizing, ₹1,000 risk cap) and 15:15 mandatory MIS square-off.
* **Primary Objective**: Capital preservation first, disciplined post-tax expectancy second, rigorous quantitative rule execution third.

---

## 2. Core Architectural Components

```mermaid
flowchart TD
    subgraph DataFeed ["Market Data and Exchange Layer"]
        A1["Zerodha kite-cli (JSON quotes, depth, candles)"] --> B["Candle Normalizer"]
        A2["Kite Connect API (orders, GTT, margins, portfolio)"] --> B
        A3["Financial News Feeds"] --> N["Sentiment Analyzer"]
    end

    subgraph StrategyCore ["Multi-Factor Decision Engine"]
        B --> C[Ensemble: SuperTrend + EMA + RSI]
        B --> ADX[Wilder's ADX Trend Strength]
        B --> RVol[20-SMA Relative Volume]
        B --> VWAP[Intraday VWAP Engine]
        C & ADX & RVol & VWAP --> D{Signal Gate}
        N -->|News Polarity| D
        D -->|Consensus BUY + ADX >= 22 + RVol >= 1.25x + Price >= VWAP| E[CONFIRMED BUY]
        D -->|ADX < 22 (Chop) OR RVol < 1.25x| V1[REGIME VETO - ORDER BLOCKED]
        D -->|Tech BUY + Bearish News| V2[NEWS VETO - ORDER BLOCKED]
        D -->|Tech SELL / Exit| S[EXIT SIGNAL]
    end

    subgraph ConvictionScoring ["Quantitative Conviction Ranking (100 Pts)"]
        E --> Scorer["Score = Consensus (25) + RS Alpha (20) + VWAP (15) + ADX (15) + RVol (10) + News (10) + RSI (5)"]
        Scorer --> Hurdle{"Score >= min_conviction_score (75)?"}
        Hurdle -->|Yes: A+ Setup| TopCandidates[Ranked Buying Queue]
        Hurdle -->|No| LowConviction[Skip Setup]
    end

    subgraph PreTradeValidation ["Pre-Trade Risk Validator (Signal-Execution Separation)"]
        TopCandidates --> IntentGen["Generate OrderIntent (symbol, side, qty, price, sl, tag)"]
        IntentGen --> PTV{"PreTradeValidator Gate"}
        PTV -->|Fail-Closed Check 1| PT1["Exchange Holiday and Circular Expiration Guard"]
        PTV -->|Fail-Closed Check 2| PT2["Sector Governance and Conglomerate Group Cap"]
        PTV -->|Fail-Closed Check 3| PT3["Daily Loss and Live Broker MTM Hurdle"]
        PTV -->|Fail-Closed Check 4| PT4["Independent Position Cap <= 3 Slots"]
        PTV -->|Fail-Closed Check 5| PT5["Max Order Count and Active Cooldown Check"]
        PTV -->|Approved Intent| ExecutionCore
        PTV -->|Rejected Intent| RMSBlock["RMS Block Log and Cooldown Trigger"]
    end

    subgraph ExecutionCore ["Execution Gateway (OrderManager)"]
        PTV -->|Approved| G{"TRADING_MODE"}
        G -->|PAPER| H1["Virtual Simulator (data/paper_trades.json)"]
        G -->|LIVE| H2["Zerodha Kite place_order API"]
    end
```

---

## 3. Operational State Machine & Market Timetable

The agent operates across distinct daily market phases based on Indian Standard Time (IST):

| Time Window (IST) | Market Phase | Agent Behavior |
| :--- | :--- | :--- |
| **08:00 – 09:15** | Pre-Market / Warmup | Verifies `access_token.txt` with Kite Connect, sends once-per-day Telegram login reminder (from `08:00` IST) if expired, refreshes live margins, loads instruments cache. |
| **09:15 – 09:45** | Opening Auction Buffer | Pauses new entries to avoid opening gap noise, wide bid-ask spreads, and opening whipsaws. |
| **09:45 – 11:30** | Morning Momentum Session | Actively scans watchlist every 60s, evaluates consensus, ADX, and RVol, executes top-ranked trades. |
| **11:30 – 13:15** | Midday Lunch Blackout | Freezes all new BUY orders during low-volume midday consolidation. Continuously monitors active trailing stops and targets. |
| **13:15 – 14:15** | Afternoon Institutional Session | Resumes new entries to capture European opening flow and afternoon trend expansions. |
| **14:15 – 15:15** | Late Afternoon Decay Buffer | Freezes new orders (insufficient runway before 15:15 square-off). Manages exits only. |
| **15:15 – 15:20** | Intraday Square-Off | Executes market exits for any remaining open MIS positions before Zerodha RMS levies square-off penalty charges. |
| **15:30 – 16:00** | Post-Market Ledger & Reporting | Generates trade summary, records net PnL after all statutory taxes in `paper_trades.json`. |
| **After 16:00 & Weekends** | Off-Market Idle | Normal loops pause; active positions persist; simulation available via `python trade.py test`. |

---

## 4. Quantitative Multi-Factor Conviction Model (100 Points)

Before capital is allocated, candidates must surpass a strict **$\ge 75$ point hurdle**:

$$\text{Conviction Score} = S_{\text{Consensus}} + S_{\text{Alpha}} + S_{\text{VWAP}} + S_{\text{ADX}} + S_{\text{RVol}} + S_{\text{News}} + S_{\text{RSI}}$$

1. **Strategy Consensus ($S_{\text{Consensus}}$, max 25 pts)**:
   * 3/3 Strategies agreeing: **25 pts**
   * 2/3 Strategies agreeing: **18 pts**
2. **Relative Strength Alpha vs NIFTY 50 ($S_{\text{Alpha}}$, max 20 pts)**:
   * $\text{RS} \ge +1.0\%$ 10-bar outperformance: **20 pts**
   * $\text{RS} > 0.0\%$ outperformance: **14 pts**
   * $\text{RS} \le 0.0\%$ (lagging market): **0 pts**
3. **Institutional VWAP Support ($S_{\text{VWAP}}$, max 15 pts)**:
   * $\text{Price} \ge \text{VWAP}$: **15 pts** (Price $< \text{VWAP}$ triggers hard veto)
4. **ADX Trend Strength ($S_{\text{ADX}}$, max 15 pts)**:
   * $\text{ADX}(14) \ge 25.0$: **15 pts**
   * $\text{ADX}(14) \ge 22.0$: **10 pts**
   * $\text{ADX}(14) < 22.0$: **0 pts** (Triggers hard chop veto)
5. **Relative Volume Confirmation ($S_{\text{RVol}}$, max 10 pts)**:
   * $\text{RVol} \ge 1.50\text{x}$ 20-SMA: **10 pts**
   * $\text{RVol} \ge 1.25\text{x}$ 20-SMA: **7 pts**
   * $\text{RVol} \ge 1.00\text{x}$ 20-SMA: **4 pts**
   * $\text{RVol} < 1.00\text{x}$ 20-SMA: **0 pts** (Triggers hard low-volume veto)
6. **News Sentiment ($S_{\text{News}}$, max 10 pts)**:
   * BULLISH: **10 pts** | NEUTRAL: **7 pts** | BEARISH: **0 pts** (Triggers veto)
7. **RSI Momentum Runway ($S_{\text{RSI}}$, max 5 pts)**:
   * RSI between 40.0 and 60.0 (sweet spot with runway): **5 pts**
   * RSI $< 40$ or $60–68$: **2 pts**
   * RSI $\ge 68$ (near overbought): **0 pts**

---

## 5. Non-Negotiable Risk Rules (RMS Contract)

1. **2X MIS Leverage Budgeting**:
   * Sizing is driven dynamically by `kite.margins("equity")`:
     $$\text{Daily Budget} = \text{Net Margin} \times 0.90 \times 2.0$$
   * With ₹85,727 live net margin $\rightarrow$ ₹1,54,309 total deployed exposure across **3 concentrated slots (~₹51,436 per stock)**.
2. **Hardcoded Max Daily Loss Kill-Switch & Fail-Closed Guard**:
   * If cumulative realized + mark-to-market losses hit `MAX_DAILY_LOSS` (**₹2,000.00**), the kill-switch triggers.
   * **Fail-Closed MTM**: In LIVE mode, if the broker positions API or quote feed fails for any active open position, the agent refuses to substitute entry price and **fails closed**, halting all new orders.
   * **Broker Position Loss Reconciliation**: In LIVE mode, if position retrieval fails, the agent fails closed rather than falling back to stale realized PnL.
   * **Atomic Pre-Order Recheck**: Daily loss and live MTM are recomputed immediately before placing any BUY order.
3. **Dual-Constraint Position Sizing**:
   $$\text{Quantity} = \min\left(\left\lfloor \frac{\text{Slot Budget}}{\text{Price}} \right\rfloor, \left\lfloor \frac{\text{MAX\_RISK\_PER\_TRADE}}{\text{SL Distance}} \right\rfloor\right)$$
   * With `MAX_RISK_PER_TRADE = ₹1000.00`, a single bad trade cannot damage account equity.
4. **Independent Position & Sector Governance**:
   * **Independent Gateway Position Cap**: OrderManager independently checks active position count before order placement and enforces the 3-slot cap.
   * **Fail-Closed Sector Mapping**: Every symbol must belong to a known NSE sector. Unmapped symbols trigger `REJECTED_UNMAPPED_SECTOR`.
   * **Conglomerate Group Cap**: Max 1 position across related groups (e.g., Tata, Reliance).
5. **Persistent RMS State & Cooldowns**:
   * Daily order counts and symbol cooldowns persist to `data/rms_state_{mode}.json` across process restarts.
   * **Crash-safe state files**: positions, order book, trade ledger, RMS state, GTT registry, halt lock and caches are written via `src.common.atomic_io.atomic_write_json` (unique temp file in the same directory, fsync, `os.replace`), so a crash never leaves a truncated file.
   * **Fail-closed loading**: a missing file is a fresh start, but an unreadable `active_positions_{mode}.json` or `orders_{mode}.json` raises `StateFileCorruptError` and the agent refuses to start. An unreadable `rms_state_{mode}.json` for today activates the kill-switch rather than silently clearing it. A corrupt trade ledger is renamed to `*.corrupt-<epoch>` (never overwritten) and a new ledger is started.
6. **Broker-Confirmed Emergency Kill Path**:
   * When `kill_switch_triggered` or `/kill` is received: All pending exchange orders are cancelled first; market exit orders are placed for all MIS positions; and broker positions are polled to confirm net quantities reach zero.
7. **Dynamic ATR Risk/Reward & Runner Targets**:
   * Stop-Loss: $\text{Entry} - (1.2 \times \text{ATR})$.
   * Standard Profit Target: $\text{Entry} + (2.0 \times \text{ATR})$.
   * **A+ Runner Target**: When Conviction $\ge 80$, target expands automatically to $\text{Entry} + (2.6 \times \text{ATR})$ (~4.0%–4.5%) to capture multi-hour breakout trends.
   * Trailing Stop-Loss: Activates once position reaches $+1.5\%$ profit, locking in gains.
8. **Exact Indian Frictions Accounting**:
   * All PnL calculations deduct exact Zerodha brokerage (₹20/order), STT (0.025% on sell), NSE transaction fees (0.00297%), GST (18%), stamp duty (0.003%), and SEBI turnover fees.
9. **Idempotent Order Management & Broker Reconciliation**:
   * **Deterministic Client Tags**: Every order tag is constructed as `"AGY" + sha1(f"{IST date}|{symbol}|{side}|{product}|{idempotency_key}").hexdigest()[:14].upper()`, adhering strictly to Zerodha's max 20-character alphanumeric limit.
   * **Pre-Dispatch Duplicate Prevention**: `OrderManager.place_order()` checks `self.kite.orders()` before dispatch; if an existing order shares the deterministic tag, it is adopted immediately without duplicate order placement.
   * **Explicit Exception Triaging & Recovery**: Definite broker rejections (`InputException`, `OrderException`, `PermissionException`) return `rejected`. Network disruptions/timeouts wait ~1.0s and re-poll `self.kite.orders()` by tag to recover fills that reached exchange. If unverified, the order status returns `unknown`, locking the symbol via `pending_reconcile` until `reconcile_with_broker()` confirms actual net exchange position state.
   * **Side-Aware Partial-Fill Execution**: For unfilled orders after cancellation, BUY partials auto-flatten immediately; SELL partials return `status="partial"` with filled and remaining quantities, retaining the position in state, recording partial PnL and statutory charges, and re-arming the exchange SL order without creating accidental short positions.
10. **Supervised Autonomous Continuous Loop**:
    * **Exception Triaging & Counter**: `run_continuous_loop()` wraps each `run_cycle()` invocation in an active supervisor `try/except`. `TokenException` errors pause cycles into `awaiting_auth` and dispatch a Telegram `/login` prompt for remote session recovery without incrementing `consecutive_errors`. All other failures increment `consecutive_errors` and broadcast a Telegram notification.
    * **Automated Kill Escalation**: If 3 consecutive cycle exceptions occur, the supervisor invokes `emergency_kill_and_square_off(reason="Supervisor: 3 consecutive loop exceptions")`, cancelling open orders, flattening positions, and terminating execution.
    * **Self-Healing Reset**: A clean cycle immediately resets the error counter to zero. `KeyboardInterrupt` remains preserved for graceful human operator shutdowns.

---

## 6. Real-Time News & Direct NSE Regulatory Disclosures Engine

1. **Hybrid Real-Time News Feed**:
   * **Primary Engine**: Google News India Financial RSS (`https://news.google.com/rss/search?q=...`) provides breaking articles from *Moneycontrol, Economic Times, Livemint, Business Standard, Reuters India* within 1–3 minutes of publication.
   * **Secondary Fallback**: Yahoo Finance (`yfinance`) if RSS returns fewer than 2 articles.
2. **Direct NSE Regulatory Disclosures & Red-Flag Flagger**:
   * Real-time stream from `https://www.nseindia.com/api/corporate-announcements?index=equities`.
   * Inspects corporate announcements filed under SEBI (LODR) regulations for:
     * 🚨 **Critical Red Flags (Trade Veto)**: SEBI/ED/CBI investigations, raids, summons, penalties, statutory auditor resignations, CFO/CEO resignations, NCLT CIRP insolvency filings, debt servicing defaults.
     * ⚠️ **Caution Flags**: Demergers, restructurings, negative rating outlooks, promoter pledge invocations.
     * 🎯 **Positive Catalysts**: Major order/contract wins, bonus shares, stock splits, dividend declarations.
   * Pre-trade check (`check_symbol_regulatory_flags(symbol, lookback_hours=48)`) blocks BUY orders if critical red flags exist or if the feed fails (fail closed for entries).
   * Exit safety contract: Emergency regulatory exits only trigger on `VALID` feeds with active critical flags. When the announcements feed fails or is rate-limited (`status: FAILED`), existing positions are strictly preserved and never liquidated; an hourly rate-limited Telegram alert is dispatched, and verification retries on the next cycle.

---

## 7. Mandatory Agent Rule: Continuous Documentation & In-Code Docstring Maintenance

Whenever any code change, feature enhancement, bugfix, or refactor is made in this repository:
1. **Always Update Docs & Docstrings on Commit**: The agent **MUST ALWAYS** update:
   - All `.md` files (`README.md`, `INSTRUCTIONS.md`, `AGENT.md`, `FLOW.md`, `diagram.html`, `stocks.md`).
   - All in-code header docstrings and CLI help menus (e.g., `trade.py`, `main.py`, `report.py`) to accurately reflect all available commands, options, and behaviors.
2. **No Stale Documentation**: All new CLI commands, architectural components, risk gates, and configuration options must be thoroughly reflected across both documentation files and script docstrings so they are 100% synchronized with the live codebase.
3. **Verify Standards Before Commit**: Code must satisfy `python -m pyright .` (`0 errors, 0 warnings`), `python -m ruff check .` (PEP 8 clean), and unit tests (`python -m unittest discover tests`).
4. **Mandatory Strategy Backtest Validation (`trade.py backtest` Parity)**: Whenever adding a new trading strategy or modifying any entry/exit/risk parameter in `config.toml`, **ALWAYS** run:
   - `python trade.py backtest` (exact live parity via `_build_swing_portfolio_backtester()` in `src/swing/run_backtest.py` and `train_ratio=0.50`).
   - `python trade.py backtest --wfo` (rolling walk-forward optimization across multiple folds to verify out-of-sample robustness and avoid overfitting to a single split).
   - **Never** instantiate `SwingPortfolioBacktester()` directly with class defaults or rely on a simplified scratch simulator for parameter decisions — always compare against `develop` through `_build_swing_portfolio_backtester()`.
   - Record before/after XIRR, ROI, Profit Factor, Win Rate, Max Drawdown, and Sharpe in the PR description.

---

## 8. Long-Term / Swing Momentum Trend-Following Specification & Capital Segregation Contract

### 8.1. Capital Segregation Contract
* **Intraday Engine**: Operates exclusively with `product = "MIS"` using `[risk]` `daily_budget` (derived dynamically from Zerodha Net Equity Margin $\times 2.0\text{x}$ leverage).
* **Swing / Long-Term Engine**: Operates exclusively with `product = "CNC"` using `[swing]` `capital_budget` (₹20,000 dedicated monthly systematic budget, max 2 positions, alias `[longterm]`).
* **Non-Interference Rule**: 
  1. The Intraday RMS and Swing Portfolio Manager maintain completely separate JSON ledgers (`active_positions_{mode}.json` vs `swing_portfolio_{mode}.json`).
  2. The 15:15 IST intraday emergency square-off routine strictly filters for `product == "MIS"` on the exchange; it **NEVER touches or modifies CNC positions**.
  3. Deployed swing capital is deducted strictly from `[swing]` `capital_budget` and does not diminish the intraday margin pool.

### 8.2. Quantitative Stage 2 Swing Strategy & Risk Guardrails
* **Timeframe**: Daily candles (`1d`) with 1-year lookback (`1y`).
* **Stage 2 Filter**: Price $> 50\text{-day EMA} > 200\text{-day SMA}$.
* **Momentum Breakout**: Daily Close breaking out to fresh 20-day high ($\ge 0.99 \times \text{High}_{20\text{d}}$).
* **Institutional Volume Surge**: Daily Volume $\ge 1.3\text{x}$ 50-day Volume SMA.
* **Trend Hurdle**: Wilder's Daily $\text{ADX}(14) \ge 20.0$.
* **Relative Strength vs NIFTY 50**: Outperforming the broader benchmark with strict $\text{RS} > 0.0\%$ floor.
* **Regulatory Cleanliness**: Zero active Critical Red Flags via direct NSE corporate announcement analysis.
* **Pre-Trade & Risk Guardrails**:
  * **Shared Market Hours Gate**: Swing entries and exits call `is_market_open()` and fail closed on weekends / holidays.
  * **Market Regime Validation (`HYBRID_VOL_SMA200`)**: Evaluates `NIFTY 50` 200-SMA, 50-EMA, and 20d annualized realized volatility via `MarketRegimeDetector`. Permits full sizing above `98% × 200-SMA` (scaling by `weak_size_mult = 0.50` when 20d vol > `22%`), permits `0.50x` entries below `98% × 200-SMA` when `Close >= 50-EMA` and 20d vol `<= 18%`, and vetoes downtrends/high-vol regimes.
  * **Compounding 50%-Slot Risk-Parity Sizing**: `SwingPortfolioManager.get_effective_capital_budget()` compounds realized closed-trade P&L when `compound_sizing = true`; `SwingTradingEngine` (`risk_pct = 0.040` for conviction $\ge 85$, `0.030` otherwise) and `SwingPortfolioBacktester` scale `slot_cap` and `risk_budget` by `regime_size_mult`.
  * **Unified PreTradeValidator**: PAPER and LIVE entries enforce sector limits (max 2 per sector) based on active swing portfolio.
  * **Aggregate Portfolio Open Risk Cap**: Total portfolio risk $\sum (\text{entry} - \text{stop}) \times \text{qty} \le \text{max\_portfolio\_risk\_pct} \times \text{effective\_capital\_budget}$ (8% default).
  * **Swing Daily Loss Limit & Kill-Switch**: Monitored via `swing.max_daily_loss` (default ₹1,000) halting entries upon breach.
  * **Segregated Live RMS**: Decoupled from intraday ₹1,000 per-trade risk cap, safely applying swing allocation risk limits.
* **Real Order Fill Accounting & Paper Slippage Parity**:
  * **Actual Fill Recording**: Positions are recorded using actual broker-reported fill prices (`order_res["price"]`) and filled quantities (`order_res["quantity"]`) rather than raw candle close values. Stop-loss, profit targets, and invested capital are recomputed dynamically from the true execution price.
  * **Tick-Snapped Paper Slippage**: In PAPER and TEST modes, entries (BUY up) and exits (SELL down) apply `config.PAPER_SLIPPAGE_PCT` snapped to exchange tick (₹0.05). Delivery statutory fees and P&L reflect slipped execution.
  * **Partial Fill & Partial Exit Handling**: Partial LIVE fills record only confirmed filled shares; partial exits reduce held quantity, record closed trade statistics for the closed portion, update GTT quantity, and leave the remainder in the active portfolio for subsequent cycle retry.
* **Exact Statutory Fee & DP Modeling**: Delivery trades incorporate ₹0 Zerodha brokerage, 0.1% STT buy + sell, 0.00297% NSE exchange turnover fee, SEBI turnover fees ₹10/crore, GST 18% on (Exchange + SEBI charges), 0.015% stamp duty, and ₹13.50 + 18% GST (₹15.93) DP charges debited on sell.
* **Order Accounting & Rate Limiting**: `orders_today_count` monitors all order operations (places, cancels, modifies), strictly enforcing Kite's per-second (10/s) and per-minute (200/min) limits.
* **Dynamic Multi-Tier Exits & Durable GTT Protection**:
  * **Durable Kite GTT Stop-Loss with 4% Gap Buffer**: LIVE CNC delivery entries automatically register a durable single-trigger SELL GTT stop-loss on Kite with a configurable 4% limit buffer (`swing.gtt_limit_buffer_pct = 0.04`) to withstand overnight gap-downs (MIS stops remain 0.3%).
  * **Graceful GTT Rejection & Same-Day Settlement Defense**: If Kite rejects GTT placement on same-day (T+0) purchases, the agent retries once after a delay; if still rejected, it retains the position with status `gtt_pending`, protects it under software stop-loss check, and retries GTT placement on the next cycle, strictly preventing erroneous auto-flattening of delivery holdings.
  * **Gap-Down Software Stop-Loss**: At the start of cycle evaluation, if CMP is at or below stop price, verifies broker holdings: if 0 shares remain (GTT executed), position is closed in portfolio without placing duplicate orders; if shares remain, MARKET SELL is placed and the GTT is deleted.
  * **Initial Stop-Loss**: Hard $-6.0\%$ below entry (`swing.stop_loss_pct = 0.06`).
  * **Dynamic Trailing Stop**: Daily Close breakdown below 50-day EMA (governed by configurable profit hurdle `trail_requires_profit_pct`, default `0.04` / +4.0%).
  * **Target 1 Scale-out (`+15.0%`)**: Scales out 50%, locks stop-loss to breakeven minimum, and updates exchange GTT trigger (`swing.take_profit_target_1 = 0.15`).
  * **Target 2 Runner Profit (`+25.0%`)**: Realizes full trend target (`swing.take_profit_target_2 = 0.25`).
  * **GTT Lifecycle & Registry Isolation**: GTTs are registered in `data/gtt_registry_{mode}.json` (atomic writes) and deleted on position exit. Per-cycle reconciliation in `run_cycle` only manages agent-registered GTTs (re-arming missing stops, cancelling orphan agent GTTs, and verifying broker holdings if a GTT becomes inactive). Foreign manual GTTs are strictly preserved and never modified or deleted. The `SwingTradingEngine` constructor has zero broker side effects.

---

## 9. Modular Codebase Architecture: Domain Separation & Common Services

To ensure high cohesion and loose coupling, the codebase is segregated into three distinct packages:

1. **`src.common` (Shared Infrastructure Layer)**:
   * Foundation modules imported by both intraday and swing engines with zero circular dependencies.
   * `src.common.scheduling`: Loop cadence. Next cycle = earlier of `cycle_start + poll_interval_sec` (fixed-rate, so the period no longer drifts by the cycle duration) and `bar close + 5s` (intraday only; bar grid anchored at 09:15 IST), so a freshly closed candle is evaluated promptly. It never lowers monitoring frequency; an overrunning cycle idles `min(poll, 10s)` instead of running back-to-back; Telegram commands are still polled every 2s. Swing uses the fixed-rate cadence only. Toggle bar alignment in `config.toml` (`[trading].align_to_bar_close`).
   * `src.common.auth`: Kite Connect token validation, triple-channel auth (local/Tailscale-Serve HTTP redirect callback listener via `CALLBACK_BIND_HOST`/`CALLBACK_BIND_PORT`, terminal stdin, and Telegram `/login`), `TelegramAuthController` (pre-market reminder, `TokenException` recovery & background callback polling), atomic token persistence, session cache.
   * `src.common.atomic_io`: Crash-safe JSON persistence (`atomic_write_json`, `load_json_state`, `quarantine_corrupt_file`, `StateFileCorruptError`).
   * `src.common.config`: Master `config.toml` parser, watchlist loader, official NSE sector mapping.
   * `src.common.data_loader`: Exchange historical candle loader, token mapping, candle integrity.
     * **Incremental candle fetch** (`zerodha` and `kite_cli` sources): when `data/historical/<SYM>_<period>_<interval>.csv` exists, only the tail is requested (2-day overlap intraday, 10-day daily). The overlap's closed-bar closes must match the cache within 0.1%; a mismatch (split/bonus adjustment), a stale/short/corrupt cache, an empty response or any fetch error falls back to the full-window fetch, so results equal a full fetch. Toggle in `config.toml` (`[trading].incremental_fetch_enabled`). For completed daily (`1d`) bars, when the cache already covers the window through the latest completed NSE session, the remote fetch is skipped completely (`[trading].reuse_fresh_daily_cache`). The `yfinance` path is unchanged.
   * `src.common.indicators`: Mathematical formulas for ADX, ATR, VWAP, RVol, RS, statutory fees.
   * `src.common.market_regime`: Macro NIFTY 50 trend classifier and India VIX fail-closed governor.
   * `src.common.events`: Macro risk calendar (NSE/BSE 2024-2028 holidays, holiday-shifted expiry, circular guard).
   * `src.common.pre_trade`: Institutional `PreTradeValidator` and `OrderIntent` separating signals from execution.
   * `src.common.order_manager`: Universal Kite order gateway (tick snapping, order polling, SL-limit, independent slot cap).
   * `src.common.news`: Google News RSS sentiment analyzer and direct NSE disclosures API.
   * `src.common.alerts`: Telegram notification alerts, shared remote command handlers (`src.common.alerts.remote_commands`) supporting persistent `/kill` & `/resume` halt lockfiles (`data/trading_halt_<mode>.json` surviving restarts), live Zerodha `/portfolio` account feed (holdings, margins, positions in both PAPER and LIVE modes), on-demand `/capacity [ocpus gb]` (alias `/flex`) live OCI host capacity lookup, secret-redacted `/log [n]` tailing (default/`0` = last 10 lines), `/status` (including live CMP and unrealized P&L on open positions), `/help` command reference, Tailscale-aware `/login` prompts with automatic callback guidance + fallback instructions, strict `/login` parsing with redacted error replies, and `wait_for_login_token()`.

4. **`terraform/oci` (Infrastructure-as-Code)**:
   * Modular Terraform stack (`terraform/oci/modules/{network,security,compute,backup,monitoring}`; `required_version >= 1.12.0` with native `backend "oci"` remote state in a dedicated private versioned `resources-tfstate` bucket bootstrapped via `scripts/setup_oci_tfstate_backend.py`, isolated from VM Instance Principal backup permissions) provisioning an OCI Always Free Ubuntu VM (`VM.Standard.E2.1.Micro` or `VM.Standard.A1.Flex`), VCN/subnet/security list (stateless UDP `41641` for Tailscale), Always Free `DEFAULT` OCI Vault + `SOFTWARE` key + Instance Principal Dynamic Group/IAM Policy, private Always Free Object Storage backup bucket (`zerodha-agent-state-backups`, 30-day lifecycle expiry under `snapshots/` + daily `16:05` IST `zerodha-backup.timer` sync & `--restore-if-missing` boot restore), Always Free ONS Notifications topic + Compute Monitoring alarms (CPU > 90%, Memory > 92%), free Monthly OCI Budget cost guardrail (`monthly_budget_amount = 1` + 50% actual / 100% forecast rules), OCI Compute Capacity Report monitor (`enable_capacity_monitor = true`, IAM `compute-capacity-reports` policy + `zerodha-capacity-monitor.timer` running `scripts/monitor_oci_capacity.py` for multi-size Flex ladder `2x12,2x8,1x6,1x4` plus `VM.Standard.E2.1.Micro` via batched `sendMessage`-only Telegram alerts when any size/shape becomes `AVAILABLE`), and `cloud-init` (`Asia/Kolkata` timezone, 2 GB swapfile, early Tailscale `--accept-dns=false --ssh` + `tailscale serve --bg 8765`, RAM-only Vault `.env` loader, `zerodha-agent.service`).
   * **Vault Secret Rotation (`scripts/push_env_secret.py` & `scripts/push_tailscale_secret.py`, backed by `scripts/oci_vault_common.py`)**: Reads `vault_secret_ocid` or `tailscale_auth_key_secret_ocid` from `terraform/oci/terraform.tfvars` (with `OCI_SECRET_OCID` / `OCI_TAILSCALE_SECRET_OCID` and `--secret-id` overrides), validates inputs without printing secret values (`--dry-run`; Tailscale keys read via masked prompt, `--stdin`, or `--key-file`), pushes a new `CURRENT` secret version via `oci vault secret update-base64`, and optionally restarts `zerodha-agent.service` (`--restart-vm`) or re-runs `/usr/local/bin/join-tailscale.sh` (`--rejoin-vm`) over SSH.

2. **`src.intraday` (Dedicated Intraday MIS Trading Engine)**:
   * `src.intraday.agent`: `IntradayTradingAgent` running the 15m continuous market loop and 15:15 MIS square-off.
   * `src.intraday.strategies`: Multi-strategy ensemble consensus (SuperTrend, EMA cross, RSI).
     * **SuperTrend correctness fix**: bands are seeded at the first bar with a full ATR window (warm-up bars emit signal 0), and the flip rule is the standard one (bullish trend flips only on a close below the lower band; bearish only on a close above the upper band). Previously the bands stayed NaN and the signal was stuck at +1, so the ensemble's SuperTrend voter was always BUY. Backtest figures recorded before this fix (including the tables below) were produced with the defective SuperTrend and should be regenerated.
   * `src.intraday.risk_manager`: Intraday RMS (2X MIS leverage margin, ₹2,000 daily loss kill-switch, persistent order states).
   * `src.intraday.backtester`: Intraday historical simulation backtester.

3. **`src.swing` (Dedicated Swing CNC Delivery Engine)**:
   * `src.swing.swing_engine`: `SwingTradingEngine` executing Stage 2 Momentum Trend-Following on daily candles with Kite GTT stop-loss reconciliation, real fill recording, and regulatory failure holding preservation.
   * `src.swing.position_review`: Shared daily position health evaluator (`evaluate_daily_position_health`) used identically by live `SwingTradingEngine`, `SwingBacktester`, and `SwingPortfolioBacktester` (zero drift). Default `[swing].time_stop_mode = "fixed"` (proven OOS); opt-in `"dynamic"` removes `max_holding_days` and scores open positions daily (structure EMA-20, ATR-scaled progress pace, return cushion, ADX) exiting only after consecutive weak trading sessions.
   * `src.swing.portfolio_manager`: `SwingPortfolioManager` managing segregated ₹20,000 CNC capital, position tracking, and statutory delivery fees (DP ₹15.93, STT, GST).
   * `src.swing.backtester`: `SwingBacktester` & `SwingPortfolioBacktester` with strict 3-year minimum daily data, honest sample-size gating (< 30 trades suppresses verdicts), 200-SMA warm-up without silent shortening, NIFTY 50 buy-and-hold benchmark alpha, and market regime breakdown.

---

## 10. Institutional Production Risk Audit Resolution Matrix

| Audit Area | Original Status | Identified Gap | Resolved Implementation |
| :--- | :--- | :--- | :--- |
| **Indian Market Mechanics** | ⚠️ Warn | Static holiday list ending 2027; expiry lacked holiday preponing; small static earnings sample without staleness validation. | Added unified NSE/BSE holidays (2024-2028), dynamic Thursday holiday shifting to Wednesday, fail-closed calendar expiration guard, and **`CorporateActionCalendar`** with dual-endpoint NSE integration (`/api/corporate-board-meetings` and `/api/corporates-corporateActions`) tracking earnings board meetings and ex-dates for dividends, splits, bonuses, and rights. Isolates cache files strictly by mode (`corporate_actions_calendar_live.json`), **strictly rejects `BASELINE_FIXTURE_OFFLINE` whenever `TRADING_MODE == "LIVE"`**, and fails closed on exchange feed disruption. |
| **Macro & Flow Awareness** | ⚠️ Warn | Unknown VIX cut budget by 50% instead of blocking; unmapped symbols fell into shared "General" bucket; synthetic FII/DII fallback data. | Enforced strict fail-closed policy (`allow_longs = False`) on missing VIX in `LIVE`; strict sector mapping rejecting unmapped symbols; eliminated all hardcoded fallback values and query official NSE participant API (`https://www.nseindia.com/api/fiidiiTradeReact`), failing closed on feed errors. |
| **Signal vs. Execution Separation** | ⚠️ Warn | Sizing and checks distributed; direct broker paths could bypass validator; live entry blocked by available_margin wiring bug. | Implemented `PreTradeValidator` and `OrderIntent`. Enforced mandatory pre-trade validation inside `OrderManager.place_order()` so no caller can bypass controls. Added deterministic sha1 client order tags (`AGY<hash>`), pre-dispatch idempotency check in `kite.orders()`, timeout recovery polling, and `pending_reconcile` locks to prevent duplicate order placement on network disruptions. Fixed live margin wiring to pass verified available margin into pre-trade validation. |
| **Risk & Compliance Guardrails** | ❌ Fail | Loss checks fell back to stored PnL; MTM quote failures used entry price; order manager lacked position cap; kill path didn't cancel all pending orders. | Fail-conservative MTM (marking unquoted positions at `stop_loss` rather than `entry_price`); fail-closed MTM and broker position query; atomic pre-order MTM check; independent 3-position gateway cap; persistent order count/cooldowns; broker-confirmed cancel + square-off; thread-safe throttled batched quotes (`OrderManager.get_quotes`) with >= 1.05s spacing. |
| **Test Isolation & Data Preservation** | ❌ Fail | Unit tests mutated live RMS states (`rms_state_live.json`, `orders_test.json`, etc.) in real `data/`. | Implemented `tests/_isolation.py` and `tests/test_zz_data_unchanged.py`. Patches all `DATA_DIR` references to temporary directories for each test, preventing modification, creation, or deletion of real files in `data/`. Verified byte-for-byte and mtime identical across test runs. |
| **Hallucination & Data Integrity** | ❌ Fail | News/disclosure failures became empty/SAFE; exceptions swallowed in entry path; missing technical metrics had permissive defaults. | Feeds return explicit `VALID` / `FAILED` / `UNKNOWN` states; regulatory check fails closed; missing metrics default strictly to 0 points / hard veto. Leaked socket `ResourceWarning` messages eliminated via strict `finally: session.close()` handling across all network modules. |
| **Overfitting & Stress Modes** | ⚠️ Warn | Stress checks unverified in automated tests due to Python venv path. | Repaired virtual environment configuration and expanded test suite. Enforced realistic paper execution slippage (0.05% = 0.0005) snapped to tick in paper executions and included 2-way slippage in pre-trade friction gate evaluation. Aligned 15-minute intraday backtester with live execution rules: eliminated intra-bar look-ahead bias by entering and strategy-exiting at `open[i]` based on bar `i-1` signal/ATR, calculating trailing stops strictly from bar `i-1` peak, and prioritizing stop-loss checks over targets. Made broker SDK imports strictly lazy in `src.common.auth` and `src.common.__init__` to decouple Twisted socket dependencies (`WinError 10013`), guaranteeing complete test isolation in sandboxed environments. Defaulted `use_fii_dii_flow = true` so authoritative flow failure blocks live entries out of the box. Enforced statistical sample size gate ($\ge 30$ paper trades) before live trading authorization. |

---

## 11. Strategy Expectancy & Empirical Backtest Evidence

### 11.1 True Shared-Capital Out-of-Sample Portfolio Walk-Forward Backtest (32 Stocks | 60 Days | ₹100,000 Shared Capital | MIS 2.0x Leverage | Complete Statutory Indian Taxes + 15:15 Square-Off)

To eliminate selection bias (where individual stocks pick whichever indicator happened to fit historical noise), the entire 32-asset watchlist is simulated **chronologically across a single unified portfolio with shared capital ($₹100,000$)** using a 60% Train in-sample / 40% Test out-of-sample walk-forward chronological partition.

The simulation enforces complete **Live-Gate Parity** with the production `PreTradeValidator`:
* **Chronological Walk-Forward Partitioning**: 60% Train in-sample / 40% Test out-of-sample with frozen strategy parameters. No future data leakage.
* **Concurrent Position & Allocation Caps**: Max 1 concurrent position, strictly max 1 intraday trade per day (`max_open_positions = 1`, `max_daily_trades = 1`) to eliminate statutory flat brokerage churning for MIS trades (Swing CNC is governed by `swing.max_positions = 2`).
* **Sector & Conglomerate Group Caps**: Max 2 positions per sector, max 1 position per conglomerate, plus active sector whitelist and blacklist governance.
* **Execution & Profit Architecture**: Dynamic Breakeven lock (+0.1% buffer once profit reaches +0.8x ATR), Partial Profit Taking (50% scale-out at Target 1), and Volatility-Adjusted Target Sizing with Bollinger Band upper limits and late-day runway decay.
* **Deterministic Risk Gates**: Mandatory VWAP support ($Price \ge VWAP$), Wilder's ADX trend strength ($\ge 22.0$), 20-SMA Relative Volume ($\ge 1.25\times$), 15m candle turnover ($\ge ₹5,00,000$), NIFTY 50 Macro Regime filter (halts on intraday downtrend or opening gap-down $>0.75\%$), India VIX Governor ($>22.0$ cuts budget 50%), Corporate Action blackout & unadjusted gap guards, and Multi-Factor Conviction Hurdle ($\ge 70.0$).
* **Friction & Execution Reality**: 0.05% slippage each side snapped to ₹0.05 ticks, conservative gap-through stop-loss execution ($\min(\text{open}, \text{SL}) \times (1 - \text{slip})$), full statutory Indian equity charges (₹20 flat brokerage, STT, NSE transaction charges, SEBI turnover fees with 18% GST base, stamp duty; ~₹65/trade drag), and intraday MTM daily loss kill-switch (locks day at -₹2,000 cumulative loss).

#### Out-of-Sample (OOS) Strategy Comparison (40% Test Window | Frozen Parameters | ₹100,000 Initial Capital | Max 1 Trade / Day):

| Strategy | Trades | Win Rate % | Profit Factor | Expectancy (₹/Trade) | Gross P&L | Statutory Charges | Net Realized P&L | Net ROI % | Max Drawdown % | Sample Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Ensemble Consensus** | 20 | **55.0%** | **1.60** | **+₹6.68** | **+₹1,694.25** | ₹1,560.57 | **+₹133.68** | **+0.13%** | **3.56%** | Insufficient Sample (N=20 < 30) ⚠️ |
| **EMA Crossover (9, 21)** | 20 | **55.0%** | **1.60** | **+₹6.68** | **+₹1,694.25** | ₹1,560.57 | **+₹133.68** | **+0.13%** | **3.56%** | Insufficient Sample (N=20 < 30) ⚠️ |
| **SuperTrend (10, 3.0)** | 20 | 55.0% | 1.27 | -₹25.55 | +₹955.75 | ₹1,466.67 | **-₹510.92** | -0.51% | 4.36% | Slight Friction Drag ⚠️ |
| **RSI Mean Reversion (14, 30, 70)** | 0 | N/A | N/A | N/A | ₹0.00 | ₹0.00 | **₹0.00** | 0.00% | 0.00% | Vetoed (0 trades) |

> [!WARNING]
> **Sample Size & Negative Expectancy Reality**:
> A sample size of only 20 closed trades is statistically meaningless ($N < 30$). Positive net P&L on 20 trades cannot be interpreted as an edge; when factoring realistic trade friction, turnover, and wider market sample windows, pure mechanical 15m intraday trend-following exhibits negative net expectancy. Verdicts are suppressed pending $\ge 30$ verified closed trades.

#### Full Live-Gate Parity Diagnostic (Ensemble Out-of-Sample Veto Breakdown):
During the 40% out-of-sample window, the deterministic risk gates evaluated thousands of potential setups and systematically blocked **4,464 sub-optimal entries**:
- VWAP_VETO: **1,884** candidates blocked (price trading below intraday institutional VWAP).
- VOLUME_VETO: **1,109** candidates blocked (candle volume failed .25\times$ 20-period volume SMA).
- ADX_CHOP_VETO: **624** candidates blocked (Wilder's ADX $< 22.0$ signaling sideways chop).
- MACRO_REGIME_BEARISH: **416** candidates blocked (NIFTY 50 benchmark in sustained intraday downtrend).
- DAILY_TRADE_LIMIT_VETO: **294** candidates blocked (today's limit of 1 trade reached; disciplined selectivity).
- CONVICTION_HURDLE: **80** candidates blocked (composite multi-factor conviction score $< 70.0$).
- COOLDOWN_VETO: **22** candidates blocked (symbol post-exit cooldown active).
- ALREADY_HOLDING: **21** candidates blocked (symbol already in active portfolio).

All simulation runs automatically persist granular, audit-ready artifacts to `data/backtest/` (`trades_*.csv/json`, `rejections_*.csv`, `equity_curve_*.csv`, `daily_pnl_*.csv`, `summary_*.json`).

> [!CRITICAL]
> **Key Quantitative Takeaway & Risk Governance**:
> Pure mechanical indicator entries on 15m intervals incur crushing friction costs (~₹65 per trade) and choppy whipsaws when forced to square off at 15:15 IST.
> 1. The agent enforces **`TRADING_MODE = "PAPER"`** by default.
> 2. `report.py` strictly mandates a **Statistical Confidence Sample Gate of $\ge 30$ verified closed paper trades** before any live capital deployment is permissible.

> [!CRITICAL]
> **Key Quantitative Takeaway & Risk Governance**:
> Pure mechanical indicator entries on 15m intervals incur crushing friction costs (~₹68.58 per trade) and choppy whipsaws when forced to square off at 15:15 IST.
> 1. The agent enforces **`TRADING_MODE = "PAPER"`** by default.
> 2. `report.py` strictly mandates a **Statistical Confidence Sample Gate of $\ge 30$ verified closed paper trades** before any live capital deployment is permissible.

### 11.2 Multi-Day Swing Momentum (Daily Lookback)
Simulated backtest results on 255 daily candles (1-year lookback) comparing SuperTrend (10, 3.0), EMA Crossover (9, 21), and RSI Mean Reversion (14, 30, 70) with 3% Stop-Loss and 6% Target:

| Asset | Best Strategy | Win Rate | ROI | Trades | Max DD | Recent Trade Highlights |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **ICICIBANK** | RSI (14, 30, 70) | **50.0%** | **+5.43%** | 6 | **3.99%** | Entry: ₹1,251.93 -> Exit: ₹1,326.38 (+5.95% Target Hit); Entry: ₹1,292.85 -> Exit: ₹1,369.73 (+5.95% Target Hit) |
| **ICICIBANK** | SuperTrend (10, 3.0) | 40.0% | +4.85% | 15 | 5.97% | Consistent trend capture in banking rally |
| **TCS** | RSI (14, 30, 70) | **40.0%** | **+3.27%** | 10 | **5.85%** | Entry: ₹2,273.94 -> Exit: ₹2,409.17 (+5.95% Target Hit); Entry: ₹2,051.63 -> Exit: ₹2,173.64 (+5.95% Target Hit) |
| **M&M** | EMA Cross (9, 21) | 20.0% | -6.70% | 10 | 11.81% | Entry: ₹3,131.56 -> Exit: ₹3,317.80 (+5.95% Target Hit); Entry: ₹3,129.06 -> Exit: ₹3,315.15 (+5.95% Target Hit) |
| **INFY** | SuperTrend (10, 3.0) | 32.0% | -3.63% | 25 | 12.05% | Entry: ₹981.19 -> Exit: ₹1,039.54 (+5.95% Target Hit); Entry: ₹1,085.64 -> Exit: ₹1,150.21 (+5.95% Target Hit) |
| **RELIANCE** | RSI (14, 30, 70) | 14.3% | -8.01% | 7 | 11.48% | Entry: ₹1,187.59 -> Exit: ₹1,258.22 (+5.95% Target Hit) |



