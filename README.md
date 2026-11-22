# ⚡ Zerodha Algorithmic Trading Agent

A modular, production-ready Algorithmic Trading Agent framework built with Python and Zerodha's [Kite Connect API](https://kite.trade/) following institutional risk standards for the Indian equity market (NSE).

---

## 📊 Visual System Architecture & Flow Diagrams

The system architecture, decision tree, order execution sequence, and position lifecycle state machines are documented in native Mermaid.js:
- **Markdown Diagrams**: View [FLOW.md](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/FLOW.md) directly in GitHub or VS Code.
- **Interactive Browser Viewer**: Open **[diagram.html](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/diagram.html)** in any web browser for responsive dark-mode architecture diagrams.

---

## 🏛️ Architecture Overview

```text
zerodha-trading-agent/
├── config.toml                 # Master config (2X leverage, risk caps, intervals, swing CNC budget)
├── stocks.md                   # Single source of truth for 33 watchlist symbols (<= ₹2,500 + portfolio)
├── .env                        # Private Zerodha API credentials (git-ignored)
├── .env.example                # Template for credentials
├── trade.py                    # Human-friendly CLI runner (intraday & swing execution)
├── report.py                   # 7-day paper trading performance analytics dashboard
├── FLOW.md                     # Native Mermaid.js architecture, sequence & state diagrams
├── diagram.html                # Interactive browser viewer for Mermaid diagrams
├── INSTRUCTIONS.md             # Complete step-by-step user guide
├── AGENT.md                    # Technical architecture & quantitative operational specs
├── data/
│   ├── instruments_cache.json  # Cached 10,000+ Zerodha exchange instrument tokens
│   ├── historical/             # CSV snapshots of Zerodha historical candles
│   ├── paper_trades.json       # Roundtrip paper trade ledger with exact Indian statutory fees
│   ├── live_trades.json        # Roundtrip live trade ledger with exact Indian statutory fees
│   ├── swing_portfolio_paper.json # Real-time state of active open paper swing CNC positions
│   ├── swing_portfolio_live.json  # Real-time state of active open live swing CNC positions
│   ├── swing_trades_paper.json    # Closed swing trade ledger with holding periods & delivery fees
│   ├── swing_trades_live.json     # Closed live swing trade ledger
│   ├── active_positions_paper.json # Real-time state of active open paper MIS positions
│   ├── active_positions_live.json  # Real-time state of active open live MIS positions
│   ├── orders_paper.json       # Audit trail of paper simulated orders
│   ├── orders_live.json        # Audit trail of live exchange orders
│   └── rms_state_{mode}.json   # Persistent daily RMS kill-switch and PnL state
└── src/
    ├── common/                 # 🌐 Shared foundation modules imported by Intraday & Swing
    │   ├── auth.py             # Zerodha Kite Connect login & automated token caching
    │   ├── config.py           # Master TOML config, watchlist loader, sector mapping
    │   ├── data_loader.py      # Universal candle loader (Zerodha Kite & yfinance), token cache
    │   ├── indicators.py       # Technical indicators (ADX, ATR, VWAP, RVol, RS, statutory fees)
    │   ├── market_regime.py    # NIFTY 50 macro trend detector & India VIX governor
    │   ├── events.py           # RBI MPC calendar, budget dates, NFO expiry cache
    │   ├── order_manager.py    # Universal Kite order execution gateway & tick snapping
    │   ├── news/               # Google News RSS sentiment analyzer & direct NSE disclosures
    │   └── alerts/             # Telegram notification alerts and remote control handler
    ├── intraday/               # ⚡ Dedicated Intraday (MIS) Source Code
    │   ├── agent.py            # IntradayTradingAgent (15m continuous loop, 15:15 square-off)
    │   ├── strategies.py       # Multi-factor ensemble (SuperTrend, EMA Crossover, RSI)
    │   ├── risk_manager.py     # 2X MIS leverage budget, ₹2,000 loss kill-switch, 3 slots
    │   ├── base_strategy.py    # Abstract strategy base class
    │   └── backtester.py       # Intraday historical simulation backtester
    └── swing/                  # 📈 Dedicated Swing / Long-Term (CNC) Source Code
        ├── swing_engine.py     # Stage 2 Momentum Trend-Following system (daily candles)
        └── portfolio_manager.py # Segregated CNC capital budget (₹1L), holding tracking & delivery fees
```

