# ⚡ Zerodha Algorithmic Trading Agent

A modular, production-ready Algorithmic Trading Agent framework built with Python and Zerodha's [Kite Connect API](https://kite.trade/) following institutional risk standards for the Indian equity market (NSE).

> [!IMPORTANT]
> **Disclaimer & Regulatory Compliance (SEBI / Exchange Rules)**
> - **Personal & Educational Use Only:** This repository is a transparent ("white-box"), open-source software project published strictly for personal use, learning, and technical research.
> - **Not Investment Advice:** Nothing in this repository—including code, watchlists (`stocks.md`), configurations (`config.toml`), backtests, or documentation—constitutes SEBI-registered investment advice, a Research Analyst recommendation, a Portfolio Management Service, or a solicitation to buy or sell any security.
> - **No Commercial or Hosted Service:** This software is not offered as a SaaS platform, multi-tenant execution service, or signal-copying/advisory product. Do not operate it on behalf of third parties without the required exchange empanelment and SEBI registrations.
> - **User Responsibility:** Anyone who chooses to self-host or run this code does so strictly on their own broker account and infrastructure and is solely responsible for complying with applicable **SEBI**, **NSE/BSE**, and **broker** requirements (including static IP whitelisting, daily OAuth/MFA authentication, order-rate limits, and exchange Algo-ID / registration thresholds).
> - **No Warranty / Capital Risk:** Trading equities and derivatives involves substantial risk of loss. Past or backtested performance does not guarantee future results. This software is provided **"as is"** without warranty of any kind.

> **⭐ PRIMARY ENGINE: Multi-Day Swing Momentum (CNC Delivery)**  
> Engineered for optimal post-tax net compounding: trades Stage 2 daily momentum breakouts held 3–15 days, executes via Cash & Carry (CNC) delivery, eliminates 15:15 forced square-off panic, slashes transaction friction to <3-5% of gross gains, and qualifies for a flat **20.0% Short-Term Capital Gains (STCG Sec 111A)** tax rate (saving >11% in taxes compared to 31.2% speculative intraday tax under Section 43(5)).  
>  
> **⚡ SECONDARY ENGINE: Intraday Scalper (MIS)**  
> 15-minute multi-factor ensemble (SuperTrend, EMA, RSI) with whole-margin sizing, single-trade daily discipline (max 1 trade/day), and 15:15 mandatory MIS square-off.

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
├── scripts/                    # Operational utilities (live SELL & GTT verify, quant audit, OCI Vault/TF state & Flex capacity monitor)
├── terraform/
│   └── oci/                    # Terraform stack for $0 Always Free OCI VM (Mumbai + Tailscale + systemd)
└── src/
    ├── common/                 # 🌐 Shared foundation modules imported by Intraday & Swing
    │   ├── auth.py             # Zerodha Kite login (local HTTP callback, Telegram /login & token cache)
    │   ├── config.py           # Master TOML config, watchlist loader, sector mapping
    │   ├── data_loader.py      # Universal candle loader (Zerodha Kite, kite-cli & yfinance), token cache
    │   ├── kite_cli_client.py  # Free-tier zerodha/kite-cli (--json) wrapper for live quotes & candles
    │   ├── indicators.py       # Technical indicators (ADX, ATR, VWAP, RVol, RS, statutory fees)
    │   ├── market_regime.py    # NIFTY 50 macro trend detector & India VIX governor
    │   ├── events.py           # RBI MPC calendar, budget dates, NFO expiry cache
    │   ├── order_manager.py    # Universal Kite order execution gateway & tick snapping
    │   ├── news/               # Google News RSS sentiment analyzer & direct NSE disclosures
    │   └── alerts/             # Telegram alerts, persistent /kill & /resume halt, live /portfolio, /log [n] & /login controls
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

### ⭐ Primary Engine: Swing Momentum (CNC Delivery | 20% Flat STCG Tax)
| Command | Action |
|---|---|
| `python trade.py` or `python trade.py scan` | Parallel scan of watchlist for Stage 2 Swing Momentum breakouts on daily candles |
| `python trade.py live` or `python trade.py run` | Starts autonomous continuous swing loop (monitors open stops, enters new breakouts, auto-sleeps off-hours) |
| `python trade.py cycle` | Executes a single complete swing cycle and exits (evaluates exits + allocates segregated CNC capital) |
| `python trade.py test` | Instant test swing cycle: validates setup & records test entry regardless of market hours |
| `python trade.py portfolio` | Displays open swing holdings, buy prices, current prices, unrealized PnL, and trailing 50-EMA stops |
| `python trade.py history` | Displays closed swing trade history with holding periods and statutory delivery fee breakdowns |
| `python trade.py backtest` | Runs shared-capital chronological walk-forward portfolio backtest across watchlist (3y daily candles default, honest sample-size gating, benchmark alpha & regime split) |
| `python trade.py backtest AXISBANK` | Runs deterministic single-stock Stage 2 swing backtest on historical daily candles (3y default, refuses < 230 bars) |

