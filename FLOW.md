# 📊 System Flow & Architecture Diagrams (Mermaid.js)

This document contains native Mermaid.js diagrams mapping the architecture, order sequence, decision tree, and state machine of the Zerodha Trading Agent.

> [!TIP]
> You can also view these diagrams interactively in any web browser with dark-mode styling by opening **[diagram.html](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/diagram.html)**!

---

## 1. End-to-End System Flowchart

```mermaid
flowchart TD
    subgraph MacroRegime ["0. Macro Market Regime Gatekeeper"]
        Nifty["NIFTY 50 (^NSEI)"] --> RegimeCalc["EMA 9 & 21 Trend Classifier"]
        RegimeCalc --> RegimeCheck{"NIFTY 50 Regime?"}
        RegimeCheck -->|BEARISH Downtrend| HaltLongs["🚨 HALT: Block Long Buys"]
        RegimeCheck -->|BULLISH or NEUTRAL| AllowLongs["✅ Macro Clear: Trading Permitted"]
    end

    subgraph Ingestion ["1. Target Universe"]
        Stocks["stocks.md (36+ Symbols)"] --> Config["config.toml Settings"]
    end

    subgraph ParallelScan ["2. High-Speed Parallel Engine"]
        AllowLongs & Config --> Pool["ThreadPoolExecutor (8 Worker Threads)"]
        Pool --> YF["yfinance OHLCV Candles"]
        Pool --> News["NLP News Sentiment Analyzer"]
        Pool --> Indicators["VWAP & ATR (14) Engine"]
    end

    subgraph Consensus ["3. Multi-Strategy Consensus Engine"]
        YF --> ST["SuperTrend (10, 3.0)"]
        YF --> EMA["EMA Cross (9 / 21)"]
        YF --> RSI["RSI Mean Rev (14, 35/65)"]
        ST & EMA & RSI --> Vote{"Consensus Check: At least 2/3 agree?"}
        Vote -->|No| Hold["HOLD: Low Conviction"]
        Vote -->|Yes| Signal["BUY Signal Generated"]
    end

    subgraph Filters ["4. Dual Institutional Filters (News & VWAP)"]
        Signal --> Gate1{"Is News Sentiment BEARISH?"}
        News -.-> Gate1
        Gate1 -->|Yes| Veto1["🚫 NEWS VETO: Order Blocked"]
        Gate1 -->|No| Gate2{"Is Price >= Intraday VWAP?"}
        Indicators -.-> Gate2
        Gate2 -->|No: Below VWAP| Veto2["🚫 VWAP VETO: Institutional Distribution"]
        Gate2 -->|Yes: Above VWAP| Candidate["Candidate BUY Setup"]
    end

    subgraph RankingEngine ["5. Conviction Ranking & Volatility Parity"]
        Candidate --> Scorer["Multi-Factor Score (0-100):<br/>Consensus (35) + News (30) + VWAP (20) + RSI (15)"]
        Scorer --> Leaderboard["Sort Leaderboard: Descending Conviction"]
        Leaderboard --> SectorCheck{"Sector Count >= max_sector_allocation (2)?"}
        SectorCheck -->|Yes| SecBlock["🚫 SECTOR LIMIT: Skip Candidate"]
        SectorCheck -->|No| Slicing["ATR Volatility Parity Sizing:<br/>sl_dist = 1.5 * ATR<br/>qty = min(risk_sizing, capital_slice)"]
    end

    subgraph RMS ["6. Risk Management System"]
        Slicing --> R1{"Daily Loss >= MAX_DAILY_LOSS?"}
        R1 -->|Yes| KillSwitch["🚨 KILL-SWITCH: Block Orders"]
        R1 -->|No| R2{"Deployed + Order > daily_budget?"}
        R2 -->|Yes| BudgetBlock["❌ Budget Exceeded"]
        R2 -->|No| Approved["✅ APPROVED FOR ROUTING"]
    end

    subgraph Execution ["7. Order Execution Router"]
        Approved --> Mode{"Mode: PAPER or LIVE?"}
        Mode -->|PAPER| Sim["Simulate Fill in data/paper_orders.json"]
        Mode -->|LIVE| Kite["kite.place_order (NSE Regular MIS)"]
        Kite --> SL["Register Exchange SL-M Order"]
    end

    subgraph PostTrade ["8. Active Position Management"]
        Sim & SL --> Monitor["Track Peak Price & Trailing SL"]
        Monitor -->|Profit >= 2%| Trail["Move SL Upward Behind Peak"]
        Monitor -->|Target or SL Hit| Exit["Execute Sell Exit Order"]
        Exit --> CancelSL["kite.cancel_order (Cancel Open SL-M)"]
        Sim & Exit & KillSwitch --> Telegram["📲 Instant Telegram Alert"]
    end
```

---

## 2. Order Placement & Stop-Loss Lifecycle (Sequence Diagram)

```mermaid
sequenceDiagram
    autonumber
    actor User as Trader
    participant Agent as Trading Agent
    participant Strategy as Ensemble Strategies
    participant News as News Analyzer
    participant RMS as Risk Manager
    participant Kite as Zerodha Kite API
    participant Telegram as Telegram Alert

    User->>Agent: python trade.py live
    Agent->>Strategy: Generate Multi-Strategy Consensus (40 Stocks)
    Strategy-->>Agent: Signal = BUY (2/3 Majority Agreement)
    Agent->>News: Check Sentiment for Symbol
    News-->>Agent: Sentiment = BULLISH (Confirmed)
    Agent->>RMS: Validate (Budget, Risk per Trade, Kill-switch)
    RMS-->>Agent: RMS Checks PASSED
    alt LIVE Mode
        Agent->>Kite: place_order(BUY, MARKET, MIS)
        Kite-->>Agent: Entry Order ID = 10001
        Agent->>Kite: place_order(SELL, SL-M, Trigger = SL)
        Kite-->>Agent: Exchange SL-M Order ID = 10002
    else PAPER Mode
        Agent->>Agent: Record in data/paper_orders.json
    end
    Agent->>Telegram: 🔔 Send "BUY Order Placed" Alert
    loop Every 60s
        Agent->>Agent: Update Peak Price & Trailing SL
        alt Trailing SL Moves Up
            Agent->>Kite: modify_order(10002, New Trigger)
            Agent->>Telegram: 📈 Send "Trailing SL Updated" Alert
        end
        alt Target (6%) or SL (3%) Hit
            Agent->>Kite: place_order(SELL, MARKET)
            Agent->>Kite: cancel_order(10002)
            Agent->>Telegram: 🎯 Send "Position Closed" Alert with P&L
        end
    end
```

---

## 3. Daily State Machine (Market Timetable)

```mermaid
stateDiagram-v2
    [*] --> Idle: Off-Market / Weekend
    Idle --> PreMarket: 08:45 AM IST (Warmup)
    PreMarket --> Authentication: 09:00 AM IST
    Authentication --> ActiveSession: 09:15 AM Market Open
    
    state ActiveSession {
        [*] --> ParallelScan
        ParallelScan --> ConsensusEval
        ConsensusEval --> NewsFilter
        NewsFilter --> RMSGate
        RMSGate --> ExecuteTrade
        ExecuteTrade --> TrailingSL
        TrailingSL --> ParallelScan: Next 60s Tick
    }

    ActiveSession --> IntradaySquareOff: 03:15 PM IST
    IntradaySquareOff --> PostMarket: 03:30 PM Market Close
    PostMarket --> ReportGeneration: Generate P&L Ledger
    ReportGeneration --> Idle: Night / Sleep
```
