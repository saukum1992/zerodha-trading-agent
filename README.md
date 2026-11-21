# Zerodha Algorithmic Trading Agent

A modular, production-ready Algorithmic Trading Agent framework built with Python and Zerodha's [Kite Connect API](https://kite.trade/) following official Zerodha agent standards.

---

## 📊 Visual System Architecture & Flow Diagrams

The system architecture, decision tree, order execution sequence, and position lifecycle state machines are documented in native Mermaid.js:
- **Markdown Diagrams**: View [FLOW.md](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/FLOW.md) directly in GitHub / VS Code.
- **Interactive Browser Viewer**: Open **[diagram.html](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/diagram.html)** in any web browser for styled, responsive dark-mode diagrams.

---

## Architecture Overview

```text
zerodha-trading-agent/
├── config.toml                 # Master config (trading mode, daily budget, risk limits, intervals)
├── stocks.md                   # Single source of truth for 40+ watchlist symbols
├── .env                        # Private Zerodha API credentials (git-ignored)
├── .env.example                # Template for credentials
├── trade.py                    # Human-friendly CLI runner (scan, live, test, report, news)
├── report.py                   # 7-day paper trading performance analytics dashboard
├── FLOW.md                     # Native Mermaid.js architecture, sequence & state diagrams
├── diagram.html                # Interactive browser viewer for Mermaid diagrams
├── INSTRUCTIONS.md             # Complete step-by-step user guide
├── AGENT.md                    # Technical architecture & operational specs
└── src/
    ├── config.py               # Config loader (config.toml, .env, stocks.md)
    ├── auth.py                 # OAuth login & daily session management
    ├── agent.py                # TradingAgent loop, parallel scanner & decision engine
    ├── fetch_holdings.py       # Live account portfolio, margins & PnL reporting
    ├── news/                   # Financial headline scraper & sentiment analyzer
    ├── strategy/               # Ensemble (SuperTrend, EMA, RSI) & data loaders
    └── execution/              # RMS (budget, loss caps) & dual Paper/Live order manager
```

---

## Human-Friendly CLI Commands (`trade.py`)

Run commands with simple, intuitive names without passing complex runtime flags:

| Command | Action |
|---|---|
| `python trade.py scan` | Rapid parallel scan of all 40+ stocks in `stocks.md` with multi-strategy consensus and news filter |
| `python trade.py live` | Starts the autonomous trading loop (auto-detects market hours, runs paper or live based on `config.toml`) |
| `python trade.py test` | Runs connection test, verifies Zerodha session, and displays account funds & portfolio |
| `python trade.py report` | Displays 7-day paper trading analytics (Win Rate, Profit Factor, Daily P&L breakdown, Trade ledger) |
| `python trade.py portfolio` | Fetches live holdings and margin balances |
| `python trade.py news` | Scrapes latest financial news and sentiment scores for your watchlist |
| `python trade.py backtest M&M 2y` | Backtests ensemble strategies on historical data |

---

## Risk Management (RMS) & Trading Modes

* **PAPER Mode (Default)**: In `.env`, setting `TRADING_MODE=PAPER` allows full strategy testing and order logging without sending real orders to Zerodha.
* **LIVE Mode**: Changing `TRADING_MODE=LIVE` routes real orders to Zerodha Kite.
* **Safety Guardrails**:
  * `MAX_DAILY_LOSS`: Automatic kill-switch that blocks new buy orders if cumulative loss hits the cutoff.
  * `MAX_RISK_PER_TRADE`: Blocks individual orders whose Stop-Loss risk exceeds the limit.
