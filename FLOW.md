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
        VIX["India VIX (^INDIAVIX)"] --> VIXCheck{"VIX > 22.0?"}
        VIXCheck -->|Yes| VIXCut["Cut Daily Budget by 50%"]
        VIXCheck -->|No| FullBudget["Deploy Full Budget (2X MIS)"]
        RegimeCalc --> RegimeCheck{"NIFTY 50 Regime?"}
        RegimeCheck -->|BEARISH Downtrend| HaltLongs["🚨 HALT: Block Long Buys"]
        RegimeCheck -->|BULLISH or NEUTRAL| AllowLongs["✅ Macro Clear: Trading Permitted"]
    end

    subgraph Ingestion ["1. Target Universe & Cache"]
        Stocks["stocks.md (33 Liquid Symbols)"] --> Tokens["instruments_cache.json (10,481 Tokens)"]
        Tokens --> Config["config.toml Master Settings"]
    end

    subgraph ParallelScan ["2. High-Speed Parallel Engine"]
        AllowLongs & Config --> Pool["ThreadPoolExecutor (8 Worker Threads)"]
        Pool --> KiteHist["Zerodha Kite Historical API (15m Candles)"]
        Pool --> News["NLP News Sentiment Analyzer"]
        Pool --> Indicators["VWAP, ATR, ADX & RVol Engine"]
    end

    subgraph Consensus ["3. Multi-Strategy Consensus Engine"]
        KiteHist --> ClosedCheck["Closed-Candle Integrity (iloc[-2])"]
        ClosedCheck --> ST["SuperTrend (10, 3.0)"]
        ClosedCheck --> EMA["EMA Cross (9 / 21)"]
        ClosedCheck --> RSI["RSI Mean Rev (14, 30/70)"]
        ST & EMA & RSI --> Vote{"Consensus Check: At least 2/3 agree?"}
        Vote -->|No| Hold["HOLD: Low Conviction"]
        Vote -->|Yes| Signal["BUY Signal Generated"]
    end

    subgraph Filters ["4. Institutional Gatekeepers (ADX, RVol, News & VWAP)"]
        Signal --> Gate1{"Is News Sentiment BEARISH?"}
        News -.-> Gate1
        Gate1 -->|Yes| Veto1["🚫 NEWS VETO: Order Blocked"]
        Gate1 -->|No| Gate2{"Is ADX(14) >= 22.0?"}
        Indicators -.-> Gate2
        Gate2 -->|No: Choppy Regime| Veto2["🚫 ADX CHOP VETO: Market in Consolidation"]
        Gate2 -->|Yes: Trending| Gate3{"Is RVol >= 1.25x 20-SMA?"}
        Indicators -.-> Gate3
        Gate3 -->|No: Low Volume| Veto3["🚫 VOLUME VETO: Lack of Institutional Volume"]
        Gate3 -->|Yes: High Volume| Gate4{"Is Price >= Intraday VWAP?"}
        Indicators -.-> Gate4
        Gate4 -->|No: Below VWAP| Veto4["🚫 VWAP VETO: Institutional Distribution"]
        Gate4 -->|Yes: Above VWAP| Candidate["Candidate BUY Setup"]
    end

    subgraph RankingEngine ["5. Quantitative Conviction Ranking (100 Pts)"]
        Candidate --> Scorer["Score = Consensus (25) + RS Alpha (20) + VWAP (15) + ADX (15) + RVol (10) + News (10) + RSI (5)"]
        Scorer --> Hurdle{"Conviction Score >= min_conviction_score (75)?"}
        Hurdle -->|No| LowScore["🚫 CONVICTION GATE: Skip Setup"]
        Hurdle -->|Yes| Leaderboard["Sort Leaderboard: Descending Conviction"]
        Leaderboard --> SectorCheck{"Sector Count >= max_sector_allocation (2)?"}
        SectorCheck -->|Yes| SecBlock["🚫 SECTOR LIMIT: Skip Candidate"]
        SectorCheck -->|No| Slicing["2X MIS Sizing (3 Slots ~ ₹51,400 each):<br/>qty = min(slot_budget // price, 600 // sl_dist)"]
    end

    subgraph RMS ["6. Risk Management System"]
        Slicing --> R1{"Daily Net Loss >= MAX_DAILY_LOSS (₹2,000)?"}
        R1 -->|Yes| KillSwitch["🚨 KILL-SWITCH: Block Orders"]
        R1 -->|No| R2{"Active Slots >= max_open_positions (3)?"}
        R2 -->|Yes| SlotsFull["💼 Portfolio Full: 3 Active Positions"]
        R2 -->|No| Approved["✅ APPROVED FOR ROUTING"]
    end

    subgraph Execution ["7. Order Execution Router"]
        Approved --> Mode{"Mode: PAPER or LIVE?"}
        Mode -->|PAPER| Sim["Simulate Fill with Exact NSE Taxes (paper_trades.json)"]
        Mode -->|LIVE| Kite["kite.place_order (NSE Regular MIS)"]
        Kite --> SL["Register Exchange SL-M Order"]
    end

    subgraph PostTrade ["8. Active Position Management"]
        Sim & SL --> Monitor["Track Peak Price & Trailing SL"]
        Monitor -->|Profit >= 1.5%| Trail["Move SL Upward Behind Peak (+1.5%)"]
        Monitor -->|Score >= 80| Runner["Expand Target to 2.6x ATR (~4.0% - 4.5%)"]
        Monitor -->|Target or SL Hit| Exit["Execute Sell Exit Order"]
        Exit --> DeductFriction["Deduct Zerodha Brokerage, STT, GST, Stamp Duty"]
        DeductFriction --> Telegram["📲 Telegram Alert with Net PnL"]
    end