### ⚡ Secondary Engine: Intraday Scalper (MIS | 15m Timeframe | Max 1 Trade / Day)
| Command | Action |
|---|---|
| `python trade.py intraday scan` | Parallel scan of watchlist stocks with 15m ensemble consensus, ADX, RVol, and news filter |
| `python trade.py intraday live` | Starts autonomous intraday continuous loop (auto-detects market hours, 15:15 square-off) |
| `python trade.py intraday test` | Instant test cycle: verifies Zerodha session, evaluates setup, and simulates paper trade |
| `python trade.py intraday report` | Displays 7-day intraday paper trading analytics (Win Rate, Profit Factor, Net PnL after all taxes) |
| `python trade.py intraday portfolio` | Fetches active intraday positions and live available equity margin balances |
| `python trade.py intraday backtest` | Runs walk-forward portfolio backtest across 32 stocks with deterministic live gate parity |

### 🌐 Shared Utilities & Verification
| Command | Action |
|---|---|
| `python trade.py login` | Authenticates or refreshes the daily Zerodha Kite session (terminal or Telegram `/login`) |
| `python trade.py account` | Fetches Demat holdings, collateral, and live available Zerodha equity margin |
| `python trade.py news` | Scrapes latest financial news and sentiment polarity for your watchlist |
| `python trade.py disclosures` | Scans live NSE regulatory disclosures, company filings, and flags critical governance/insolvency issues |
| `python trade.py alert` | Tests Telegram bot connectivity and sends a status report message |
| `python -m unittest discover tests` | Runs the full automated test suite (safety guards, RMS, remote commands, and swing momentum backtester) |

### 📲 Telegram Remote Control Commands (While `trade.py live` Is Running)
| Command | Action |
|---|---|
| `/status` | Strategy status, segregated budget, open strategy positions with live CMP &amp; unrealized P&amp;L, idle `LIQUIDCASE` sweep (in `PAPER`), and halt state |
| `/portfolio` | Live Zerodha account feed (Demat holdings, equity margins, cash, and net positions) irrespective of `PAPER` or `LIVE` mode |
| `/log [n]` | Last `n` lines of the secret-redacted running agent log (`logs/agent_YYYY-MM-DD.log`; `/log` and `/log 0` default to last **10** lines, max 50) |
| `/login [url_or_token]` | Sends clickable Kite API login link (auto-captured via Tailscale Serve / localhost) or completes session from pasted URL/token |
| `/logincli [user_id]` | Starts `kite-cli` PTY login (auto-fills User ID &amp; OCI Vault password; just reply with the 6-digit OTP, auto-deleted) |
| `/clicancel` | Cancels an active `kite-cli` login prompt |
| `/kill` | Stops all trading activities **persistently** (`data/trading_halt_<mode>.json`, survives `systemd`/VM restarts; squares off MIS in Intraday) while keeping query/login commands active |
| `/resume` | Clears the persistent `/kill` halt lock and resumes trading cycles |
| `/help` | Shows all supported Telegram commands and usage |

---

## 📈 Swing / Long-Term Momentum Trend-Following Module (CNC Delivery)

The agent includes a dedicated Swing / Momentum Trend-Following engine (`src/swing/`) operating strictly on **NSE Cash Equity Delivery (CNC)** orders:

