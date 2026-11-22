# 🤖 AGENT SPECIFICATION & OPERATIONAL ARCHITECTURE

## 1. Identity & Mandate

* **Agent Name**: Zerodha Algorithmic Trading Agent
* **Target Markets**: National Stock Exchange of India (NSE) Cash Equities (Intraday MIS)
* **Broker API**: Zerodha Kite Connect v3 (`kiteconnect` Python SDK)
* **Execution Paradigm**: High-conviction multi-factor consensus with 2X conservative MIS leverage, institutional volume confirmation, and quantitative regime filtering.
* **Primary Objective**: Capital preservation first, rigorous quantitative rule execution second, disciplined profit realization third.

---

## 2. Core Architectural Components

```mermaid
flowchart TD
    subgraph DataFeed ["Market Data & Exchange Layer"]
        A1[Zerodha Kite Historical API] --> B[Candle Normalizer]
        A2[Kite Connect Live Margins] --> B
        A3[Financial News Feeds] --> N[Sentiment Analyzer]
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
        TopCandidates --> IntentGen["Generate OrderIntent(symbol, side, qty, price, sl, tag)"]
        IntentGen --> PTV{PreTradeValidator Gate}
        PTV -->|Fail-Closed Check 1| PT1[Exchange Holiday & Circular Expiration Guard]
        PTV -->|Fail-Closed Check 2| PT2[Sector Governance & Conglomerate Group Cap]
        PTV -->|Fail-Closed Check 3| PT3[Daily Loss & Live Broker MTM Hurdle]
        PTV -->|Fail-Closed Check 4| PT4[Independent Position Cap <= 3 Slots]
        PTV -->|Fail-Closed Check 5| PT5[Max Order Count & Active Cooldown Check]
        PTV -->|Approved Intent| ExecutionCore
        PTV -->|Rejected Intent| RMSBlock[RMS Block Log & Cooldown Trigger]
    end

    subgraph ExecutionCore ["Execution Gateway (OrderManager)"]
        PTV -->|Approved| G{TRADING_MODE}
        G -->|PAPER| H1[Virtual Simulator data/paper_trades.json]
        G -->|LIVE| H2[Zerodha Kite place_order API]
    end
```

---

## 3. Operational State Machine & Market Timetable

The agent operates across distinct daily market phases based on Indian Standard Time (IST):

| Time Window (IST) | Market Phase | Agent Behavior |
| :--- | :--- | :--- |
| **08:45 – 09:15** | Pre-Market / Warmup | Verifies `access_token.txt` with Kite Connect, refreshes live margins, loads instruments cache. |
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
   * With `MAX_RISK_PER_TRADE = ₹600.00`, a single bad trade cannot damage account equity.
4. **Independent Position & Sector Governance**:
   * **Independent Gateway Position Cap**: OrderManager independently checks active position count before order placement and enforces the 3-slot cap.
   * **Fail-Closed Sector Mapping**: Every symbol must belong to a known NSE sector. Unmapped symbols trigger `REJECTED_UNMAPPED_SECTOR`.
   * **Conglomerate Group Cap**: Max 1 position across related groups (e.g., Tata, Reliance).
5. **Persistent RMS State & Cooldowns**:
   * Daily order counts and symbol cooldowns persist to `data/rms_state_{mode}.json` across process restarts.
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
    * **Exception Triaging & Counter**: `run_continuous_loop()` wraps each `run_cycle()` invocation in an active supervisor `try/except`. Every failure increments `consecutive_errors` and broadcasts a Telegram notification.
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
   * Pre-trade check (`check_symbol_regulatory_flags(symbol, lookback_hours=48)`) blocks BUY orders if critical red flags exist.

---

## 7. Mandatory Agent Rule: Continuous Documentation & In-Code Docstring Maintenance

Whenever any code change, feature enhancement, bugfix, or refactor is made in this repository:
1. **Always Update Docs & Docstrings on Commit**: The agent **MUST ALWAYS** update:
   - All `.md` files (`README.md`, `INSTRUCTIONS.md`, `AGENT.md`, `FLOW.md`, `diagram.html`, `stocks.md`).
   - All in-code header docstrings and CLI help menus (e.g., `trade.py`, `main.py`, `report.py`) to accurately reflect all available commands, options, and behaviors.