```

---

## 2. Order Placement & Stop-Loss Lifecycle (Sequence Diagram)

```mermaid
sequenceDiagram
    autonumber
    actor User as Trader
    participant Agent as Trading Agent
    participant KiteData as Kite Historical API
    participant Strategy as Multi-Factor Strategy
    participant News as News Analyzer
    participant RMS as Risk Manager
    participant Kite as Zerodha Kite API
    participant Telegram as Telegram Bot

    User->>Agent: python trade.py live
    Agent->>KiteData: Fetch 15m Candles for Watchlist (33 Stocks)
    KiteData-->>Agent: DataFrame (Closed Candles on iloc[-2])
    Agent->>Strategy: Evaluate Consensus, ADX(14) & RVol(20)
    Strategy-->>Agent: BUY Signal (Consensus 2/3, ADX >= 22, RVol >= 1.25x)
    Agent->>News: Check NLP Sentiment for Symbol
    News-->>Agent: Sentiment = BULLISH
    Agent->>RMS: Verify Capital (₹51.4k Slot, Max Risk ₹600, Kill-Switch ₹2,000)
    RMS-->>Agent: RMS Checks PASSED
    alt LIVE Mode
        Agent->>Kite: place_order(BUY, MARKET, MIS, Qty)
        Kite-->>Agent: Entry Order ID = 10001
        Agent->>Kite: place_order(SELL, SL-M, Trigger = SL)
        Kite-->>Agent: Exchange SL-M Order ID = 10002
    else PAPER Mode
        Agent->>Agent: Record in data/active_positions.json
    end
    Agent->>Telegram: 🔔 Send "BUY Order Placed" Alert
    loop Every 60s
        Agent->>Agent: Update Peak Price & Trailing SL (+1.5% Trigger)
        alt Trailing SL Moves Up
            Agent->>Kite: modify_order(10002, New Trigger)
            Agent->>Telegram: 📈 Send "Trailing SL Updated" Alert
        end
        alt Target (2.0x ATR or 2.6x ATR) or SL Hit
            Agent->>Kite: place_order(SELL, MARKET)
            Agent->>Kite: cancel_order(10002)
            Agent->>Agent: Deduct Brokerage, STT, GST, Stamp Duty, SEBI Fees
            Agent->>Telegram: 🎯 Send "Position Closed" Alert with Net PnL
        end
    end
```

---

## 3. Daily State Machine (Market Timetable)

```mermaid
stateDiagram-v2
    [*] --> Idle: Off-Market / Weekend
    Idle --> PreMarket: 08:45 AM IST (Warmup & Refresh Margins)
    PreMarket --> OpeningBuffer: 09:15 AM Market Open (Auction Buffer)
    OpeningBuffer --> MorningSession: 09:45 AM (Morning Momentum)
    
    state MorningSession {
        [*] --> ParallelScan
        ParallelScan --> ConsensusEval
        ConsensusEval --> ADXVolumeCheck
        ADXVolumeCheck --> ConvictionRanking
        ConvictionRanking --> RMSGate
        RMSGate --> ExecuteTrade
        ExecuteTrade --> TrailingSL
        TrailingSL --> ParallelScan: Next 60s Cycle
    }

    MorningSession --> MiddayBlackout: 11:30 AM IST (Lunch Consolidation)
    
    state MiddayBlackout {
        [*] --> MonitorOpenStops
        MonitorOpenStops --> MonitorTargets
        MonitorTargets --> FreezeNewEntries: No New BUYs
    }

    MiddayBlackout --> AfternoonSession: 01:15 PM IST (Institutional Flow)
    
    state AfternoonSession {
        [*] --> AfternoonScan
        AfternoonScan --> TrendContinuation
        TrendContinuation --> ExecuteAfternoonTrades
    }

    AfternoonSession --> DecayBuffer: 02:15 PM IST (New Entries Frozen)
    DecayBuffer --> IntradaySquareOff: 03:15 PM IST (Auto Square-Off All MIS)
    IntradaySquareOff --> PostMarket: 03:30 PM Market Close (Ledger & Reports)
    PostMarket --> Idle: 04:00 PM IST
```
