# 📊 System Flow & Architecture Diagrams (Mermaid.js)

This document contains native Mermaid.js diagrams mapping the architecture, order sequence, decision tree, and state machine of the Zerodha Trading Agent.

> [!TIP]
> You can also view these diagrams interactively in any web browser with dark-mode styling by opening **[diagram.html](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/diagram.html)**!

---

## 1. End-to-End System Flowchart

```mermaid
flowchart TD
    subgraph MacroRegime ["0. Macro Market Regime Gatekeeper"]
        Nifty["NIFTY 50 (Zerodha Token 256265)"] --> RegimeCalc["EMA 9 & 21 Trend & Opening Gap Classifier"]
        VIX["India VIX (Zerodha Token 264969)"] --> VIXCheck{"VIX Available & Quoted?"}
        VIXCheck -->|No in LIVE: Unknown| VIXFailClosed["🚨 FAIL-CLOSED: Block Long Buys"]
        VIXCheck -->|Yes: VIX > 22.0| VIXCut["Cut Daily Budget by 50%"]
        VIXCheck -->|Yes: VIX <= 22.0| FullBudget["Deploy Full Budget (2X MIS)"]
        RegimeCalc --> RegimeCheck{"NIFTY 50 Regime?"}
        RegimeCheck -->|BEARISH or Severe Gap-Down| HaltLongs["🚨 HALT: Block Long Buys"]
        RegimeCheck -->|BULLISH or NEUTRAL| AllowLongs["✅ Macro Clear: Trading Permitted"]
    end

    subgraph Ingestion ["1. Target Universe & Cache"]
        Stocks["stocks.md (33 Liquid Symbols)"] --> Tokens["instruments_cache.json (10,481 Tokens)"]
        Tokens --> Config["config.toml Master Settings"]
    end

    subgraph ParallelScan ["2. High-Speed Parallel Engine"]
        AllowLongs & Config --> Pool["ThreadPoolExecutor (8 Worker Threads)"]
        Pool --> KiteHist["Zerodha Kite Historical API (15m Candles)"]
        Pool --> News["Google News India RSS + yfinance Engine"]
        Pool --> NSEDisc["NSE Direct Regulatory Disclosures API"]
        Pool --> Indicators["VWAP, ATR, ADX & RVol Engine"]
    end

    subgraph Consensus ["3. Multi-Strategy Consensus Engine"]
        KiteHist --> ClosedCheck["Closed-Candle Integrity (iloc[-2] & Backtest Open Execution)"]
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
        Gate4 -->|Yes: Above VWAP| Gate5{"Active NSE Critical Red Flag (SEBI probe, raid, auditor/CFO resignation, CIRP)?"}
        NSEDisc -.-> Gate5
        Gate5 -->|Yes: Critical Filing| Veto5["🚫 REGULATORY FILING VETO: Order Blocked"]
        Gate5 -->|No: Filings Clean| Candidate["Candidate BUY Setup"]
    end

    subgraph RankingEngine ["5. Quantitative Conviction Ranking (100 Pts)"]
        Candidate --> Scorer["Score = Consensus (25) + RS Alpha (20) + VWAP (15) + ADX (15) + RVol (10) + News (10) + RSI (5)"]
        Scorer --> Hurdle{"Conviction Score >= min_conviction_score (70)?"}
        Hurdle -->|No| LowScore["🚫 CONVICTION GATE: Skip Setup"]
        Hurdle -->|Yes| Leaderboard["Sort Leaderboard: Descending Conviction"]
        Leaderboard --> Slicing["2X MIS Sizing (3 Slots ~ ₹51,400 each):<br/>qty = min(slot_budget // price, 600 // sl_dist)"]
        Slicing --> Intent["Generate OrderIntent(symbol, side, qty, price, sl, tag)"]
    end

    subgraph PreTradeService ["6. Institutional Pre-Trade Validation Service (PreTradeValidator)"]
        Intent --> PT_Sector{"Mapped NSE Sector?"}
        PT_Sector -->|Unknown/Unmapped| RejSec["🚫 REJECT: Fail-Closed Unmapped Sector"]
        PT_Sector -->|Valid Sector| PT_SecCap{"Sector Position Limit < 2?"}
        PT_SecCap -->|Limit Reached| RejSecCap["🚫 REJECT: Sector Concentration Cap"]
        PT_SecCap -->|Clear| PT_Group{"Conglomerate Group Cap < 1?"}
        PT_Group -->|Limit Reached| RejGroup["🚫 REJECT: Conglomerate Cluster Cap"]
        PT_Group -->|Clear| PT_Loss{"Daily Realized + Live MTM Loss < ₹2,000?"}
        PT_Loss -->|Hurdle Breached / MTM Quote Failed| RejLoss["🚨 REJECT: Daily Loss Fail-Closed Halt"]
        PT_Loss -->|Clear| PT_Slot{"Independent OrderManager Slots < 3?"}
        PT_Slot -->|Slots Full| RejSlot["💼 REJECT: Portfolio Position Limit (3)"]
        PT_Slot -->|Clear| PT_Orders{"Orders Today < Max & Cooldown Clear?"}
        PT_Orders -->|Cooldown / Limit Hit| RejOrders["⏳ REJECT: Frequency Limit / Cooldown Active"]
        PT_Orders -->|All Passed| Approved["✅ APPROVED INTENT FOR ROUTING"]
    end

    subgraph Execution ["7. Order Execution Router"]
        Approved --> Mode{"Mode: PAPER or LIVE?"}
        Mode -->|PAPER| Sim["Simulate Fill with Tick-Snapped Slippage & Exact Taxes (paper_trades.json)"]
        Mode -->|LIVE| Kite["kite.place_order (NSE Regular MIS)"]
        Kite --> SL["Register Exchange Stop-Loss Limit (ORDER_TYPE_SL)"]
    end

    subgraph PostTrade ["8. Active Position Management"]
        Sim & SL --> Monitor["Track Peak Price & Trailing SL"]
        Monitor -->|Profit >= 1.5%| Trail["Move SL Upward Behind Peak (+1.5%)"]
        Monitor -->|Score >= 80| Runner["Expand Target to 2.6x ATR (~4.0% - 4.5%)"]
        Monitor -->|Target or SL Hit| CancelSL["Cancel Open Exchange SL Order"]
        CancelSL --> Exit["Execute Market Exit Order (SELL)"]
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
    participant Supervisor as Loop Supervisor
    participant QuoteEngine as Throttled Quote Provider

    User->>Agent: python trade.py live
    Agent->>QuoteEngine: get_quotes([symbols]) (Thread-safe, >= 1.05s spacing)
    QuoteEngine->>Kite: Batched quote(batch)
    Kite-->>QuoteEngine: Quotes dict
    QuoteEngine-->>Agent: Snapped quotes & depth (Fail-conservative SL fallback on quote failure)
    Agent->>KiteData: Fetch 15m Candles for Watchlist (33 Stocks)
    KiteData-->>Agent: DataFrame (Closed Candles on iloc[-2])
    Agent->>Strategy: Evaluate Consensus, ADX(14) & RVol(20)
    Strategy-->>Agent: BUY Signal (Consensus 2/3, ADX >= 22, RVol >= 1.25x)
    Agent->>News: Check NLP Sentiment for Symbol
    News-->>Agent: Sentiment = BULLISH
    Agent->>RMS: Verify Capital (₹51.4k Slot, Max Risk ₹600, Kill-Switch ₹2,000)
    RMS-->>Agent: RMS Checks PASSED
    alt LIVE Mode
        Agent->>Kite: Check orders() for deterministic tag AGY<hash> (Idempotency)
        alt Tag Found
            Kite-->>Agent: Adopt existing order ID without duplicate placement
        else Tag Not Found
            Agent->>Kite: place_order(BUY, MARKET, MIS, Qty, tag="AGY<hash>")
            Kite-->>Agent: Entry Order ID = 10001
        end
        Agent->>Kite: place_order(SELL, ORDER_TYPE_SL, Trigger = SL, Limit = SL*0.997)
        Kite-->>Agent: Exchange SL-Limit Order ID = 10002
    else PAPER Mode
        Agent->>Agent: Record in data/active_positions_paper.json
    end
    Agent->>Telegram: 🔔 Send "BUY Order Placed" Alert
    loop Every 60s (With Broker Reconciliation)
        Agent->>Kite: reconcile_with_broker() (Broker state wins!)
        Agent->>Agent: Update Peak Price & Trailing SL (+1.5% Trigger)
        alt Trailing SL Moves Up
            Agent->>Kite: modify_order(10002, New Trigger & Snapped Limit)
            Agent->>Telegram: 📈 Send "Trailing SL Updated" Alert
        end
        alt Target (2.0x ATR or 2.6x ATR) or SL Hit / Watchdog Triggered
            Agent->>Kite: cancel_order(10002) (Cancel open SL order FIRST)
            Agent->>Kite: place_order(SELL, MARKET, MIS)
            alt Complete Fill
                Agent->>Agent: Deduct Statutory Fees & Log Full Trade
                Agent->>Agent: set_cooldown(symbol, 30 mins)
            else Partial Fill
                Agent->>Agent: Deduct Fees for Filled Qty & Retain Remainder in State
                Agent->>Kite: Re-arm SL-Limit order for remaining quantity
            end
            Agent->>Telegram: 🎯 Send "Position Closed" Alert with Net PnL
        end
        alt Cycle Exception Occurs
            alt TokenException (Expired / Rejected Session)
                Supervisor->>Telegram: 🔐 Pause Cycles & Send /login Prompt
                User->>Telegram: /login <redirected_url_or_request_token>
                Telegram->>Agent: Complete Session & Resume Loop
            else Other Cycle Exception
                Supervisor->>Supervisor: consecutive_errors += 1
                Supervisor->>Telegram: ⚠️ Broadcast Cycle Exception Alert
                alt 3 Consecutive Errors
                    Supervisor->>Agent: emergency_kill_and_square_off()
                end
            end
        else Clean Cycle
            Supervisor->>Supervisor: consecutive_errors = 0
        end
        alt Telegram Remote Control Command
            User->>Telegram: /kill | /resume | /portfolio | /log [n] | /status | /help
            alt /kill
                Telegram->>Agent: Persist trading_halt_<mode>.json & Pause Cycles
            else /resume
                Telegram->>Agent: Clear Halt Lock & Resume Cycles
            else /portfolio
                Telegram->>Kite: Fetch Live Profile, Margins, Holdings & Positions
                Kite-->>Telegram: Reply Live Account Feed (PAPER or LIVE)
            else /log [n] (0 -> last 10)
                Telegram->>Agent: Read Last n Lines of agent_YYYY-MM-DD.log (Redacted)
            end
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

---

## 5. Long-Term / Swing Momentum Trend-Following Flowchart (CNC Delivery)

```mermaid
flowchart TD
    subgraph SwingBudget ["0. Capital Segregation & Compounding Engine"]
        Budget["[swing] capital_budget + Realized Net PnL (compound_sizing)"]
        ActivePos["swing_portfolio_{mode}.json (Active Holdings)"]
        Budget --> Deployed["Deployed Capital = Sum(Qty * BuyPrice)"]
        Deployed --> FreeBudget["Available Swing Budget = Effective Budget - Deployed"]
        FreeBudget --> SlotSize["Slot Allocation: 50% Slot Cap (2 Slots) x regime_size_mult"]
    end

    subgraph SwingScanner ["1. Stage 2 Daily Candle Screener"]
        Watchlist["stocks.md (Watchlist)"] --> DailyKite["Zerodha Kite Historical API (1d, 1y Lookback)"]
        DailyKite --> EMA50["50-day EMA"]
        DailyKite --> SMA200["200-day SMA"]
        DailyKite --> High20["20-day High Breakout Level"]
        DailyKite --> VolSMA["50-day Volume SMA & RVol"]
        DailyKite --> ADX14["Wilder's ADX(14)"]
        DailyKite --> RS["60-day Relative Strength vs NIFTY 50"]
    end

    subgraph SwingSetupGate ["2. Quantitative Stage 2 Setup Gates"]
        EMA50 & SMA200 --> Stage2{"Price > 50 EMA > 200 SMA?"}
        Stage2 -->|No| RejectS2["Skip: Not in Stage 2 Uptrend"]
        Stage2 -->|Yes| Breakout{"Price >= 0.99 * 20d High?"}
        Breakout -->|No| RejectBO["Skip: No 20d Breakout Proximity"]
        Breakout -->|Yes| ADXGate{"Daily ADX(14) >= 20.0?"}
        ADXGate -->|No| RejectADX["Skip: Weak Daily Trend"]
        ADXGate -->|Yes| RVolGate{"Daily Volume >= 1.3x 50-SMA Vol?"}
        RVolGate -->|No| RejectVol["Skip: Insufficient Institutional Volume"]
        RVolGate -->|Yes| RSFloor{"Relative Strength Alpha > 0.0%?"}
        RSFloor -->|No| RejectRS["Skip: Negative Benchmark Alpha"]
        RSFloor -->|Yes| RegCheck{"Critical NSE Regulatory Filing?"}
        RegCheck -->|Yes: SEBI/CFO/NCLT| VetoReg["🚫 REGULATORY VETO: Exclude Stock"]
        RegCheck -->|No: Clean| Qualify["Qualified Candidate: Conviction Scored (0-100)"]
    end

    subgraph SwingExecution ["3. CNC Delivery Execution Router & Pre-Trade Gates"]
        Qualify --> Rank["Sort Candidates by Conviction Descending"]
        Rank --> MarketOpenGate{"is_market_open() True?"}
        MarketOpenGate -->|No| BlockClock["🚫 BLOCK: Market Closed / Weekend"]
        MarketOpenGate -->|Yes| RegimeGate{"HYBRID_VOL_SMA200 Regime allow_longs?"}
        RegimeGate -->|No| BlockRegime["🚫 BLOCK: Macro Bearish / High-Vol Regime"]
        RegimeGate -->|Yes: 1.0x or 0.5x Mult| RiskCapGate{"Aggregate Risk <= 8% Effective Budget?"}
        RiskCapGate -->|No| BlockRisk["🚫 BLOCK: Portfolio Risk Cap Reached"]
        RiskCapGate -->|Yes| PreTradeGate{"PreTradeValidator (Sector Cap <= 2)?"}
        PreTradeGate -->|No| BlockPTV["🚫 BLOCK: Sector / RMS Veto"]
        PreTradeGate -->|Yes| BudgetCheck{"Available Budget >= Slot Cost & Slots < 2?"}
        BudgetCheck -->|Yes| ExecMode{"Mode: PAPER or LIVE?"}
        ExecMode -->|PAPER| SimCNC["Simulate Fill with Tick-Snapped Slippage (BUY up) & Simulated GTT"]
        ExecMode -->|LIVE| LiveCNC["Zerodha Kite place_order: product='CNC', type='MARKET' (Record Real Fill Price & Qty)"]
        LiveCNC --> GTTStop["Register Exchange GTT Stop-Loss (Durable Across Days, 4% Limit Buffer for Overnight Gaps)"]
        BudgetCheck -->|No| SkipCap["Skip: Swing Capital Exhausted"]
    end

    subgraph SwingLifecycle ["4. Active Position Monitoring & Exits"]
        SimCNC & GTTStop --> ActiveHolding["Active Swing Holding (CNC Delivery with GTT Protection)"]
        ActiveHolding -.->|Reconcile| ReconcileGTT["Per-Cycle GTT Reconciliation (Manages Registered GTTs, Verifies Broker Holdings, Protects Foreign GTTs; Init Side-Effect Free)"]
        ActiveHolding -.->|Daily Check| Exits{"Exit Evaluation"}
        Exits -->|Daily Close < 50-day EMA (gated by trail_requires_profit_pct)| ExitTrail["Dynamic 50-EMA Breakdown -> SELL CNC"]
        Exits -->|Price <= Entry - 8%| ExitSL["Initial Hard Stop-Loss (-8%) -> SELL CNC"]
        Exits -->|Price >= Entry + 15%| TrailBreakeven["Target 1 Hit (+15%) -> Move SL to Breakeven & Modify GTT"]
        Exits -->|Price >= Entry + 25%| ExitTP["Target 2 Runner Profit (+25%) -> SELL CNC"]
        Exits -->|Critical Regulatory Red Flag (VALID feed only)| EmergencyExit["Emergency Regulatory Exit -> SELL CNC"]
        Exits -.->|Feed Failure (status: FAILED)| HoldSafe["Protect Holding: Keep Position & Alert, Retry Next Cycle"]
        ExitTrail & ExitSL & ExitTP & EmergencyExit --> CancelGTT["Delete Exchange GTT Stop-Loss Order"]
        CancelGTT --> SettleFees["Deduct Statutory Taxes & DP Fees (₹15.93/sell)"]
        SettleFees --> Ledger["Record to data/swing_trades_{mode}.json & Release Budget"]
    end
