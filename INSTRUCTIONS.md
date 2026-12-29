# 📘 Zerodha Trading Agent — Complete User Guide

All agent settings, risk caps, and execution parameters are configured in **[config.toml](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/config.toml)**. You never have to pass complex runtime arguments.

---

## 🚀 Quick Command Reference

Run any of these simple, human-friendly commands:

```powershell
cd C:\Users\sauku\VSCode\zerodha-trading-agent

# ⭐ PRIMARY COMMANDS: Multi-Day Swing Momentum (CNC Delivery | 20% Flat STCG Tax)
# 1. Watchlist Scan (Stage 2 Breakouts on Daily Candles — Default Action)
python trade.py
python trade.py scan

# 2. Start Autonomous Continuous Swing Loop (Monitors stops, enters new breakouts, auto-sleeps off-hours)
python trade.py live
python trade.py run  # Alias for live

# 3. Execute Single Swing Cycle & Exit (Useful for cron jobs or scheduled tasks)
python trade.py cycle

# 4. Instant Off-Hours / Weekend Test Cycle
python trade.py test

# 5. View Open Swing Holdings & 50-EMA Trailing Stops
python trade.py portfolio

# 6. View Closed Swing Trade History & Net Realized PnL
python trade.py history

# 7. Run Shared-Capital Walk-Forward Swing Portfolio Backtest across Stocks (3y default, honest gating)
python trade.py backtest
python trade.py backtest AXISBANK  # Single-stock isolated swing backtest (3y default, refuses < 230 bars)
python trade.py backtest ALL 5y   # Custom historical lookback period

# ⚡ SECONDARY COMMANDS: Intraday Scalper (MIS | 15m Timeframe | Max 1 Trade / Day)
# 6. Intraday Watchlist Scan (15m Ensemble Consensus + ADX + RVol + News)
python trade.py intraday scan

# 7. Start Automated Intraday Live Market Loop (9:15 AM - 3:30 PM IST)
python trade.py intraday live

# 8. Instant Intraday Test Cycle (Evaluates strategies and simulates paper trades anytime)
python trade.py intraday test

# 9. View 7-Day Intraday Performance Report & Trade Ledger (Net of all Indian taxes)
python trade.py intraday report

# 10. Run Historical Walk-Forward Portfolio Backtest (Shared Capital across 32 Stocks)
python trade.py intraday backtest

# 🌐 SHARED UTILITY & ANALYSIS COMMANDS
# 11. Authenticate or Refresh Daily Zerodha Session (Terminal or Telegram /login)
python trade.py login

# 12. Check Zerodha Account Cash, Margins & Demat Stock Holdings
python trade.py account

# 11. Check Indian Market News & Watchlist Sentiment
python trade.py news

# 12. Check Live NSE Regulatory Disclosures & Red-Flag Governance Issues
python trade.py disclosures
python trade.py disclosures INFY

# 13. Check Telegram Bot Connectivity & Send Test Message
python trade.py alert
```

---

## 🛠️ Master Configuration File: `config.toml`

Edit **[config.toml](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/config.toml)** to adjust your risk appetite and execution rules:

