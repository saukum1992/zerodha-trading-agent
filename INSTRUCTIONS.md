# 📘 Zerodha Trading Agent — Complete User Guide & Instructions

This guide covers everything you need to operate, backtest, and trade with your Zerodha Algorithmic Trading Agent.

---

## 📑 Table of Contents
1. [Daily Morning Authentication](#1-daily-morning-authentication)
2. [Configuration & Risk Settings (.env)](#2-configuration--risk-settings-env)
3. [Checking Portfolio & Margins](#3-checking-portfolio--margins)
4. [Running Strategy Backtests](#4-running-strategy-backtests)
5. [Running the Autonomous Trading Agent](#5-running-the-autonomous-trading-agent)
6. [Risk Management System (RMS) Guardrails](#6-risk-management-system-rms-guardrails)
7. [Switching Between Paper and Live Trading](#7-switching-between-paper-and-live-trading)
8. [Useful Commands Reference](#8-useful-commands-reference)

---

## 1. Daily Morning Authentication

> [!NOTE]
> Zerodha requires a fresh session token every calendar day. Tokens remain valid until **6:00 AM IST the next morning**. Once logged in, you do **not** need to log in again during that day.

### Morning Login Steps:
1. Open your terminal in the project directory:
   ```powershell
   cd C:\Users\sauku\VSCode\zerodha-trading-agent
   ```
2. Run any command (for example, portfolio check):
   ```powershell
   python -m src.fetch_holdings
   ```
3. If the token is expired, the terminal will display your login URL:
   ```text
   https://kite.zerodha.com/connect/login?api_key=YOUR_API_KEY&v=3
   ```
4. Open the link in your browser, enter your Zerodha credentials and 6-digit TOTP.
5. Zerodha redirects you to:
   ```text
   http://127.0.0.1/?status=success&request_token=YOUR_TOKEN&action=login...
   ```
6. Copy the string after `request_token=` and paste it into the terminal.
7. Your access token is saved in `access_token.txt` and automatically reused for all scripts throughout the day.

---

## 2. Configuration & Risk Settings (.env)

Open `.env` to adjust your trading parameters:

```ini
# Kite Connect Credentials
ZERODHA_API_KEY=your_api_key_here
ZERODHA_API_SECRET=your_api_secret_here
REDIRECT_URL=http://127.0.0.1

# Trading Mode: PAPER (Virtual Simulation) or LIVE (Real Money Orders)
TRADING_MODE=PAPER

# Hardcoded Risk Limits (in INR)
MAX_DAILY_LOSS=2000       # Automatic kill-switch: stops all trading if daily loss hits ₹2,000
MAX_RISK_PER_TRADE=500     # Maximum potential loss allowed per trade
```

---

## 3. Checking Portfolio & Margins

To inspect your live account funds, available equity margin, and stock holdings with real-time unrealized P&L:

```powershell
python -m src.fetch_holdings
```

---

## 4. Running Strategy Backtests

Backtest strategies on historical data before risking capital. The engine includes **SuperTrend**, **EMA Crossover**, and **RSI Mean Reversion**.

```powershell
# Backtest M&M over the past 2 years (daily candles)
python -m src.strategy.run_backtest --symbol "M&M" --period "2y"

# Backtest any stock in your portfolio
python -m src.strategy.run_backtest --symbol "HEROMOTOCO" --period "2y"
python -m src.strategy.run_backtest --symbol "IOC" --period "1y"

# Backtest NIFTY 50 Index
python -m src.strategy.run_backtest --symbol "^NSEI" --period "1y"
```

The backtester accounts for:
* Position sizing (risking up to 2% of capital per trade)
* Fixed Stop-Loss (3%) and Profit Target (6%)
* Real-world brokerage and slippage costs (0.05% per trade)

---

## 5. Running the Autonomous Trading Agent

The agent is controlled via `main.py`.

### Option A: Read-Only Market Scan
Scans your watchlist, evaluates indicators, and prints Buy/Sell signals without placing orders:
```powershell
python main.py --scan
```

### Option B: Test Cycle (Anytime / Weekend / Off-Hours)
Runs an immediate evaluation and places simulated test orders in **PAPER** mode (ignores market clock):
```powershell
python main.py --run-now
```

### Option C: Live Continuous Trading Loop (Market Hours)
Runs continuously during market hours (**9:15 AM to 3:30 PM IST**, Monday–Friday):
```powershell
python main.py --loop --interval-sec 60
```
* Polls every 60 seconds during market hours.
* Pauses automatically when the market closes.
* Automatically squares off all open intraday (MIS) positions at **3:15 PM IST**.

### Option D: Custom Strategy & Watchlist
```powershell
# Use SuperTrend on banking stocks
python main.py --strategy supertrend --watchlist "HDFCBANK,ICICIBANK,SBIN,KOTAKBANK" --scan

# Use EMA Crossover on IT stocks
python main.py --strategy ema --watchlist "TCS,INFY,WIPRO,HCLTECH" --scan
```

---

## 6. Risk Management System (RMS) Guardrails

Your agent is protected by three non-negotiable risk rules in `src/execution/risk_manager.py`:

1. **Max Daily Loss Cutoff (Kill-Switch)**: If today's combined realized and unrealized loss hits `MAX_DAILY_LOSS` (e.g. ₹2,000), the kill-switch triggers and rejects all subsequent BUY orders for the day.
2. **Per-Trade Risk Sizing**: Every trade calculates:
   $$\text{Quantity} = \frac{\text{MAX\_RISK\_PER\_TRADE}}{\text{Price} - \text{StopLoss}}$$
   If an order exceeds `MAX_RISK_PER_TRADE`, it is blocked.
3. **Margin Protection**: Before placing a live buy order, available Zerodha cash is verified. Orders exceeding available capital are rejected.

---

## 7. Switching Between Paper and Live Trading

> [!CAUTION]
> Only switch to LIVE mode after paper trading for at least 2–4 weeks during market hours.

1. Open `.env`.
2. Update:
   ```ini
   TRADING_MODE=LIVE
   ```
3. Run the agent:
   ```powershell
   python main.py --loop
   ```
   Orders will now be transmitted directly to the National Stock Exchange (NSE) via Zerodha.

---

## 8. Useful Commands Reference

| Task | Command |
| :--- | :--- |
| **Check Holdings & Funds** | `python -m src.fetch_holdings` |
| **Scan Watchlist Signals** | `python main.py --scan` |
| **Execute Instant Test Cycle** | `python main.py --run-now` |
| **Run Live Market Loop** | `python main.py --loop --interval-sec 60` |
| **Backtest a Stock** | `python -m src.strategy.run_backtest --symbol "SYMBOL" --period "2y"` |
| **Test Execution & RMS** | `python -m src.execution.test_execution` |