---

## 🚀 Human-Friendly CLI Commands (`trade.py`)

Run commands with simple, intuitive names without passing complex runtime flags:

| Command | Action |
|---|---|
| `python trade.py scan` | Parallel scan of all 33 stocks in `stocks.md` with multi-strategy consensus, ADX, RVol, and news filter |
| `python trade.py live` | Starts the autonomous trading loop (auto-detects market hours, runs paper or live based on `config.toml`) |
| `python trade.py test` | Instant test cycle: verifies Zerodha session, scans watchlist, ranks conviction, and simulates paper trade |
| `python trade.py report` | Displays 7-day paper trading analytics (Win Rate, Profit Factor, Net PnL after all Indian statutory taxes) |
| `python trade.py portfolio` | Fetches live Demat holdings, collateral, and live available equity margin balances |
| `python trade.py news` | Scrapes latest financial news and sentiment polarity for your watchlist |
| `python trade.py disclosures` | Scans live NSE regulatory disclosures, company filings, and flags critical governance/insolvency issues |
| `python trade.py alert` | Tests Telegram bot connectivity and sends a status report message |
| `python trade.py backtest M&M` | Backtests ensemble strategies head-to-head on historical candles |
| `python trade.py swing scan` | Scans watchlist for Stage 2 Swing Momentum breakout setups on daily candles |
| `python trade.py swing run` | Executes complete swing cycle (evaluates exits + allocates segregated CNC capital) |
| `python trade.py swing portfolio` | Displays open swing holdings, buy prices, current prices, unrealized PnL, and trailing 50-EMA stops |
| `python trade.py swing history` | Displays closed swing trade history with holding periods and delivery fee breakdowns |
| `python -m unittest discover tests` | Runs the full automated test suite (safety guards, RMS, and swing momentum engine) |

---

## 📈 Swing / Long-Term Momentum Trend-Following Module (CNC Delivery)

The agent includes a dedicated Swing / Momentum Trend-Following engine (`src/swing/`) operating strictly on **NSE Cash Equity Delivery (CNC)** orders:

* **Naming & Architectural Consolidation**: The project unifies multi-day and multi-week trend-following under **`src/swing/`** and `[swing]` in `config.toml`. Both terms ("swing" and "longterm") refer to the exact same Cash & Carry (`CNC`) delivery momentum system.
* **Strict Capital Segregation**: Uses `[swing]` `capital_budget` (e.g. ₹1,00,000) completely isolated from the intraday (`[risk]` `daily_budget`). The two engines never share or cross-consume funds.
* **Zero Square-Off Interference**: Intraday 15:15 square-off specifically filters for `product == "MIS"`. Swing trades are tagged `product = "CNC"` and are **never** closed or modified by intraday square-off routines.
* **Quantitative Stage 2 Filters**:
  * **Stage 2 Uptrend Alignment**: Daily Close $> 50\text{-day EMA} > 200\text{-day SMA}$.
  * **20-Day Momentum Breakout**: Price breaking out to fresh 20-day high.
  * **Institutional Volume Expansion**: $\text{RVol} \ge 1.3\text{x}$ 50-day Volume SMA.
  * **Trend Strength**: Wilder's Daily $\text{ADX}(14) \ge 20.0$.
  * **Relative Strength (RS)**: Outperforming NIFTY 50 over 3-month lookback.
  * **Direct NSE Regulatory Clearance**: Zero Critical Red Flags (SEBI raids, CFO/auditor resignations, NCLT insolvency).