```toml
[trading]
# "PAPER" (virtual simulation with exact fee deduction) or "LIVE" (real Zerodha Kite orders)
mode = "PAPER"

# Market data source: "kite_cli" (free Zerodha CLI quotes & candles), "zerodha" (paid Kite API), or "yfinance"
data_source = "kite_cli"
# Swing idle-cash & breakeven controls under [swing]:
#   breakeven_trigger_pct = 0.04   (+4.0% peak locks breakeven stop)
#   breakeven_buffer_pct = 0.0     (0.0% buffer; proven +₹15,546 / PF 1.76)
#   time_stop_mode = "fixed"       (default proven +₹22.8k/PF 1.74 OOS; opt-in "dynamic" uses daily health review)
#   review_exit_score_threshold = 60.0  (0-100 score; exit after review_exit_confirm_days = 2 weak bars)
#   enable_liquid_cash_sweep = true (PAPER & LIVE parity LIQUIDCASE sweep via OrderManager; 80% T+0 / 20% T+1)
# Deploy to OCI VM over Tailscale SSH: python scripts/deploy_vm.py
# Telegram login: /login (API OAuth) and /logincli (auto-fills Vault password; reply with bare OTP)

# Strategy Engine: "ensemble" (SuperTrend + EMA + RSI consensus)
strategy = "ensemble"

# Timeframe for intraday candles
candle_interval = "15m"
lookback_period = "1mo"
poll_interval_sec = 60   # fixed-rate cadence from cycle start (no drift); intraday also wakes ~5s after each bar close
incremental_fetch_enabled = true  # tail-only candle fetch with overlap cross-check (falls back to full fetch)
align_to_bar_close = true         # intraday wake-up ~5s after each bar close (anchored at 09:15 IST)
reuse_fresh_daily_cache = true    # skip remote 1d fetches when cache covers latest completed NSE session

# Dual-Filter News Gate: blocks technical buys if news is bearish
use_news_filter = true

[risk]
# Dynamic Portfolio Margin Allocation: reads live net margin from Zerodha
use_live_portfolio_margin = true
margin_utilization_pct = 0.90   # 90% deployment buffer

# 2X MIS Leverage Multiplier: deploys 2x buying power across concentrated slots
mis_leverage_multiplier = 2.0

# Capital concentrated into 1 slot to slash Zerodha flat brokerage drag and enforce highest conviction setup
max_open_positions = 1
max_daily_trades = 1  # Intraday MIS trades limit (Swing CNC is governed by swing.max_positions = 2)

# Minimum Composite Conviction Hurdle (0 to 100): only A+ setups execute
min_conviction_score = 75.0

# Hard Kill-Switch: halts all trading if cumulative day net loss hits this INR amount
max_daily_loss = 2000.0

# Maximum risk allowed on any single trade in INR
max_risk_per_trade = 1000.0

# Dynamic Trailing Stop-Loss: locks open gains as price expands
trailing_stop_loss = true
trailing_trigger_pct = 0.015   # Activates once position reaches +1.5% profit

[institutional]
# Institutional VWAP Filter: only buys above intraday VWAP
use_vwap_filter = true

# Trend Strength Gate: only buys if ADX(14) >= 22.0 (filters sideways chop)
use_adx_filter = true
adx_threshold = 22.0

# Institutional Volume Confirmation: candle volume must exceed 1.25x 20-period Volume SMA
use_volume_filter = true
volume_multiplier = 1.25

# Macro Index Regime: halts buying if NIFTY 50 (^NSEI) is in an intraday downtrend
use_market_regime = true
benchmark_index = "^NSEI"

# Closed-Candle Integrity: evaluates signals on iloc[-2] to prevent mid-bar repainting
use_closed_candles = true

# Intraday Trading Time Windows & Midday Blackout (IST):
use_time_window_filter = true
entry_start_time = "09:45"
entry_end_time = "14:15"
use_midday_blackout = true
midday_blackout_start = "11:30"
midday_blackout_end = "13:15"

[alerts]
telegram_enabled = true
telegram_login_enabled = true
telegram_login_timeout_sec = 300
premarket_auth_reminder = true
premarket_auth_reminder_time = "08:00"

[watchlist]
source_file = "stocks.md"

[swing]
enabled = true
capital_budget = 100000.0         # Dedicated swing capital in INR
max_positions = 2                  # Maximum concurrent swing positions (₹50,000 base / slot)
max_allocation_per_stock = 0.50    # Max 50% capital to any single stock
compound_sizing = true             # Compound slot_cap & risk budget with realized portfolio equity
max_portfolio_risk_pct = 0.08      # Aggregate portfolio open risk cap (8% of effective equity)
max_daily_loss = 3000.0            # Daily loss kill-switch threshold for swing trading
strategy_type = "STAGE2_BREAKOUT"
regime_mode = "HYBRID_VOL_SMA200"  # Hybrid volatility + 200-SMA macro regime gate
regime_vol_threshold_pct = 18.0    # Calm 20d realized vol ceiling for sub-200SMA EMA50 recoveries
regime_high_vol_cap_pct = 22.0     # Above 200-SMA vol cap before scaling down via weak_size_mult
regime_weak_size_mult = 0.50       # Size multiplier in cautious / hybrid recovery regimes
stop_loss_pct = 0.06               # Initial stop-loss: 6% below buy price
trail_ema_period = 50              # Dynamic trailing stop: daily close < 50-EMA
trail_requires_profit_pct = 0.04   # Minimum profit hurdle (+4.0%) before 50-day EMA trailing exit activates
take_profit_target_1 = 0.094       # +9.4% First profit target (50% scale-out & breakeven lock)
take_profit_target_2 = 0.16        # +16.0% Runner target
```