* **Naming & Architectural Consolidation**: The project unifies multi-day and multi-week trend-following under **`src/swing/`** and `[swing]` in `config.toml`. Both terms ("swing" and "longterm") refer to the exact same Cash & Carry (`CNC`) delivery momentum system.
* **Strict Capital Segregation**: Uses `[swing]` `capital_budget` (₹20,000 dedicated monthly systematic budget) completely isolated from the intraday (`[risk]` `daily_budget`). The two engines never share or cross-consume funds.
* **Zero Square-Off Interference**: Intraday 15:15 square-off specifically filters for `product == "MIS"`. Swing trades are tagged `product = "CNC"` and are **never** closed or modified by intraday square-off routines.
* **Quantitative Stage 2 Filters**:
  * **Stage 2 Uptrend Alignment**: Daily Close $> 50\text{-day EMA} > 200\text{-day SMA}$.
  * **20-Day Momentum Breakout**: Price breaking out to fresh 20-day high.
  * **Institutional Volume Expansion**: $\text{RVol} \ge 1.3\text{x}$ 50-day Volume SMA.
  * **Trend Strength**: Wilder's Daily $\text{ADX}(14) \ge 20.0$.
  * **Relative Strength (RS) Floor**: Outperforming NIFTY 50 over 3-month lookback with strict $\text{RS} > 0.0\%$ floor.
  * **Direct NSE Regulatory Clearance**: Zero Critical Red Flags (SEBI raids, CFO/auditor resignations, NCLT insolvency).
* **Execution & Pre-Trade Risk Guardrails**:
  * **Market Hours Gate**: Evaluates `is_market_open()` across entries, exits, and cycles, strictly failing closed on weekends and outside market hours.
  * **Hybrid Volatility + 200-SMA Macro Regime Gate (`HYBRID_VOL_SMA200`)**: Permits full-sized entries above `98% × 200-SMA` (scaling to `0.50x` if 20d realized NIFTY volatility > `22%`), permits cautious `0.50x` entries below `98% × 200-SMA` only when NIFTY reclaims its `50-EMA` with calm volatility (`<= 18%`), and vetoes downtrends/high-vol regimes (`allow_longs = False`); fails closed on disruption.
  * **Compounding Risk-Parity Sizing (50% Slot Parity)**: `SwingTradingEngine` (`risk_pct = 0.040` for conviction $\ge 85$, `0.030` otherwise) and `SwingPortfolioBacktester` (`compound_sizing = true`) scale `slot_cap` and aggregate risk budget with realized portfolio equity and `regime_size_mult`.
  * **Unified PreTradeValidator Parity**: Routes BOTH PAPER and LIVE entries through `PreTradeValidator.validate_intent` enforcing sector caps (max 2 per sector) derived from active swing holdings.
  * **Aggregate Portfolio Open Risk Cap**: Enforces `swing.max_portfolio_risk_pct` (default 8% of effective portfolio equity) across total open position risk $\sum (\text{entry} - \text{stop}) \times \text{qty}$.
  * **Dedicated Swing Daily Loss Kill-Switch**: Monitored via `swing.max_daily_loss` (default ₹1,000) halting entries upon breach.
  * **Segregated Live RMS**: Decoupled from intraday ₹1,000 per-trade risk cap, safely applying swing allocation risk limits.
* **Multi-Stage Dynamic Exits & Durable GTT Protection**:
  * **Durable Kite GTT Stop-Loss with 4% Gap Buffer**: For LIVE CNC delivery entries, stop-loss orders are placed as durable Kite GTT (single-leg SELL) orders valid across trading sessions, with a configurable 4% limit execution buffer (`swing.gtt_limit_buffer_pct = 0.04`) to safely absorb overnight gap-downs without remaining unfilled (intraday MIS stops maintain 0.3%).
  * **Gap-Down Software Stop-Loss**: Evaluates CMP against the stop price at the start of each cycle. If price is at or below stop price, it checks broker net quantity first (preventing double-sell if the exchange GTT already fired), places a MARKET sell via `place_order` if held, and deletes the GTT.
  * **Initial Stop-Loss**: Hard $-6.0\%$ below entry.
  * **Dynamic Trailing Stop**: Closes position if daily close falls below the rising 50-day EMA (configurable profit hurdle via `swing.trail_requires_profit_pct`, default `0.04` / +4.0%).
  * **Target 1 Scale-out (`take_profit_target_1`, default `+9.4%`)**: Scales out 50%, locks stop-loss to breakeven minimum, and modifies the exchange GTT trigger.
  * **Target 2 Runner Profit (`take_profit_target_2`, default `+16.0%`)**: Realizes full trend target.
  * **GTT Reconciliation & Foreign GTT Protection**: GTT orders placed by the agent are tracked in an atomic registry (`data/gtt_registry_{mode}.json`). In `run_cycle`, reconciliation only manages registered GTTs: orphan agent GTTs are cancelled, missing stops for held positions are re-armed, and if a stop is inactive, broker holdings are checked before re-arming or removing. Manual/foreign GTTs placed on the Kite account are strictly protected and never cancelled or touched (alerted once per day).