2. **No Stale Documentation**: All new CLI commands, architectural components, risk gates, and configuration options must be thoroughly reflected across both documentation files and script docstrings so they are 100% synchronized with the live codebase.
3. **Verify Standards Before Commit**: Code must satisfy `python -m pyright .` (`0 errors, 0 warnings`), `python -m ruff check .` (PEP 8 clean), and unit tests (`python -m unittest discover tests`).

---

## 8. Long-Term / Swing Momentum Trend-Following Specification & Capital Segregation Contract

### 8.1. Capital Segregation Contract
* **Intraday Engine**: Operates exclusively with `product = "MIS"` using `[risk]` `daily_budget` (derived dynamically from Zerodha Net Equity Margin $\times 2.0\text{x}$ leverage).
* **Swing / Long-Term Engine**: Operates exclusively with `product = "CNC"` using `[swing]` `capital_budget` (default ₹1,00,000, alias `[longterm]`).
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
  * **Market Regime Validation**: Long entries permitted only when NIFTY 50 macro regime confirms `allow_longs = True`.
  * **Unified PreTradeValidator**: PAPER and LIVE entries enforce sector limits (max 2 per sector) based on active swing portfolio.
  * **Aggregate Portfolio Open Risk Cap**: Total portfolio risk $\sum (\text{entry} - \text{stop}) \times \text{qty} \le \text{max\_portfolio\_risk\_pct} \times \text{capital\_budget}$ (3% default).
  * **Swing Daily Loss Limit & Kill-Switch**: Monitored via `swing.max_daily_loss` (default ₹3,000) halting entries upon breach.
  * **Segregated Live RMS**: Decoupled from intraday ₹600 per-trade risk cap, safely applying swing allocation risk limits.
* **Exact Statutory Fee & DP Modeling**: Delivery trades incorporate ₹0 Zerodha brokerage, 0.1% STT buy + sell, 0.00297% NSE exchange turnover fee, SEBI turnover fees ₹10/crore, GST 18% on (Exchange + SEBI charges), 0.015% stamp duty, and ₹13.50 + 18% GST (₹15.93) DP charges debited on sell.
* **Order Accounting & Rate Limiting**: `orders_today_count` monitors all order operations (places, cancels, modifies), strictly enforcing Kite's per-second (10/s) and per-minute (200/min) limits.
* **Dynamic Multi-Tier Exits**:
  * **Initial Stop-Loss**: Hard $-8.0\%$ below entry.
  * **Dynamic Trailing Stop**: Daily Close breakdown below 50-day EMA.
  * **Target 1 Scale-out (+15%)**: Locks stop-loss to breakeven minimum.
  * **Target 2 Runner Profit (+25%)**: Realizes full trend target.

---

## 9. Modular Codebase Architecture: Domain Separation & Common Services

To ensure high cohesion and loose coupling, the codebase is segregated into three distinct packages:

1. **`src.common` (Shared Infrastructure Layer)**:
   * Foundation modules imported by both intraday and swing engines with zero circular dependencies.
   * `src.common.auth`: Kite Connect token validation, automated login, session cache.
   * `src.common.config`: Master `config.toml` parser, watchlist loader, official NSE sector mapping.
   * `src.common.data_loader`: Exchange historical candle loader, token mapping, candle integrity.
   * `src.common.indicators`: Mathematical formulas for ADX, ATR, VWAP, RVol, RS, statutory fees.
   * `src.common.market_regime`: Macro NIFTY 50 trend classifier and India VIX fail-closed governor.
   * `src.common.events`: Macro risk calendar (NSE/BSE 2024-2028 holidays, holiday-shifted expiry, circular guard).
   * `src.common.pre_trade`: Institutional `PreTradeValidator` and `OrderIntent` separating signals from execution.
   * `src.common.order_manager`: Universal Kite order gateway (tick snapping, order polling, SL-limit, independent slot cap).
   * `src.common.news`: Google News RSS sentiment analyzer and direct NSE disclosures API.
   * `src.common.alerts`: Telegram notification alerts and remote control handler.