---

## 🛡️ Idempotent Execution & Pre-Trade Safety Gateway

All order calls in LIVE mode strictly enforce institutional safety:
* **Deterministic sha1 Client Tags**: Every order tag is generated as `"AGY" + sha1(f"{IST date}|{symbol}|{side}|{product}|{idempotency_key}").hexdigest()[:14].upper()` (fits Zerodha's 20-character alphanumeric limit).
* **Pre-Dispatch Duplicate Check**: Queries `kite.orders()` before dispatch; adopts existing orders without placing duplicates.
* **Timeout Recovery**: Catches network disruptions, waits 1s, and re-queries orders by tag to adopt exchange-accepted orders.
* **Pending Reconcile Locks**: If an order status is unconfirmed (`unknown`), the symbol is locked against re-entry until `reconcile_with_broker()` synchronizes ground-truth exchange positions.
* **Complete Test Suite Isolation**: All unit tests are governed by `tests/_isolation.py`, automatically executing in ephemeral temporary directories that patch all `DATA_DIR` endpoints across the codebase. Test runs are strictly prohibited from touching, modifying, or creating files in the real `data/` folder, guaranteed by the final verification test `tests/test_zz_data_unchanged.py`.
* **Durable Kite GTT Stop-Loss Protection & Gap Defense**: LIVE CNC delivery orders automatically register an exchange GTT stop-loss valid across trading sessions with a 4% limit execution buffer (`swing.gtt_limit_buffer_pct = 0.04`) to absorb overnight gap-downs (MIS stops maintain 0.3%). If a stock gaps down at open, `manage_open_positions` verifies broker net quantity to prevent double-selling if the GTT already executed, immediately executes a MARKET SELL if shares remain, and deletes the GTT. The stop is modified to breakeven when Target 1 (+15%) is hit, deleted on position exit, and tracked in an atomic agent registry (`data/gtt_registry_{mode}.json`). In `run_cycle`, reconciliation only manages registered GTTs (re-arming missing stops, deleting orphan agent GTTs, and verifying broker holdings before acting on inactive stops). Foreign manual GTTs on the account are strictly protected and never touched. The engine constructor is strictly side-effect free.
* **Real Fill Recording & Paper Slippage**: Position records capture actual broker fill prices and quantities (`order_res["price"]`, `order_res["quantity"]`), recomputing stops and targets from the true fill price. PAPER and TEST modes apply tick-snapped slippage (`config.PAPER_SLIPPAGE_PCT`) to entries and exits. Partial fills and partial exits update holdings, trade history, and GTTs appropriately.
* **Order Accounting & Rate Limiting**: `orders_today_count` tracks all order operations (places, cancels, modifies), strictly conforming to Kite's 10 requests/second and 200 requests/minute rate limits.
* **Statutory Delivery Fees & DP Charges**: Accurately computes delivery equity costs with ₹13.50 + 18% GST (₹15.93) DP charges on sale, and 18% GST on (brokerage + exchange charges + SEBI turnover fees).

---

## 📈 Stock Watchlist (`stocks.md`)

The active watchlist is defined in [stocks.md](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/stocks.md). It is filtered to **33 liquid stocks** (share prices $\le ₹2,500$ + all stocks held in your Zerodha portfolio):

* **Automobiles & Auto Ancillaries**: `HEROMOTOCO`*, `M&M`*, `BHARATFORG`, `SUNDRMFAST`*, `KPITTECH`*, `TMCV`, `TMPV`, `MOTHERSON`*
* **Information Technology (IT)**: `TATAELXSI`*, `TCS`, `INFY`, `WIPRO`*
* **Banking & Financial Services (BFSI)**: `ICICIBANK`, `AXISBANK`, `SBIN`*, `HDFCBANK`, `JSFB`*
* **Power, Utilities & Energy**: `RELIANCE`, `TATAPOWER`, `NTPC`, `POWERGRID`*, `ONGC`, `IOC`*
* **FMCG & Consumer Goods**: `HINDUNILVR`, `ITC`
* **Metals & Mining**: `JSWSTEEL`, `HINDALCO`, `TATASTEEL`
* **Telecom & Infrastructure**: `BHARTIARTL`, `TATACOMM`, `JPL`, `INDUSTOWER`, `HFCL`

*\* Stocks currently held in your Zerodha portfolio.*

---

## 🐍 Dedicated Virtual Environment (`.venv`)

Activate the dedicated Python environment before running commands:

* **PowerShell**: `.\.venv\Scripts\Activate.ps1`
* **Command Prompt**: `.\.venv\Scripts\activate.bat`
* **Git Bash**: `source .venv/Scripts/activate`

Once activated, run `python trade.py <command>`.

---

## 🔐 Automated Login & Daily Session Flow (Local Callback + Terminal + Telegram `/login`)

1. On your first morning run (or via `python trade.py login`), the agent:
   - Starts an ephemeral local HTTP redirect listener on `REDIRECT_URL` (default `http://127.0.0.1:80`),
   - Opens your default browser to the Zerodha Kite Connect login page, **and**
   - When Telegram is enabled (`telegram_login_enabled = true`), dispatches the clickable login URL to your authorized Telegram chat.
2. Complete your Zerodha login and 2FA on desktop or mobile.
3. Your browser will redirect to `http://127.0.0.1/?action=login&status=success&request_token=XXXXX`.
4. **Automatic OAuth capture (Local or Remote over Tailscale Serve)**:
   - On your local machine (`REDIRECT_URL=http://127.0.0.1[:port]`), the callback server intercepts `request_token` automatically.
   - On a cloud VM behind **Tailscale Serve** (`REDIRECT_URL=https://<node>.<tailnet>.ts.net`, `CALLBACK_BIND_HOST=127.0.0.1`, `CALLBACK_BIND_PORT=8765`), both `get_kite_client()` and `TelegramAuthController` (on `/login`, `08:00` IST reminder, or `TokenException`) open the temporary listener so tapping the Telegram link on your phone or laptop captures `request_token` automatically with **zero copy-pasting**.
5. **Remote / Mobile / Headless fallback**: Paste the redirected URL (or `request_token`) into **either** the terminal prompt **or** Telegram as `/login <redirected_url_or_token>` (whichever arrives first wins). Standalone pasted redirect URLs (`http://...request_token=...`) are also accepted, while unrecognized slash commands or messages (e.g., `/logon ...`) are strictly rejected with an error reply listing supported commands. The agent extracts `request_token`, writes `access_token.txt` atomically, and confirms via Telegram.
6. **Pre-Market Reminder, Mid-Session Recovery & Remote Commands**: In `trade.py live` continuous mode, the agent sends a once-per-day Telegram reminder between `08:00` and `09:15` IST if today's token is missing/expired, pauses trading cycles on `TokenException` until `/login` completes (deferring the Telegram prompt until `08:00` IST if the token expires early after Zerodha's ~6:00 AM reset) without triggering the 3-strike supervisor halt, and responds to Telegram remote controls:
   - `/status` — Local strategy status, budget, open positions with live CMP & unrealized P&L, and persistent halt state.
   - `/portfolio` — **Live Zerodha account feed** (Demat holdings, equity margins, cash, and open positions) **irrespective of PAPER or LIVE mode**.
   - `/capacity` (or `/capacity <ocpus> <gb>` / `/flex`) — Queries live OCI Always Free host capacity across configured `A1.Flex` sizes (`2x12, 2x8, 1x6, 1x4`) plus `VM.Standard.E2.1.Micro` (or a specific OCPU/RAM size) right now via Instance Principal.
   - `/log` (or `/log 0` / `/log <n>`) — Sends the last `n` lines of the secret-redacted running log (`logs/agent_YYYY-MM-DD.log`; `/log` and `/log 0` default to the last **10** lines, capped at 50).
   - `/kill` (or `/stop` / `/halt`) — Stops all trading activities **persistently** (`data/trading_halt_<mode>.json`) so even `systemd` restarts stay halted while keeping `/portfolio`, `/capacity`, `/log`, `/status`, `/login`, `/resume`, and `/help` responsive. (In Intraday mode, also squares off open MIS positions and cancels pending MIS orders.)
   - `/resume` — Clears the persistent `/kill` halt lock and resumes trading cycles.
   - `/help` — Shows the full Telegram command reference (`SUPPORTED_COMMANDS_HTML`); `/login` prompts also show automatic Tailscale Serve HTTPS / localhost zero-paste instructions alongside the manual fallback.

