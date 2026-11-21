# Zerodha Algorithmic Trading Agent

A modular, production-ready Algorithmic Trading Agent framework built with Python and Zerodha's [Kite Connect API](https://kite.trade/) following official Zerodha agent standards.

---

## Architecture Overview

```text
zerodha-trading-agent/
├── .env                        # Private API keys & risk thresholds (git-ignored)
├── .env.example                # Template for credentials
├── requirements.txt            # kiteconnect, yfinance, pandas, pyotp, requests
├── access_token.txt            # Daily cached Kite session token (auto-managed)
├── data/                       # Cached historical candles and paper trade logs
├── main.py                     # Main Python agent CLI entrypoint
├── INSTRUCTIONS.md             # Complete step-by-step user guide
├── AGENT.md                    # Technical architecture & operational specs
└── src/
    ├── config.py               # Global settings & risk parameters
    ├── auth.py                 # OAuth login & daily session management
    ├── agent.py                # TradingAgent loop, market clock & decision engine
    ├── fetch_holdings.py       # Live account portfolio, margins & PnL reporting
    ├── strategy/
    │   ├── data_loader.py      # Free historical candle loader (NSE/BSE)
    │   ├── base_strategy.py    # Abstract strategy class
    │   ├── strategies.py       # SuperTrend, EMA Crossover, RSI Mean Reversion
    │   ├── backtester.py       # Quantitative backtest engine with SL/TP & sizing
    │   └── run_backtest.py     # CLI to backtest any stock across timeframes
    └── execution/
        ├── risk_manager.py     # RMS guardrails: Max daily loss kill-switch & trade risk
        ├── order_manager.py    # Order router supporting PAPER and LIVE Kite execution
        └── test_execution.py   # Test suite for order simulation and RMS protection
```

---

## Python Quick Start Commands

### 1. View Account & Stock Holdings
Fetches live account funds, margins, and stock holdings with unrealized P&L:
```bash
python -m src.fetch_holdings
```

### 2. Run Strategy Backtesting
Compare SuperTrend, EMA Crossover, and RSI strategies on any NSE stock or index:
```bash
# Backtest M&M for 2 years
python -m src.strategy.run_backtest --symbol "M&M" --period "2y"

# Backtest any stock in your portfolio (e.g. HEROMOTOCO, IOC, POWERGRID)
python -m src.strategy.run_backtest --symbol "HEROMOTOCO" --period "2y"

# Backtest NIFTY 50 index
python -m src.strategy.run_backtest --symbol "^NSEI" --period "1y"
```

### 3. Run the Autonomous Trading Agent
```bash
# Scan watchlist and view Buy/Sell signals (read-only)
python main.py --scan

# Run a test cycle immediately (works off-market / on weekends)
python main.py --run-now

# Run continuous trading loop during market hours (9:15 AM - 3:30 PM IST)
python main.py --loop --interval-sec 60
```

### 4. Test Order Execution & Risk Controls
Verifies simulated order placement and RMS rejection of high-risk trades:
```bash
python -m src.execution.test_execution
```

---

## Risk Management (RMS) & Trading Modes

* **PAPER Mode (Default)**: In `.env`, setting `TRADING_MODE=PAPER` allows full strategy testing and order logging without sending real orders to Zerodha.
* **LIVE Mode**: Changing `TRADING_MODE=LIVE` routes real orders to Zerodha Kite.
* **Safety Guardrails**:
  * `MAX_DAILY_LOSS`: Automatic kill-switch that blocks new buy orders if cumulative loss hits the cutoff.
  * `MAX_RISK_PER_TRADE`: Blocks individual orders whose Stop-Loss risk exceeds the limit.