* **Multi-Stage Dynamic Exits**:
  * **Initial Stop-Loss**: Hard $-8.0\%$ below entry.
  * **Dynamic Trailing Stop**: Closes position if daily close falls below the rising 50-day EMA.
  * **Target 1 Scale-out (+15%)**: Locks stop-loss to breakeven minimum.
  * **Target 2 Runner Profit (+25%)**: Realizes full trend target.
* **Zero Delivery Brokerage**: Calculates exact statutory delivery taxes with ₹0 Zerodha delivery brokerage (STT 0.1%, stamp duty 0.015%, exchange charges 0.00297%, GST 18%).

---

## 🛡️ Quantitative Risk Management & 2X Leverage Architecture

* **2X MIS Leverage Execution**: Dynamically reads your live Zerodha equity margin (e.g. ₹85,727) with a 90% deployment buffer $\times$ 2.0x MIS leverage = **₹1,54,300 total buying power**, concentrated into **3 slots (~₹51,400 per stock)** to slash Zerodha's ₹20 flat brokerage drag down to $\approx 5\%$ of profits.
* **Separated Position Monitoring from Watchlist Scanning**: Every cycle executes Phase 1 (active position monitoring and trailing stop management) unconditionally using live quotes/broker state before scanning the watchlist. If the watchlist feed encounters data errors, existing positions remain fully protected and active.
* **Closed-Candle Integrity (`iloc[-2]`)**: Strategy consensus signals are evaluated strictly on fully closed candles, eliminating mid-bar repainting and false whipsaws.
* **Fail-Closed Circuit & Spread Gatekeepers**:
  * **Circuit Limit Proximity**: Automatically skips stocks within 2% of their upper or lower circuit bands to prevent lockup exit traps. Quote failures fail closed.
  * **Bid-Ask Spread Veto**: Skips entries if the live bid-ask spread exceeds 0.15% of price.
  * **Thin Liquidity Filter**: Skips setups if recent 15-minute turnover is below ₹5,00,000.
* **Conglomerate Correlation Clusters**: Restricts concurrent exposure to a maximum of 1 stock per corporate group (e.g. Tata Group: TMPV/TMCV/TATAPOWER/TATASTEEL/TCS; Reliance Group; Adani Group).
* **Post-Exit Cooldown**: Imposes a mandatory 30-minute post-exit cooldown on recently closed symbols to eliminate immediate whipsaw re-entries.
* **Regime Adaptability Gatekeepers**:
  * **Trend Strength**: Wilder's $\text{ADX}(14) \ge 22.0$ silences trend-following indicators during sideways consolidation regimes.
  * **Institutional Volume**: $\text{RVol} \ge 1.25\text{x}$ requires candle volume to exceed $1.25\times$ the 20-period Volume SMA.
  * **Midday Blackout**: Freezes new entries between **11:30 and 13:15 IST** to bypass low-volume midday chop while actively managing open stops.
  * **Macro Index Regime**: Monitors NIFTY 50 (`Token 256265`); halts all new long buying if the benchmark is in a downtrend or opens with a gap $\le -0.8\%$.
  * **India VIX Governor**: If India VIX (`Token 264969`) $> 22.0$, automatically slashes the daily budget by 50%.
* **Hard Stop-Loss & Kill-Switch Guardrails**:
  * `max_risk_per_trade = 600.0`: Caps single-trade risk at ₹600.
  * `max_daily_loss = 2000.0`: Automated kill-switch immediately halts the bot if the day's net losses hit ₹2,000.
  * **Reduce-Only SELL Bypass**: In the event of a kill-switch trip or margin exhaustion, all SELL/exit orders remain approved to ensure positions can always be flattened.
  * Dynamic ATR sizing ($1.2\times\text{ATR}$ SL, $2.0\times\text{ATR}$ TP, expanding to **$2.6\times\text{ATR}$** on A+ conviction setups).
  * Trailing Stop-Loss activates at $+1.0\times\text{ATR}$ profit to lock in breakeven minimum and trail peak prices.
* **Exact Indian Statutory Cost Engine**: Roundtrip trades automatically deduct Zerodha brokerage (₹20/order), STT (0.025% on sell), NSE transaction fees (0.00297%), GST (18%), stamp duty (0.003%), and SEBI turnover fees.