2. **`src.intraday` (Dedicated Intraday MIS Trading Engine)**:
   * `src.intraday.agent`: `IntradayTradingAgent` running the 15m continuous market loop and 15:15 MIS square-off.
   * `src.intraday.strategies`: Multi-strategy ensemble consensus (SuperTrend, EMA cross, RSI).
   * `src.intraday.risk_manager`: Intraday RMS (2X MIS leverage margin, ₹2,000 daily loss kill-switch, persistent order states).
   * `src.intraday.backtester`: Intraday historical simulation backtester.

3. **`src.swing` (Dedicated Swing CNC Delivery Engine)**:
   * `src.swing.swing_engine`: `SwingTradingEngine` executing Stage 2 Momentum Trend-Following on daily candles.
   * `src.swing.portfolio_manager`: `SwingPortfolioManager` managing segregated ₹1L CNC capital and delivery trades.

---

## 10. Institutional Production Risk Audit Resolution Matrix

| Audit Area | Original Status | Identified Gap | Resolved Implementation |
| :--- | :--- | :--- | :--- |
| **Indian Market Mechanics** | ⚠️ Warn | Static holiday list ending 2027; expiry lacked holiday preponing; small static earnings sample without staleness validation. | Added unified NSE/BSE holidays (2024-2028), dynamic Thursday holiday shifting to Wednesday, fail-closed calendar expiration guard, and **`CorporateActionCalendar`** with dual-endpoint NSE integration (`/api/corporate-board-meetings` and `/api/corporates-corporateActions`) tracking earnings board meetings and ex-dates for dividends, splits, bonuses, and rights. Isolates cache files strictly by mode (`corporate_actions_calendar_live.json`), **strictly rejects `BASELINE_FIXTURE_OFFLINE` whenever `TRADING_MODE == "LIVE"`**, and fails closed on exchange feed disruption. |
| **Macro & Flow Awareness** | ⚠️ Warn | Unknown VIX cut budget by 50% instead of blocking; unmapped symbols fell into shared "General" bucket; synthetic FII/DII fallback data. | Enforced strict fail-closed policy (`allow_longs = False`) on missing VIX in `LIVE`; strict sector mapping rejecting unmapped symbols; eliminated all hardcoded fallback values and query official NSE participant API (`https://www.nseindia.com/api/fiidiiTradeReact`), failing closed on feed errors. |
| **Signal vs. Execution Separation** | ⚠️ Warn | Sizing and checks distributed; direct broker paths could bypass validator; live entry blocked by available_margin wiring bug. | Implemented `PreTradeValidator` and `OrderIntent`. Enforced mandatory pre-trade validation inside `OrderManager.place_order()` so no caller can bypass controls. Added deterministic sha1 client order tags (`AGY<hash>`), pre-dispatch idempotency check in `kite.orders()`, timeout recovery polling, and `pending_reconcile` locks to prevent duplicate order placement on network disruptions. Fixed live margin wiring to pass verified available margin into pre-trade validation. |
| **Risk & Compliance Guardrails** | ❌ Fail | Loss checks fell back to stored PnL; MTM quote failures used entry price; order manager lacked position cap; kill path didn't cancel all pending orders. | Fail-conservative MTM (marking unquoted positions at `stop_loss` rather than `entry_price`); fail-closed MTM and broker position query; atomic pre-order MTM check; independent 3-position gateway cap; persistent order count/cooldowns; broker-confirmed cancel + square-off; thread-safe throttled batched quotes (`OrderManager.get_quotes`) with >= 1.05s spacing. |
| **Hallucination & Data Integrity** | ❌ Fail | News/disclosure failures became empty/SAFE; exceptions swallowed in entry path; missing technical metrics had permissive defaults. | Feeds return explicit `VALID` / `FAILED` / `UNKNOWN` states; regulatory check fails closed; missing metrics default strictly to 0 points / hard veto. Leaked socket `ResourceWarning` messages eliminated via strict `finally: session.close()` handling across all network modules. |
| **Overfitting & Stress Modes** | ⚠️ Warn | Stress checks unverified in automated tests due to Python venv path. | Repaired virtual environment configuration and expanded test suite. Enforced realistic paper execution slippage (0.05% = 0.0005) snapped to tick in paper executions and included 2-way slippage in pre-trade friction gate evaluation. Aligned 15-minute intraday backtester with live execution rules: eliminated intra-bar look-ahead bias by entering and strategy-exiting at `open[i]` based on bar `i-1` signal/ATR, calculating trailing stops strictly from bar `i-1` peak, and prioritizing stop-loss checks over targets. Made broker SDK imports strictly lazy in `src.common.auth` and `src.common.__init__` to decouple Twisted socket dependencies (`WinError 10013`), guaranteeing complete test isolation in sandboxed environments. Defaulted `use_fii_dii_flow = true` so authoritative flow failure blocks live entries out of the box. Enforced statistical sample size gate ($\ge 30$ paper trades) before live trading authorization. |