* **Real Order Fill Accounting & Paper Slippage**: Position records capture actual broker-reported fill prices and quantities (`order_res["price"]`, `order_res["quantity"]`). Initial stop-loss, profit targets, and invested capital are recomputed from the true execution price. In PAPER and TEST modes, orders apply tick-snapped slippage (`config.PAPER_SLIPPAGE_PCT`, BUY up, SELL down) so reported P&L and delivery statutory fees reflect realistic friction.
* **Exact Statutory Delivery Charges & DP Fees**: Calculates exact delivery fees with ₹0 Zerodha delivery brokerage, STT 0.1% buy + 0.1% sell, exchange charges 0.00297% (NSE equity cash), SEBI turnover fees ₹10/crore, GST 18% on (exchange + SEBI charges), stamp duty 0.015%, and DP charges ₹13.50 + 18% GST (₹15.93 per scrip debited on sell).
* **Order Accounting & Kite Rate Limiting**: `orders_today_count` comprehensively tracks all order operations (BUY entries, SELL exits, stop-loss placements, cancels, and modifies). Thread-safe rate limiter strictly enforces Kite Connect's per-second (max 10 requests/s) and per-minute (max 200 requests/min) API limits across all calls.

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
  * `max_risk_per_trade = 1000.0`: Caps single-trade risk at ₹1,000.
  * `max_daily_loss = 2000.0`: Automated kill-switch immediately halts the bot if the day's net losses hit ₹2,000.
  * **Reduce-Only SELL Bypass**: In the event of a kill-switch trip or margin exhaustion, all SELL/exit orders remain approved to ensure positions can always be flattened.
  * Dynamic ATR sizing ($1.2\times\text{ATR}$ SL, $2.0\times\text{ATR}$ TP, expanding to **$2.6\times\text{ATR}$** on A+ conviction setups).
  * Trailing Stop-Loss activates at $+1.0\times\text{ATR}$ profit to lock in breakeven minimum and trail peak prices.
* **Exact Indian Statutory Cost Engine & Realistic Slippage**: Roundtrip trades automatically deduct Zerodha brokerage (₹20/order), STT (0.025% on sell), NSE transaction fees (0.00297%), GST (18%), stamp duty (0.003%), and SEBI turnover fees. PAPER/TEST simulations incorporate realistic tick-snapped slippage (0.05% per leg = 0.0005) into executions and pre-trade friction gate evaluation.

---

## 🛡️ Production Risk Audit & Institutional Guardrails (All 6 Audit Areas Resolved)

Following an institutional code review, all warning and fail items have been resolved with deterministic, fail-closed implementations:

