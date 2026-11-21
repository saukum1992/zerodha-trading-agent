# 🤖 AGENT SPECIFICATION & OPERATIONAL ARCHITECTURE

## 1. Identity & Mandate

* **Agent Name**: Zerodha Algorithmic Trading Agent
* **Target Markets**: National Stock Exchange (NSE) & Bombay Stock Exchange (BSE)
* **Broker API**: Zerodha Kite Connect v3 (`kiteconnect` Python SDK)
* **Primary Objective**: Capital preservation first, quantitative rule execution second, disciplined profit realization third.

---

## 2. Core Architectural Components

```mermaid
flowchart TD
    subgraph DataFeed ["Market Data & Intelligence Layer"]
        A1[Free Historical OHLCV Feed] --> B[Data Normalizer]
        A2[Kite Connect Live Quotes] --> B
        A3[Financial News & Media Feeds] --> N[Sentiment Analyzer]
    end

    subgraph StrategyCore ["Dual-Filter Decision Engine"]
        B --> C[Strategy Engine: RSI / SuperTrend / EMA]
        C -->|Technical Signal| D{Signal Gate}
        N -->|News Polarity| D
        D -->|Tech BUY + Bullish/Neutral News| E[CONFIRMED BUY]
        D -->|Tech BUY + Bearish News| V[NEWS VETO - ORDER BLOCKED]
        D -->|Tech SELL / Exit| S[EXIT SIGNAL]
    end

    subgraph RiskEngine ["Risk Management System RMS"]
        E --> R{RMS Gatekeeper}
        R -->|Check 1| F1[Daily MTM Loss < MAX_DAILY_LOSS]
        R -->|Check 2| F2[Trade Risk <= MAX_RISK_PER_TRADE]
        R -->|Check 3| F3[Available Margin Sufficient]
    end

    subgraph ExecutionCore ["Execution Router"]
        F1 & F2 & F3 -->|Approved| G{TRADING_MODE}
        G -->|PAPER| H1[Virtual Simulator data/paper_orders.json]
        G -->|LIVE| H2[Zerodha Kite place_order API]
        R -->|Rejected| J[RMS Block Log & Halt]
    end
```

---

## 3. Operational State Machine

The agent operates across distinct daily market phases based on Indian Standard Time (IST):

| Time Window (IST) | Market Phase | Agent Behavior |
| :--- | :--- | :--- |
| **08:45 – 09:15** | Pre-Market / Warmup | Verifies `access_token.txt`, refreshes holdings and account cash margins. |
| **09:15 – 15:15** | Active Trading Session | Executes strategy scan cycles every `N` seconds, computes position sizing, places orders (PAPER/LIVE). |
| **15:15 – 15:20** | Intraday Square-Off | Executes `square_off_all_mis()` to close all remaining open intraday positions before broker charges square-off fees. |
| **15:30 – 16:00** | Post-Market Summary | Generates daily trade ledger, computes net day P&L, updates trade logs. |
| **After 16:00 & Weekends** | Off-Market Idle | Normal loops pause; only runs when explicitly invoked with `--run-now` or `--scan`. |

---

## 4. Quantitative Strategy Specs

### Strategy 1: RSI Mean Reversion (`RSI_14_30.0_70.0`)
* **Lookback**: 14 periods.
* **Buy Condition**: RSI drops below 30.0 (Oversold extreme).
* **Exit Condition**: RSI crosses above 70.0 (Overbought) OR hits 6% profit target OR hits 3% Stop-Loss.
* **Optimal Market**: Sideways, oscillating, or large-cap quality equities (e.g. `M&M`, `INFY`).

### Strategy 2: SuperTrend (`SuperTrend_10_3.0`)
* **Parameters**: Period = 10, ATR Multiplier = 3.0.
* **Buy Condition**: Price closes above Upper Band (trend flips bullish).
* **Exit Condition**: Price closes below Lower Band (trend flips bearish).
* **Optimal Market**: Trending equities, index breakouts (e.g. `NIFTY`, `BANKNIFTY`).

### Strategy 3: EMA Crossover (`EMA_9_21`)
* **Fast EMA**: 9 periods | **Slow EMA**: 21 periods.
* **Buy Condition**: 9 EMA crosses above 21 EMA.
* **Exit Condition**: 9 EMA crosses below 21 EMA.

---

## 5. Non-Negotiable Risk Rules (RMS Contract)

1. **Hardcoded Max Daily Loss Kill-Switch**:
   * If total mark-to-market loss on open positions + realized losses reaches `MAX_DAILY_LOSS` (default: ₹2,000), the `kill_switch_triggered` flag activates.
   * **Action**: All open orders cancelled, further BUY orders completely blocked for the day.

2. **Position Sizing Formula**:
   $$\text{Quantity} = \max\left(1, \left\lfloor \frac{\text{MAX\_RISK\_PER\_TRADE}}{\text{Price} - \text{StopLoss}} \right\rfloor\right)$$
   * Protects portfolio equity so no single bad trade damages the account.

3. **Stop-Loss / Take-Profit Ratio**:
   * Default ratio: **1:2 Risk-to-Reward**.
   * Stop-Loss: -3% from entry.
   * Target: +6% from entry.

---

## 6. Security & Credential Isolation

* **Zero Hardcoding**: All secrets reside in `.env`.
* **Git Protection**: `.gitignore` strictly blocks `.env`, `access_token.txt`, and runtime order logs from entering version control.
* **OAuth Integrity**: In compliance with Zerodha's developer terms, passwords and OTP keys are never transmitted over external networks or saved in code repositories.

---

## 7. Extending the Agent

To add a new custom strategy:
1. Inherit from `BaseStrategy` in [src/strategy/base_strategy.py](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/src/strategy/base_strategy.py).
2. Implement `generate_signals(self, df: pd.DataFrame) -> pd.DataFrame`.
3. Set `signal = 1` for BUY and `signal = -1` for SELL.
4. Plug it into [src/agent.py](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/src/agent.py).
