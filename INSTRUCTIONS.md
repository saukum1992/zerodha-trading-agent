# 📘 Zerodha Trading Agent — Python Execution Guide & Instructions

This document provides exact Python execution instructions to operate, backtest, and trade with your Zerodha Algorithmic Trading Agent.

---

## 📑 Table of Contents
1. [Python Environment Setup](#1-python-environment-setup)
2. [Daily Morning Authentication](#2-daily-morning-authentication)
3. [Configuration & Risk Settings (.env)](#3-configuration--risk-settings-env)
4. [Checking Portfolio & Margins](#4-checking-portfolio--margins)
5. [Running Strategy Backtests with Python](#5-running-strategy-backtests-with-python)
6. [Running the Autonomous Trading Agent with Python](#6-running-the-autonomous-trading-agent-with-python)
7. [Running Programmatically in Python Scripts](#7-running-programmatically-in-python-scripts)
8. [Risk Management System (RMS) Guardrails](#8-risk-management-system-rms-guardrails)
9. [Switching Between Paper and Live Trading](#9-switching-between-paper-and-live-trading)
10. [Python Command Reference Table](#10-python-command-reference-table)

---

## 1. Python Environment Setup

Before running the agent, make sure required packages are installed in your Python environment:

```bash
python -m pip install -r requirements.txt
```

Verify your Python version (Python 3.10+ recommended):
```bash
python --version
```

---

## 2. Daily Morning Authentication

> [!NOTE]
> Zerodha requires a fresh session token once every trading day. Tokens expire around **6:00 AM IST the next morning**. Once authenticated, your token is cached locally in `access_token.txt` and automatically reused by all Python scripts.

### Morning Login Steps:
1. Open your terminal in the project directory:
   ```bash
   cd C:\Users\sauku\VSCode\zerodha-trading-agent
   ```
2. Run any Python script (e.g. check holdings):
   ```bash
   python -m src.fetch_holdings
   ```
3. If the token is expired, Python will print your Kite login URL:
   ```text
   https://kite.zerodha.com/connect/login?api_key=YOUR_API_KEY&v=3
   ```
4. Open this URL in your web browser, enter your Zerodha credentials and 6-digit TOTP.
5. Zerodha redirects you to your registered URL:
   ```text
   http://127.0.0.1/?status=success&request_token=YOUR_TOKEN&action=login...
   ```
6. Copy the string after `request_token=` and paste it into the Python prompt.
7. The access token is saved in `access_token.txt` for the rest of the day.

---

## 3. Configuration & Risk Settings (.env)

Edit `.env` in your project folder to set your API keys and risk thresholds:

```ini
# Zerodha Kite Connect Credentials
ZERODHA_API_KEY=your_api_key_here
ZERODHA_API_SECRET=your_api_secret_here
REDIRECT_URL=http://127.0.0.1

# Trading Mode: PAPER (Virtual Simulation) or LIVE (Real Broker Orders)
TRADING_MODE=PAPER

# Hardcoded Risk Controls (in INR)
MAX_DAILY_LOSS=2000       # Automatic kill-switch: halts trading if daily loss hits ₹2,000
MAX_RISK_PER_TRADE=500     # Maximum potential loss permitted per trade
```

---

## 3. Configuring Your Watchlist (stocks.md)

You can manage the stocks you want to monitor in [stocks.md](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/stocks.md). 
Simply add or remove bullet points (`- SYMBOL`):

```markdown
## Active Stocks to Monitor
- HEROMOTOCO
- IOC
- M&M
- POWERGRID
- WIPRO
- INFY
- RELIANCE
- TCS
```

All Python tools (`main.py --scan`, `main.py --loop`, `python -m src.news.run_news`) automatically load your watchlist directly from `stocks.md`.

---

## 4. Checking Portfolio & Margins

To inspect your live Zerodha account funds, available margin, and stock holdings with real-time unrealized P&L:

```bash
python -m src.fetch_holdings
```

---

## 5. Running Strategy Backtests with Python

Backtest strategies on historical data before risking capital. The engine includes **SuperTrend**, **EMA Crossover**, and **RSI Mean Reversion**.

### Backtest a single stock:
```bash
# Backtest M&M over the past 2 years (daily candles)
python -m src.strategy.run_backtest --symbol "M&M" --period "2y"

# Backtest any other stock in your portfolio
python -m src.strategy.run_backtest --symbol "HEROMOTOCO" --period "2y"
python -m src.strategy.run_backtest --symbol "IOC" --period "1y"
python -m src.strategy.run_backtest --symbol "POWERGRID" --period "2y"
```

### Backtest Indian Indices:
```bash
# Backtest NIFTY 50 Index
python -m src.strategy.run_backtest --symbol "^NSEI" --period "1y"

# Backtest BANK NIFTY Index
python -m src.strategy.run_backtest --symbol "^NSEBANK" --period "1y"
```

---

## 6. Running the Autonomous Trading Agent with Python

The primary agent entrypoint is `main.py`.

### Mode A: Watchlist Scan (Read-Only Analysis)
Scans your watchlist, computes technical indicators, and displays Buy/Sell signals without placing orders:
```bash
python main.py --scan
```

### Mode B: Single Instant Test Cycle (Off-Market / Weekends)
Evaluates your watchlist and executes orders immediately in **PAPER** mode (bypasses the market hours clock for testing):
```bash
python main.py --run-now
```

### Mode C: Continuous Live Trading Loop (Market Hours)
Runs continuously during live market hours (**9:15 AM to 3:30 PM IST**, Monday–Friday):
```bash
python main.py --loop --interval-sec 60
```
* Polls every 60 seconds during market hours.
* Automatically pauses when the market is closed.
* Automatically squares off all open intraday (MIS) positions at **3:15 PM IST**.

### Mode D: Custom Strategy & Custom Watchlist
```bash
# Run SuperTrend strategy on banking stocks
python main.py --strategy supertrend --watchlist "HDFCBANK,ICICIBANK,SBIN,KOTAKBANK" --scan

# Run EMA Crossover strategy on IT stocks
python main.py --strategy ema --watchlist "TCS,INFY,WIPRO,HCLTECH" --scan
```

---

## 7. Running Programmatically in Python Scripts

You can also import and use the agent components inside your own custom Python scripts or Jupyter notebooks:

```python
from src.agent import TradingAgent
from src.execution.order_manager import OrderManager

# 1. Initialize agent with preferred strategy
agent = TradingAgent(
    strategy_name="rsi", # options: "rsi", "supertrend", "ema"
    watchlist=["M&M", "IOC", "HEROMOTOCO", "POWERGRID"],
    mode="PAPER"
)

# 2. Run a scan and inspect signals
signals = agent.scan_watchlist()
for s in signals:
    print(f"Stock: {s['symbol']} | Price: ₹{s['price']} | Action: {s['action']}")

# 3. Execute a trade directly with safety checks
order_mgr = OrderManager(mode="PAPER")
res = order_mgr.place_order(
    symbol="INFY",
    transaction_type="BUY",
    quantity=10,
    order_type="MARKET",
    product="MIS",
    stop_loss_price=1050.0
)
print("Order Response:", res)
```

---

## 8. Risk Management System (RMS) Guardrails

Your agent is protected by three non-negotiable risk rules in `src/execution/risk_manager.py`:

1. **Max Daily Loss Cutoff (Kill-Switch)**: If today's combined realized and unrealized loss hits `MAX_DAILY_LOSS` (e.g. ₹2,000), the kill-switch triggers and rejects all subsequent BUY orders for the day.
2. **Per-Trade Risk Sizing**: Every trade calculates:
   $$\text{Quantity} = \max\left(1, \left\lfloor \frac{\text{MAX\_RISK\_PER\_TRADE}}{\text{Price} - \text{StopLoss}} \right\rfloor\right)$$
   If an order exceeds `MAX_RISK_PER_TRADE`, it is rejected.
3. **Margin Protection**: Before placing a live buy order, available Zerodha cash is verified. Orders exceeding available capital are rejected.

---

## 9. Switching Between Paper and Live Trading

> [!CAUTION]
> Only switch to LIVE mode after paper trading for at least 2–4 weeks during live market hours.

1. Open `.env`.
2. Update:
   ```ini
   TRADING_MODE=LIVE
   ```
3. Run the agent in Python:
   ```bash
   python main.py --loop
   ```
   Orders will now be transmitted directly to the National Stock Exchange (NSE) via your Zerodha account.

---

## 10. Python Command Reference Table

| Task | Command |
| :--- | :--- |
| **Check Holdings & Available Margins** | `python -m src.fetch_holdings` |
| **Scan Watchlist (Ensemble Consensus + News)** | `python main.py --scan` |
| **Fast Technical-Only Scan** | `python main.py --scan --no-news` |
| **Scan Single Strategy (SuperTrend)** | `python main.py --strategy supertrend --scan` |
| **Scan Single Strategy (RSI)** | `python main.py --strategy rsi --scan` |
| **Scan Single Strategy (EMA)** | `python main.py --strategy ema --scan` |
| **Check Stock News & Sentiment** | `python -m src.news.run_news --symbol "INFY"` |
| **Check Macro Market News (Nifty)** | `python -m src.news.run_news --market` |
| **Check Watchlist News Dashboard** | `python -m src.news.run_news --watchlist "M&M,IOC,HEROMOTOCO"` |
| **Run Instant Cycle (Off-Market / Test)** | `python main.py --run-now` |
| **Run Continuous Loop (Market Hours)** | `python main.py --loop --interval-sec 60` |
| **Generate 7-Day Performance Report** | `python report.py` |
| **Backtest a Stock (e.g. M&M 2 Years)** | `python -m src.strategy.run_backtest --symbol "M&M" --period "2y"` |
| **Test Execution & RMS Safety Checks** | `python -m src.execution.test_execution` |