---

## 11. Strategy Expectancy & Empirical Backtest Evidence

### 11.1 True 15-Minute Walk-Forward Watchlist Backtests(32 Stocks | 60 Days | MIS 2.0x Leverage + Indian Taxes + 15:15 Square-Off)
Full cross-sectional simulation across **all 32 watchlist assets** in `stocks.md` (556 to 580 15m candles per stock, 503 total completed intraday trades) evaluating live execution rules: 09:45-14:15 entry window, 11:30-13:15 midday chop blackout, dynamic ATR SL ($1.2\times\text{ATR}$), dynamic ATR TP ($2.0\times\text{ATR}$), 0.05% slippage each side, flat ₹20 Zerodha brokerage + STT + GST + stamp duty per roundtrip, and mandatory 15:15 IST MIS square-off (`python trade.py backtest` or `python trade.py backtest all`):

| Symbol | Sector | Best Strategy | Trades | Win Rate % | Gross P&L | Statutory Charges | Net Realized P&L | Edge Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **ONGC** | Power, Utilities & Energy | RSI (14, 30, 70) | 11 | 45.5% | -₹42.32 | ₹774.60 | **-₹816.91** | Negative ❌ |
| **AXISBANK** | Banking & Financial Services | RSI (14, 30, 70) | 9 | 33.3% | -₹248.72 | ₹625.36 | **-₹874.09** | Negative ❌ |
| **HDFCBANK** | Banking & Financial Services | RSI (14, 30, 70) | 10 | 20.0% | -₹473.30 | ₹699.44 | **-₹1,172.74** | Negative ❌ |
| **M&M** | Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 8 | 37.5% | -₹723.54 | ₹545.65 | **-₹1,269.19** | Negative ❌ |
| **ICICIBANK** | Banking & Financial Services | RSI (14, 30, 70) | 13 | 15.4% | -₹632.76 | ₹901.03 | **-₹1,533.79** | Negative ❌ |
| **POWERGRID** | Power, Utilities & Energy | RSI (14, 30, 70) | 16 | 31.2% | -₹595.27 | ₹1,121.40 | **-₹1,716.68** | Negative ❌ |
| **RELIANCE** | Power, Utilities & Energy | RSI (14, 30, 70) | 9 | 22.2% | -₹1,144.94 | ₹621.50 | **-₹1,766.44** | Negative ❌ |
| **SBIN** | Banking & Financial Services | RSI (14, 30, 70) | 9 | 0.0% | -₹1,385.90 | ₹626.29 | **-₹2,012.19** | Negative ❌ |
| **ITC** | FMCG & Consumer Goods | RSI (14, 30, 70) | 13 | 15.4% | -₹1,156.83 | ₹909.96 | **-₹2,066.80** | Negative ❌ |
| **HINDUNILVR**| FMCG & Consumer Goods | RSI (14, 30, 70) | 16 | 37.5% | -₹1,043.93 | ₹1,107.49 | **-₹2,151.41** | Negative ❌ |
| **JSWSTEEL** | Metals & Mining | RSI (14, 30, 70) | 12 | 16.7% | -₹1,365.61 | ₹832.12 | **-₹2,197.72** | Negative ❌ |
| **HINDALCO** | Metals & Mining | RSI (14, 30, 70) | 14 | 28.6% | -₹1,228.17 | ₹973.27 | **-₹2,201.45** | Negative ❌ |
| **INDUSTOWER** | Telecom & Digital Infra | RSI (14, 30, 70) | 15 | 26.7% | -₹1,205.57 | ₹1,041.23 | **-₹2,246.81** | Negative ❌ |
| **TATASTEEL** | Metals & Mining | RSI (14, 30, 70) | 18 | 22.2% | -₹1,097.42 | ₹1,247.78 | **-₹2,345.21** | Negative ❌ |
| **BHARTIARTL** | Telecom & Digital Infra | RSI (14, 30, 70) | 12 | 0.0% | -₹1,576.92 | ₹826.65 | **-₹2,403.56** | Negative ❌ |
| **KPITTECH** | Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 16 | 25.0% | -₹1,482.38 | ₹1,108.94 | **-₹2,591.31** | Negative ❌ |
| **TATAPOWER** | Power, Utilities & Energy | RSI (14, 30, 70) | 13 | 0.0% | -₹1,782.37 | ₹902.37 | **-₹2,684.73** | Negative ❌ |
| **SUNDRMFAST** | Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 20 | 25.0% | -₹1,396.97 | ₹1,376.55 | **-₹2,773.53** | Negative ❌ |
| **IOC** | Power, Utilities & Energy | RSI (14, 30, 70) | 16 | 31.2% | -₹1,876.20 | ₹1,112.33 | **-₹2,988.54** | Negative ❌ |
| **TATACOMM** | Telecom & Digital Infra | RSI (14, 30, 70) | 14 | 7.1% | -₹2,498.15 | ₹959.13 | **-₹3,457.31** | Negative ❌ |
| **NTPC** | Power, Utilities & Energy | RSI (14, 30, 70) | 19 | 15.8% | -₹2,386.86 | ₹1,311.20 | **-₹3,698.06** | Negative ❌ |
| **HEROMOTOCO**| Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 18 | 22.2% | -₹2,622.63 | ₹1,181.82 | **-₹3,804.46** | Negative ❌ |
| **JPL** | Telecom & Digital Infra | RSI (14, 30, 70) | 15 | 6.7% | -₹3,243.40 | ₹1,021.69 | **-₹4,265.09** | Negative ❌ |
| **INFY** | Information Technology | RSI (14, 30, 70) | 22 | 13.6% | -₹2,853.31 | ₹1,521.02 | **-₹4,374.34** | Negative ❌ |
| **MOTHERSON** | Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 19 | 15.8% | -₹3,492.20 | ₹1,309.22 | **-₹4,801.42** | Negative ❌ |
| **TCS** | Information Technology | RSI (14, 30, 70) | 24 | 8.3% | -₹3,241.40 | ₹1,622.45 | **-₹4,863.83** | Negative ❌ |
| **WIPRO** | Information Technology | RSI (14, 30, 70) | 25 | 8.0% | -₹3,268.26 | ₹1,720.82 | **-₹4,989.09** | Negative ❌ |
| **TATAELXSI** | Information Technology | RSI (14, 30, 70) | 21 | 19.1% | -₹4,033.31 | ₹1,385.68 | **-₹5,418.99** | Negative ❌ |
| **BHARATFORG** | Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 17 | 5.9% | -₹4,905.58 | ₹1,140.87 | **-₹6,046.46** | Negative ❌ |
| **TMCV** | Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 17 | 0.0% | -₹5,195.69 | ₹1,157.84 | **-₹6,353.54** | Negative ❌ |
| **TMPV** | Automobiles & Auto Ancillaries | RSI (14, 30, 70) | 18 | 11.1% | -₹5,568.62 | ₹1,222.46 | **-₹6,791.08** | Negative ❌ |
| **JSFB** | Banking & Financial Services | RSI (14, 30, 70) | 24 | 16.7% | -₹6,697.17 | ₹1,591.04 | **-₹8,288.19** | Negative ❌ |

#### Watchlist Portfolio Aggregate Summary:
- **Total Watchlist Stocks Evaluated**: 32 / 32 (100% Coverage)
- **Total Intraday Trades Executed**: 503 completed roundtrips
- **Gross Portfolio Realized P&L**: -₹70,465.70
- **Total Statutory Frictions (Zerodha Brokerage + STT + GST + Stamp)**: **-₹34,499.20** (~33% of total loss from statutory drag; ~₹68.58/trade)
- **Net Portfolio Realized P&L**: -₹104,964.96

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