---

## 🛡️ Production Risk Audit & Institutional Guardrails (All 6 Audit Areas Resolved)

Following an institutional code review, all warning and fail items have been resolved with deterministic, fail-closed implementations:

| Audit Area | Pre-Audit Finding | Production Fix Implemented |
|---|---|---|
| **Indian Market Mechanics** | Static holiday calendar ending 2027; last-Thursday expiry missing holiday shifting; small sample earnings list without staleness check. | Expanded unified NSE/BSE calendar through 2028 with calendar expiration guard. Added SEBI/NSE holiday preponement / backward-shifting for monthly F&O expiry. **`CorporateActionCalendar`** queries official dual exchange endpoints (`/api/corporate-board-meetings` and `/api/corporates-corporateActions`), covering both earnings board meetings and ex-dates for dividends, splits, bonuses, and rights. Slices cache files strictly by trading mode (`corporate_actions_calendar_live.json`), **strictly rejects `BASELINE_FIXTURE_OFFLINE` whenever `TRADING_MODE == "LIVE"`**, and fails closed on exchange feed disruption. |
| **Macro & Flow Awareness** | Unknown VIX cut budget by 50% instead of blocking; unmapped sectors fell into "General"; synthetic FII/DII fallback data. | Live mode enforces a strict **fail-closed** policy on unknown VIX (`allow_longs = False`). Added official NSE sector taxonomy (`KNOWN_SECTOR_MAP`) and reject unmapped symbols before entry. Removed all hardcoded synthetic FII/DII defaults; queries live official NSE API (`https://www.nseindia.com/api/fiidiiTradeReact`), validates timestamps/sources, and strictly **fails closed** on feed failure. |
| **Signal vs Execution Separation** | Sizing, event checks, and order routing distributed across agent and manager; direct paths could bypass compliance. | Unified into a single deterministic **`PreTradeValidator`** service producing validated **`OrderIntent`** objects. Enforced mandatory validator routing inside **`OrderManager.place_order()`** so intraday, swing, and direct callers cannot bypass controls. Fixed live margin wiring to pass verified available margin into pre-trade validation. |
| **Risk & Compliance Guardrails** | Daily loss check fell back to stored P&L on broker error; MTM quote failures used entry price; checks didn't run right before orders. | Daily loss and live MTM queries **fail closed** on broker/quote errors. MTM re-evaluated immediately before every order. Independent position limit enforced at `OrderManager`. Emergency kill-switch cancels all pending orders and confirms broker flattening. |
| **Data Integrity & Governance** | Feed failures returned "SAFE"; regulatory check exceptions swallowed in entry path; missing technical metrics got permissive defaults. | Feeds explicitly represent `status: "VALID" \| "FAILED"`. Regulatory check exceptions fail closed. Missing VWAP, ADX, or RVol default to 0 / fail closed. Network sockets are strictly closed in `finally` blocks across all modules, eliminating all `ResourceWarning` socket leaks. |
| **Overfitting & Stress Resilience** | Gap, liquidity, and event checks unverified under broker outage conditions. | Repaired Python virtual environment configuration and expanded automated test suite to **34/34 verified unit tests** with 100% pass rate. Made broker imports strictly lazy inside `src/common/auth.py` and `src/common/__init__.py` to eliminate eager Twisted networking (`WinError 10013`) and guarantee complete test isolation in restricted environments. Built true 15m fees-and-slippage intraday walk-forward backtester and enforced a **statistical sample gate ($\ge 30$ paper trades)** in `report.py` before live capital authorization. |

---

## 📈 Quantitative Strategy Expectancy & Backtest Evidence