| Audit Area | Pre-Audit Finding | Production Fix Implemented |
|---|---|---|
| **Indian Market Mechanics** | Static holiday calendar ending 2027; last-Thursday expiry missing holiday shifting; small sample earnings list without staleness check. | Expanded unified NSE/BSE calendar through 2028 with calendar expiration guard. Added SEBI/NSE holiday preponement / backward-shifting for monthly F&O expiry. **`CorporateActionCalendar`** queries official dual exchange endpoints (`/api/corporate-board-meetings` and `/api/corporates-corporateActions`), covering both earnings board meetings and ex-dates for dividends, splits, bonuses, and rights. Slices cache files strictly by trading mode (`corporate_actions_calendar_live.json`), **strictly rejects `BASELINE_FIXTURE_OFFLINE` whenever `TRADING_MODE == "LIVE"`**, and fails closed on exchange feed disruption. |
| **Macro & Flow Awareness** | Unknown VIX cut budget by 50% instead of blocking; unmapped sectors fell into "General"; synthetic FII/DII fallback data. | Live mode enforces a strict **fail-closed** policy on unknown VIX (`allow_longs = False`). Added official NSE sector taxonomy (`KNOWN_SECTOR_MAP`) and reject unmapped symbols before entry. Removed all hardcoded synthetic FII/DII defaults; queries live official NSE API (`https://www.nseindia.com/api/fiidiiTradeReact`), validates timestamps/sources, and strictly **fails closed** on feed failure. |
| **Signal vs Execution Separation** | Sizing, event checks, and order routing distributed across agent and manager; direct paths could bypass compliance. | Unified into a single deterministic **`PreTradeValidator`** service producing validated **`OrderIntent`** objects. Enforced mandatory validator routing inside **`OrderManager.place_order()`** so intraday, swing, and direct callers cannot bypass controls. Added deterministic sha1 client order tags (`AGY<hash>`), pre-dispatch idempotency check in `kite.orders()`, timeout recovery polling, and `pending_reconcile` locks to prevent duplicate order placement on network disruptions. Implemented side-aware partial-fill handling (retaining position, recording partial PnL, re-arming SL, and preventing duplicate short selling on partial SELL exits). Fixed live margin wiring to pass verified available margin into pre-trade validation. |
| **Risk & Compliance Guardrails** | Daily loss check fell back to stored P&L on broker error; MTM quote failures used entry price; checks didn't run right before orders. | Daily loss and live MTM queries **fail closed** on broker/quote errors. When live quote is unavailable for an open position during MTM evaluation, the system applies **fail-conservative marking**: using `pos['stop_loss']` as the mark price (never `entry_price`), ensuring adverse excursions immediately trip daily loss controls. MTM re-evaluated immediately before every order. Independent position limit enforced at `OrderManager`. Added thread-safe throttled batched quote provider (`OrderManager.get_quotes`) with >= 1.05s spacing to prevent rate limit exhaustion. Added autonomous loop supervisor: counts consecutive cycle exceptions, alerts via Telegram on each error, and automatically triggers emergency kill-switch and broker flattening upon 3 consecutive failures. Emergency kill-switch cancels all pending orders and confirms broker flattening. |
| **Data Integrity & Governance** | Feed failures returned "SAFE"; regulatory check exceptions swallowed in entry path; missing technical metrics got permissive defaults. | Feeds explicitly represent `status: "VALID" \| "FAILED"`. Regulatory check exceptions fail closed. Missing VWAP, ADX, or RVol default to 0 / fail closed. Network sockets are strictly closed in `finally` blocks across all modules, eliminating all `ResourceWarning` socket leaks. |
| **Overfitting & Stress Resilience** | Gap, liquidity, and event checks unverified under broker outage conditions. | Repaired Python virtual environment configuration and expanded automated test suite. Made broker imports strictly lazy inside `src/common/auth.py` and `src/common/__init__.py` to eliminate Twisted networking (`WinError 10013`) and guarantee complete test isolation in restricted environments. Built true 15m fees-and-slippage intraday walk-forward backtester aligned with live execution (zero look-ahead bias, fills at `open[i]` from bar `i-1` signal/ATR, previous-bar trailing stop calculation, SL checked before target) and enforced a **statistical sample gate ($\ge 30$ paper trades)** in `report.py` before live capital authorization. |

---

## 📈 Quantitative Strategy Expectancy & Backtest Evidence

### 1. True Shared-Capital Out-of-Sample Portfolio Walk-Forward Backtest (32 Stocks | 60 Days | ₹100,000 Shared Capital | MIS 2.0x Leverage | Complete Statutory Indian Taxes + 15:15 Square-Off)

To eliminate data-mining and selection bias (where individual stocks pick whichever indicator happened to fit historical noise), the entire 32-asset watchlist is simulated **chronologically across a single unified portfolio with shared capital ($₹100,000$)**. 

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

All simulation runs automatically persist granular, audit-ready artifacts to `data/backtest/`:
* `trades_{strategy}_{period}.csv` & `.json`: Every trade with entry/exit timestamps, fill prices, slippage, and itemized taxes.
* `rejections_{strategy}_{period}.csv`: Chronological audit log of every rejected order intent with exact veto reasons and indicator snapshots.
* `equity_curve_{strategy}_{period}.csv`: Bar-by-bar portfolio cash, margin, and MTM equity trajectory.
* `daily_pnl_{strategy}_{period}.csv`: Daily realized P&L, fees, and kill-switch activations.
* `summary_{strategy}_{period}.json`: Machine-readable performance metrics, expectancy, and Sharpe/drawdown ratios.

> [!CRITICAL]
> **Key Quantitative Takeaway & Risk Governance**:
> Even with strict institutional gate filtering, pure mechanical 15m trend-following strategies generate negative net expectancy (-5.4% to -6.7% across strategies) when subjected to realistic 5 bps slippage and ~₹65/trade statutory friction drag under mandatory 15:15 IST square-offs.
> 1. The agent enforces **`TRADING_MODE = "PAPER"`** by default.
> 2. `report.py` strictly mandates a **Statistical Confidence Sample Gate of $\ge 30$ verified closed paper trades** before any live capital deployment is permissible.