---

## ☁️ $0 Always Free Cloud Hosting (`terraform/oci`)

To host `python trade.py live` 24/7 for free on Oracle Cloud Infrastructure (Mumbai `ap-mumbai-1`):
- Use the Terraform stack at [terraform/oci](file:///C:/Users/sauku/VSCode/zerodha-trading-agent/terraform/oci/README.md) (`python scripts/setup_oci_tfstate_backend.py --cleanup-local-state` to store encrypted/versioned remote state in a private OCI Object Storage bucket `resources-tfstate` via native `backend "oci"`, then `cd terraform/oci`, `terraform plan`, `terraform apply`).
- Enforces Always Free limits via strict variable validations (`VM.Standard.E2.1.Micro` or `VM.Standard.A1.Flex` up to 2 OCPUs / 12 GB RAM, 50–200 GB boot volume, VCN + ephemeral public IP, `DEFAULT` OCI Vault + `SOFTWARE` key + Instance Principal policy).
- Bootstraps `Asia/Kolkata` timezone, 2 GB swapfile, Python venv dependencies, early Tailscale (`tailscale serve --bg 8765`) + OCI Vault Git-token repo clone/venv builder (`sync-zerodha-repo.sh`), RAM-only OCI Vault secret loader (`run-zerodha-agent.sh`), daily Always Free Object Storage backups (`zerodha-backup.timer` + `--restore-if-missing` on rebuild), Always Free OCI Monitoring/Notifications CPU & Memory alarms + `$1`/`₹1` Monthly Budget cost guardrail (`alert_email`), capacity monitor timer (`zerodha-capacity-monitor.timer` running `scripts/monitor_oci_capacity.py` for `VM.Standard.A1.Flex` and `VM.Standard.E2.1.Micro` Telegram availability alerts), and `zerodha-agent.service` (`systemd`).
- **Push updated `.env` or Tailscale auth key to OCI Vault**:
  ```powershell
  # `.env` -> OCI Vault (`zerodha-agent-env`)
  python scripts/push_env_secret.py --dry-run
  python scripts/push_env_secret.py --restart-vm

  # Tailscale auth key -> OCI Vault (`tailscale-auth-key`, masked prompt / --stdin / --key-file)
  python scripts/push_tailscale_secret.py
  python scripts/push_tailscale_secret.py --rejoin-vm
  ```
  Both scripts read target Secret OCIDs from `terraform/oci/terraform.tfvars`, upload a new `CURRENT` version via OCI CLI without printing secret values, and optionally refresh the live VM (future VM rebuilds also fetch the latest `CURRENT` secrets on boot).

---

## 🔬 Live 1-Share Broker GTT Diagnostic Script (`scripts/verify_gtt_live.py`)

To verify Zerodha Kite Connect live GTT behavior on same-day (T+0) delivery purchases without risking capital:

```powershell
# PowerShell
$env:CONFIRM_REAL_ORDER="YES"
python scripts/verify_gtt_live.py MOTHERSON

# Bash / macOS / Linux
export CONFIRM_REAL_ORDER=YES
python scripts/verify_gtt_live.py MOTHERSON
```

### Safety Architecture:
1. **Double Safety Lock**: Strictly refuses execution unless `CONFIRM_REAL_ORDER=YES` is present in the environment AND the exact symbol name is typed at the terminal prompt.
2. **Minimal Capital & Fee Transparency**: Purchases exactly 1 share of a cheap liquid stock (`MOTHERSON` < ₹200). Displays an exact breakdown of DP charges (₹15.93 on sell), STT, exchange turnover fees, and GST before asking for confirmation.
3. **Round-Trip Test Sequence**:
   - Executes 1-share CNC BUY.
   - Registers Kite GTT stop-loss (trigger -8.0%, 4% limit buffer).
   - Verifies active status in `kite.get_gtts()`.
   - Deletes the GTT order.
   - Executes 1-share CNC SELL to return position flat.
4. **Graceful Same-Day Rejection Defense**: If the broker rejects GTT placement on unsettled T+0 holdings, `SwingTradingEngine` and `OrderManager` retry once, retain the holding with `gtt_pending` status under software stop-loss check, and retry placement on the next cycle rather than auto-flattening delivery holdings.

---

## 🔬 Live Broker SELL Verification Script (`scripts/verify_sell_live.py`)

To verify that your Zerodha Kite Connect API setup, permissions, and CDSL eDIS/DDPI status can submit an actual `SELL` order:

```powershell
# 1. Read-only preflight check (zero orders placed)
python scripts/verify_sell_live.py MOTHERSON

# 2. Safe non-filling 1-share LIMIT SELL (+8% above LTP, clamped inside upper circuit) + immediate cancel
$env:CONFIRM_REAL_ORDER="YES"
python scripts/verify_sell_live.py MOTHERSON --mode limit-cancel --product MIS

# 3. Safe CNC LIMIT SELL + cancel on an existing Demat holding (tests eDIS/DDPI without selling)
$env:CONFIRM_REAL_ORDER="YES"
python scripts/verify_sell_live.py <HELD_SYMBOL> --mode limit-cancel --product CNC

# 4. Actual 1-share CNC BUY -> SELL round-trip (returns flat)
$env:CONFIRM_REAL_ORDER="YES"
python scripts/verify_sell_live.py MOTHERSON --mode market --product CNC --round-trip
```

### Modes & Safety Architecture:
1. **`preflight` (Default)**: Read-only check verifying `profile()`, `margins()`, `holdings()` (`authorised_quantity` for eDIS/DDPI), `positions()`, `orders()`, live `quote()`, and `PreTradeValidator` `SELL` approval. Places zero orders.
2. **`limit-cancel` (Default when `CONFIRM_REAL_ORDER=YES`)**: Places a 1-share `LIMIT SELL` safely above LTP, verifies `order_history()`, and immediately cancels it via `cancel_order()`.
3. **`market`**: Places an actual 1-share `MARKET SELL` (use `--round-trip` to buy 1 share first for CNC or cover 1 share after for MIS so you return flat).
4. **Double Safety Lock**: Live order modes require both `CONFIRM_REAL_ORDER=YES` and interactive typing of the exact target symbol at the prompt.
