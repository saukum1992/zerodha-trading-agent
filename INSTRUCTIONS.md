# 📘 Zerodha Trading Agent — Complete User Guide

All agent settings and trading parameters are configured in **[config.toml](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/config.toml)**. You never have to pass complex runtime arguments.

---

## 🚀 Quick Command Reference

Run any of these simple, human-friendly commands:

```bash
cd C:\Users\sauku\VSCode\zerodha-trading-agent

# 1. Daily Watchlist Recommendation (Ensemble Consensus + Live News)
python trade.py scan

# 2. Start Automated Continuous Live Market Loop (9:15 AM - 3:30 PM IST)
python trade.py live

# 3. Instant Test Trade (Works off-market / on weekends)
python trade.py test

# 4. View 7-Day Performance Report & Trade Ledger
python trade.py report

# 5. Check Zerodha Account Cash, Margins & Stock Holdings
python trade.py portfolio

# 6. Check Indian Market News & Watchlist Sentiment
python trade.py news

# 7. Run Backtest on Any Stock
python trade.py backtest M&M
```

---

## 🛠️ Master Configuration File: `config.toml`

Instead of passing command-line flags, edit **[config.toml](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/config.toml)**:

```toml
[trading]
# "PAPER" (virtual simulation) or "LIVE" (real Zerodha orders)
mode = "PAPER"

# Strategy: "ensemble" (SuperTrend + EMA + RSI consensus), "supertrend", "rsi", "ema"
strategy = "ensemble"

# Timeframe: "15m" (intraday default), "5m" (scalping), "1h", "1d" (swing)
candle_interval = "15m"

# Historical lookback: "1mo", "3mo", "6mo", "1y", "2y"
lookback_period = "1mo"

# Polling interval in seconds during continuous market loop
poll_interval_sec = 60

# Dual-Filter News Gate: blocks technical buys if news is bearish
use_news_filter = true

[risk]
# Automatic kill-switch: halts trading if day's net loss hits this INR amount
max_daily_loss = 2000.0

# Maximum risk allowed on any single trade in INR
max_risk_per_trade = 500.0

# Stop-Loss & Target percentages
stop_loss_pct = 0.03       # 3% Stop-Loss below buy price
target_pct = 0.06          # 6% Profit Target above buy price

[watchlist]
source_file = "stocks.md"
```

---

## 🐍 Dedicated Virtual Environment (`.venv`)

A dedicated virtual environment has been created in `.venv` with all dependencies installed.

### To activate it in terminal:
* **PowerShell**: `.\.venv\Scripts\Activate.ps1`
* **Command Prompt**: `.\.venv\Scripts\activate.bat`
* **Git Bash**: `source .venv/Scripts/activate`

Once activated, simply run `python trade.py <command>`.

---

## 📑 Command Details

### 1. `python trade.py scan`
Reads [stocks.md](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/stocks.md) and displays the Multi-Strategy Consensus (SuperTrend + EMA + RSI) alongside live news sentiment for every stock:
```text
========================================================================================
🔍 SCANNING WATCHLIST (40 stocks) | Strategy: Ensemble_Consensus_Engine
========================================================================================
 • HEROMOTOCO   | Price: ₹ 5536.00 | Consensus: BUY (Bullish)  [2/3 Strategies: BUY] | News: BULLISH
 • INFY         | Price: ₹ 1098.00 | Consensus: BUY (Bullish)  [2/3 Strategies: BUY] | News: BULLISH
 • M&M          | Price: ₹ 3545.00 | Consensus: BUY (Bullish)  [2/3 Strategies: BUY] | News: NEUTRAL
 • WIPRO        | Price: ₹  185.70 | Consensus: BUY (Bullish)  [2/3 Strategies: BUY] | News: BEARISH
```

### 2. `python trade.py live`
Starts the autonomous agent during live market hours:
* Executes trades only when the technical consensus and news sentiment align.
* Manages active positions with 3% Stop-Loss and 6% Targets.
* Automatically squares off all intraday positions at **3:15 PM IST**.
* Pauses automatically when the market closes.

### 3. `python trade.py test`
Simulates a complete decision cycle and paper execution immediately, bypassing market hour clocks so you can test on weekends or evenings.

### 4. `python trade.py report`
Displays your complete 7-day paper trading ledger, win rate %, profit factor, and day-by-day P&L breakdown.

### 5. `python trade.py portfolio`
Fetches your live Zerodha Demat holdings, current market value, and available margin balance.