```

---

## 6. Modular Architecture: Common Modules & Domain Engines

```mermaid
graph TD
    subgraph CommonCore ["src.common (Shared Foundation Layer)"]
        Auth["auth.py (Kite OAuth, Local Callback, Telegram /login & Token Cache)"]
        Config["config.py (config.toml Parser & stocks.md)"]
        DataLoader["data_loader.py (Exchange Candle Loader)"]
        Indicators["indicators.py (ADX, ATR, VWAP, RVol, Fees)"]
        MarketRegime["market_regime.py (NIFTY 50 & VIX Governor)"]
        Events["events.py (Macro Risk Calendar & Expiry Cache)"]
        PreTrade["pre_trade.py (PreTradeValidator & OrderIntent)"]
        OrderManager["order_manager.py (Kite Order Gateway)"]
        News["news/ (Google News RSS & NSE Disclosures)"]
        Alerts["alerts/ (Telegram Bot, Persistent /kill & /resume, Live /portfolio, /log [n])"]
    end

    subgraph IntradayDomain ["src.intraday (Intraday MIS Engine)"]
        IAgent["agent.py (IntradayTradingAgent)"]
        IStrategies["strategies.py (SuperTrend + EMA + RSI Ensemble)"]
        IRisk["risk_manager.py (2X MIS Margin, Kill-Switch, 3 Slots)"]
        IBacktest["backtester.py (Intraday Backtester)"]
        
        Auth & Config & DataLoader & Indicators & MarketRegime & Events & PreTrade & OrderManager & News & Alerts --> IAgent
        IStrategies & IRisk --> IAgent
    end

    subgraph SwingDomain ["src.swing (Swing CNC Delivery Engine)"]
        SEngine["swing_engine.py (SwingTradingEngine + kite-cli Batch Quote & Spread/UC Gate)"]
        SPortfolio["portfolio_manager.py (Segregated CNC Capital Budget)"]
        SLiquid["liquid_cash.py (PAPER-only LIQUIDCASE Idle-Cash Sweep, 80% T+0 / 20% T+1)"]
        SBacktest["backtester.py & run_backtest.py (3y Lookback, Breakeven Buffer, LIQUIDCASE Yield, Honest Sample Gate)"]
        
        Auth & Config & DataLoader & Indicators & OrderManager & News & Alerts --> SEngine
        SPortfolio & SLiquid & SBacktest --> SEngine
    end

    subgraph EntryPoints ["User Runners & Entry Points"]
        TradeCLI["trade.py (Unified Human-Friendly CLI)"]
        MainRunner["main.py (Advanced Script Runner)"]
        
        IAgent --> TradeCLI & MainRunner
        SEngine --> TradeCLI
    end

    subgraph TestIsolation ["5. Test Isolation & Data Preservation Layer"]
        TestRunner["Unittest Test Suite Discovery"] --> IsolationHook["tests/_isolation.py (Wraps Test Execution in TemporaryDirectory)"]
        IsolationHook --> PatchData["Patches DATA_DIR across All src/ Modules"]
        PatchData --> RunIsolated["Execute Test in Ephemeral Sandboxed Folder"]
        RunIsolated --> DataGuard["tests/test_zz_data_unchanged.py (Verifies Real data/ Completely Untouched)"]
    end
```


