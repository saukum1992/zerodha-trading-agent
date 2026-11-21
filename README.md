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
├── config.toml                 # Master config (2X leverage, risk caps, intervals, time gates)
├── stocks.md                   # Single source of truth for 33 watchlist symbols (<= ₹2,500 + portfolio)
├── .env                        # Private Zerodha API credentials (git-ignored)
├── .env.example                # Template for credentials
├── trade.py                    # Human-friendly CLI runner (scan, live, test, report, news, backtest)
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
│   ├── active_positions_paper.json # Real-time state of active open paper positions
│   ├── active_positions_live.json  # Real-time state of active open live positions
│   ├── orders_paper.json       # Audit trail of paper simulated orders
│   ├── orders_live.json        # Audit trail of live exchange orders
│   └── rms_state_{mode}.json   # Persistent daily RMS kill-switch and PnL state
└── src/
    ├── config.py               # Master config parser (config.toml, .env, stocks.md)
    ├── auth.py                 # OAuth login, browser launch & automated token extraction
    ├── agent.py                # TradingAgent loop, parallel scanner & conviction engine
    ├── fetch_holdings.py       # Live account portfolio, margins & PnL reporting
    ├── news/                   # Financial headline scraper & sentiment analyzer
    ├── strategy/               # Ensemble (SuperTrend, EMA, RSI), ADX, VWAP, ATR, DataLoader
    └── execution/              # RMS (budget, loss caps) & dual Paper/Live order manager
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
| `python trade.py alert` | Tests Telegram bot connectivity and sends a status report message |
| `python trade.py backtest M&M` | Backtests ensemble strategies head-to-head on historical candles |

---

## 🛡️ Quantitative Risk Management & 2X Leverage Architecture

* **2X MIS Leverage Execution**: Dynamically reads your live Zerodha equity margin (e.g. ₹85,727) with a 90% deployment buffer $\times$ 2.0x MIS leverage = **₹1,54,300 total buying power**, concentrated into **3 slots (~₹51,400 per stock)** to slash Zerodha's ₹20 flat brokerage drag down to $\approx 5\%$ of profits.
* **Closed-Candle Integrity (`iloc[-2]`)**: Strategy consensus signals are evaluated strictly on fully closed candles, eliminating mid-bar repainting and false whipsaws.
* **Regime Adaptability Gatekeepers**:
  * **Trend Strength**: Wilder's $\text{ADX}(14) \ge 22.0$ silences trend-following indicators during sideways consolidation regimes.
  * **Institutional Volume**: $\text{RVol} \ge 1.25\text{x}$ requires candle volume to exceed $1.25\times$ the 20-period Volume SMA.
  * **Midday Blackout**: Freezes new entries between **11:30 and 13:15 IST** to bypass low-volume midday chop while actively managing open stops.
  * **Macro Index Regime**: Monitors NIFTY 50 (`^NSEI`); halts all new long buying if the benchmark is in a downtrend.
  * **India VIX Governor**: If India VIX (`^INDIAVIX`) $> 22.0$, automatically slashes the daily budget by 50%.
* **Hard Stop-Loss & Kill-Switch Guardrails**:
  * `max_risk_per_trade = 600.0`: Caps single-trade risk at ₹600.
  * `max_daily_loss = 2000.0`: Automated kill-switch immediately halts the bot if the day's net losses hit ₹2,000.
  * Dynamic ATR sizing ($1.2\times\text{ATR}$ SL, $2.0\times\text{ATR}$ TP, expanding to **$2.6\times\text{ATR}$** on A+ conviction setups).
  * Trailing Stop-Loss activates at $+1.5\%$ profit to lock in gains.
* **Exact Indian Statutory Cost Engine**: Roundtrip trades automatically deduct Zerodha brokerage (₹20/order), STT (0.025% on sell), NSE transaction fees (0.00297%), GST (18%), stamp duty (0.003%), and SEBI turnover fees.

---

## 🔒 Institutional Audit & Execution Hardening (All 10 Blockers Resolved)

The agent has undergone a rigorous quantitative audit and hardening process. All 10 critical institutional blockers identified prior to paper/live trading have been systematically resolved:

| # | Blocker / Risk Area | Status | Hardening Implementation |
|---|---|:---:|---|
| **1** | **3:15 PM Square-Off** | ✅ RESOLVED | `square_off_all_positions(reason)` closes all simulated/live positions, computes exact Indian market friction, logs to `paper_trades.json` / `live_trades.json`, and updates RMS net P&L. |
| **2** | **State File Isolation** | ✅ RESOLVED | State files are strictly split into `active_positions_paper.json` / `active_positions_live.json`, `orders_{mode}.json`, and `rms_state_{mode}.json`. Stale test entries cleared. |
| **3** | **Zero/Missing Price Fallback** | ✅ RESOLVED | Eliminated hazardous `exec_price = 100.0` fallback in `OrderManager`. Orders fail loudly and reject if Zerodha quote is missing or $\le 0$. |
| **4** | **Persistent Daily RMS State** | ✅ RESOLVED | `RiskManager` persists `kill_switch_triggered`, `realized_daily_pnl`, and trade counters to `data/rms_state_{mode}.json`. Daily MTM loss evaluated every cycle; resets automatically on new calendar date. |
| **5** | **Quantity Clamping & SL Guards** | ✅ RESOLVED | Removed `max(1, ...)` quantity clamping. Rejects orders with clean log if risk or capital capacity is 0. Enforces `stop_loss_price < price` for BUY orders and checks live margin $> 0$. |
| **6** | **NSE Holiday Calendar & Timezones** | ✅ RESOLVED | Integrated official 2024–2027 NSE trading holidays into `is_market_open()`. Normalized all DataFrame indices to `Asia/Kolkata` in `data_loader.py` and `calculate_vwap()`. |
| **7** | **Kite Rate Limiter (3 req/s)** | ✅ RESOLVED | Added thread-safe token bucket rate limiter (`_throttle_kite_request`) capping calls to $\le 3\text{ req/s}$. When `DATA_SOURCE == "zerodha"`, raises exceptions instead of silent yfinance fallback during market hours. |
| **8** | **RSI Latching & RS Alignment** | ✅ RESOLVED | Removed `.ffill()` latching in `RSIMeanReversionStrategy` (resets cleanly to 0 in equilibrium). Timestamp-aligned stock and benchmark candles via inner join in `calculate_relative_strength()`. |
| **9** | **SL-Limit Orders & Order Polling** | ✅ RESOLVED | Replaced unsafe `ORDER_TYPE_SL_M` with tick-snapped (₹0.05) `ORDER_TYPE_SL` (Stop-Loss Limit) with 0.3% limit buffer. Open SL orders are cancelled *before* placing market exit orders. |
| **10** | **06:00 AM IST Token Reset Guard** | ✅ RESOLVED | Enforced 06:00 AM IST daily token invalidation window check in `auth.py`. Caught `TokenException` to trigger clean re-auth. Explicitly locked `test_execution.py` to `mode="PAPER"`. |