### 2. Multi-Day Swing / Delivery Momentum Backtests (Daily Lookback)
Swing backtest simulations evaluate Stage 2 momentum breakout expectancy under dynamic 50-EMA trailing stops, profit targets (+15% and +25%), and statutory delivery costs.

> [!IMPORTANT]
> **Backtest Rigor, Sample Gating & Bias Limitations**:
> 1. **3-Year Minimum Data Window**: Backtests default to a minimum of 3 years (`3y`). Historical series shorter than indicator warmup + test window (minimum 230 daily bars) are strictly refused rather than silently shortening the 200-day SMA.
> 2. **Statistical Confidence Gate ($N \ge 30$)**: If out-of-sample simulation generates fewer than 30 closed trades, the engine flags `INSUFFICIENT SAMPLE` and completely suppresses edge/profitability verdicts.
> 3. **Benchmark Comparison & Regime Split**: All runs display buy-and-hold NIFTY 50 benchmark alpha and split performance across Bull ($\text{NIFTY} \ge \text{200 SMA}$) and Bear ($\text{NIFTY} < \text{200 SMA}$) regimes.
> 4. **Survivorship & Selection Bias**: Tests run on the current hand-picked watchlist (`stocks.md`). Historical results do not account for past index delistings, bankruptcies, or index reconstitutions, which artificially inflates historical performance.

---

### 3. Complete Test Isolation & Data Folder Protection
Unit test execution is 100% isolated from the real filesystem:
* **Automatic `tests/_isolation.py` Framework**: Every `unittest.TestCase` execution is automatically wrapped in a dynamic `tempfile.TemporaryDirectory` fixture that patches all `DATA_DIR` references across `src/` modules.
* **Zero Real Data Mutation**: Real trade logs (`orders_*.json`, `rms_state_*.json`, `swing_portfolio_*.json`) and caches are never modified, created, or deleted during test runs.
* **Integrity Guard (`test_zz_data_unchanged.py`)**: Runs last in the test discovery order, asserting that every file in `data/` has identical size, modification timestamp, and SHA-256 digest before and after the test run.

---

### 4. Live 1-Share Broker GTT Verification (`scripts/verify_gtt_live.py`)
To safely verify Kite Connect's exchange GTT stop-loss behavior on same-day (T+0) delivery equity purchases without risking capital, run the dedicated 1-share diagnostic script:
```powershell
# PowerShell
$env:CONFIRM_REAL_ORDER="YES"
python scripts/verify_gtt_live.py MOTHERSON
```
* **Strict Safety Controls**: Requires `CONFIRM_REAL_ORDER=YES` environment variable and interactive keyboard typing of the target symbol to execute.
* **1-Share Scope**: Buys 1 share of a low-cost liquid watchlist stock (`MOTHERSON` < ₹200), registers an exchange GTT stop (-8% trigger, 4% limit buffer), confirms active status via `get_gtts()`, deletes the GTT, and immediately sells the share to return flat.
* **Graceful Same-Day GTT Rejection Defense**: If Kite rejects GTT placement on unsettled T+0 shares, the engine retries once after a delay; if still rejected, it retains the position with status `gtt_pending`, protects it under software stop-loss check, and retries GTT placement on the next cycle rather than auto-flattening delivery holdings.

---

### 5. Live Broker SELL Request Verification (`scripts/verify_sell_live.py`)
To verify that your Zerodha Kite Connect session, account permissions, Demat CDSL eDIS/DDPI status, pre-trade RMS validator, and order API can submit an actual `SELL` request:
```powershell
# 1. Read-only preflight check (zero orders placed; inspects holdings & eDIS authorised_quantity)
python scripts/verify_sell_live.py MOTHERSON

# 2. Safe non-filling 1-share LIMIT SELL (+8% above LTP) + immediate CANCEL test
$env:CONFIRM_REAL_ORDER="YES"
python scripts/verify_sell_live.py MOTHERSON --mode limit-cancel --product MIS

# 3. Actual 1-share CNC BUY -> SELL round-trip (returns flat)
$env:CONFIRM_REAL_ORDER="YES"
python scripts/verify_sell_live.py MOTHERSON --mode market --product CNC --round-trip
```
* **Read-Only Default**: Runs in `preflight` mode unless `CONFIRM_REAL_ORDER=YES` is set.
* **eDIS / TPIN Diagnostics**: Inspects `authorised_quantity` on Demat holdings and diagnoses common Zerodha SELL rejections (CDSL eDIS/TPIN, insufficient holdings, market closed, margin, or token expiry).