### 1. True 15-Minute Walk-Forward Intraday Backtests (MIS 2.0x Leverage + Indian Taxes + 15:15 Square-Off)
Simulated across 556 consecutive 15-minute candles (60-day walk-forward window) across representative watchlist assets under authentic live execution rules: 09:45-14:15 entry window, 11:30-13:15 midday chop blackout, dynamic ATR SL ($1.2\times\text{ATR}$), dynamic ATR TP ($2.0\times\text{ATR}$), 0.05% slippage each side, flat ₹20 Zerodha brokerage + STT + GST + stamp duty per roundtrip, and mandatory 15:15 IST MIS square-off:

| Stock | Best Strategy | Gross P&L | Statutory Charges | Net P&L | ROI % | Win Rate % | Trades | Max DD % |
|---|---|---|---|---|---|---|---|---|
| **M&M** | RSI (14, 30, 70) | -₹723.54 | ₹545.65 | **-₹1,269.19** | **-1.27%** | 37.5% | 8 | 1.27% |
| **RELIANCE** | RSI (14, 30, 70) | -₹1,144.94 | ₹621.50 | **-₹1,766.44** | **-1.77%** | 22.2% | 9 | 1.80% |
| **INFY** | RSI (14, 30, 70) | -₹2,853.31 | ₹1,521.02 | **-₹4,374.34** | **-4.37%** | 13.6% | 22 | 4.87% |
| **TCS** | RSI (14, 30, 70) | -₹3,241.40 | ₹1,622.45 | **-₹4,863.83** | **-4.86%** | 8.3% | 24 | 4.91% |

> [!CRITICAL]
> **Key Quantitative Finding & Statistical Guardrail**:
> Raw unguided intraday trend-following on 15m intervals incurs heavy transaction cost drag (~₹65–₹68 in statutory charges per roundtrip) and false-breakout whipsaws when forced to square off at 15:15 IST. Consequently:
> 1. The agent enforces **`TRADING_MODE = "PAPER"`** by default.
> 2. `report.py` strictly mandates a **Statistical Confidence Sample Gate of $\ge 30$ verified closed paper trades** before any live capital deployment is permissible.

### 2. Multi-Day Swing / Delivery Momentum Backtests (Daily Lookback)
Real backtest simulations executed on 255 daily candles (1-year lookback) across representative watchlist stocks evaluate strategy expectancy under exact 1:2 risk/reward ratio (3% Stop-Loss, 6% Target):

| Stock | Best Performing Strategy | Win Rate % | ROI % | Total Trades | Max Drawdown % |
|---|---|---|---|---|---|
| **ICICIBANK** | RSI Mean Reversion (14, 30, 70) | **50.00%** | **+5.43%** | 6 | **3.99%** |
| **ICICIBANK** | SuperTrend (10, 3.0) | 40.00% | +4.85% | 15 | 5.97% |
| **TCS** | RSI Mean Reversion (14, 30, 70) | **40.00%** | **+3.27%** | 10 | **5.85%** |
| **TCS** | EMA Crossover (9, 21) | 30.77% | -7.42% | 13 | 10.23% |
| **M&M** | EMA Crossover (9, 21) | 20.00% | -6.70% | 10 | 11.81% |
| **INFY** | SuperTrend (10, 3.0) | 32.00% | -3.63% | 25 | 12.05% |
| **RELIANCE** | RSI Mean Reversion (14, 30, 70) | 14.29% | -8.01% | 7 | 11.48% |

### Active Paper Swing Portfolio State
- **Capital Budget**: ₹1,00,000.00 (CNC Delivery, segregated from MIS)
- **Deployed Capital**: ₹76,009.70 (4 / 5 slots filled)
- **Active Holdings**:
  - `AXISBANK`: 13 qty @ ₹1,446.00 | 50-EMA Trail: ₹1,281.79 | Target 1: ₹1,662.90
  - `ICICIBANK`: 12 qty @ ₹1,640.00 | 50-EMA Trail: ₹1,459.10 | Target 1: ₹1,886.00
  - `SBIN`: 17 qty @ ₹1,165.10 | 50-EMA Trail: ₹1,022.71 | Target 1: ₹1,339.86
  - `M&M`: 5 qty @ ₹3,545.00 | 50-EMA Trail: ₹3,132.86 | Target 1: ₹4,076.75

