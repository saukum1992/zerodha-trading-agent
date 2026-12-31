# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

Rule-based (no LLM in the trading path) algorithmic trading agent for Zerodha Kite Connect on NSE cash equities.

- **Intraday engine** (`src/intraday/`): MIS orders, ensemble strategy (SuperTrend + EMA + RSI) with ADX / RVol / VWAP gates, conviction scoring, 15:15 IST square-off.
- **Swing engine** (`src/swing/`): CNC delivery orders, Stage 2 momentum breakouts, segregated capital.
- **Shared** (`src/common/`): config, auth, data loader, indicators, events (holidays, RBI/Budget, corporate actions), market regime (VIX, FII/DII), `OrderManager`, `PreTradeValidator`.
- All settings live in `config.toml`; `stocks.md` is the watchlist and sector map.

Design docs: `README.md`, `AGENT.md`, `FLOW.md`, `INSTRUCTIONS.md`.

## Commands

```bash
pip install -r requirements.txt
python -m unittest discover tests      # full test suite, must pass
python -m ruff check . && python -m ruff format .   # line length 100
python -m pyright .                    # must stay at 0 errors

python trade.py scan | test | report | portfolio | backtest <SYMBOL>
python trade.py swing scan | run | portfolio | history
python trade.py live                   # continuous loop; PAPER unless config says LIVE
```

`python trade.py test` runs in `TEST` mode and writes to isolated `*_test.json` files. It bypasses market hours, so it works on weekends.

## Safety rules (do not weaken)

This code can place real orders. Treat every change as capital-affecting.

1. **Fail closed.** If data is missing, stale, or unverifiable (quote, candles, VIX, regime, corporate actions, margin), block new entries. Never substitute a default that lets a trade through (for example, falling back to `entry_price` as the current price).
2. **Exits are always allowed.** SELL orders are reduce-only and must never be blocked by the kill-switch, order-count limit, or cooldown. The kill-switch flattens open positions first, then halts.
3. **Remove a position from state only after the broker confirms the exit.** Check `exit_result["status"]` before logging a trade or deleting a position.
4. **All BUYs go through `PreTradeValidator` via `OrderManager.place_order`.** Do not add a path that calls the broker, or writes a paper position, without it. Swing paper entries must follow the same gates as live ones.
5. **Never mix modes.** `PAPER`, `TEST` and `LIVE` each have their own state files under `data/`. `BASELINE_FIXTURE_OFFLINE` corporate-action data is forbidden in LIVE.
6. **No secrets in code.** Credentials come from `.env` (see `.env.example`). Never commit `.env` or `data/`, both are gitignored.
7. **Do not change risk limits, leverage or `TRADING_MODE` in `config.toml` unless explicitly asked.**

## Known gotchas

- `is_market_open()`, `check_daily_loss()` and `reconcile_with_broker()` return **tuples**. A tuple is always truthy in Python, so always unpack them (`ok, reason = ...`).
- Strategy output columns are lowercase: `signal`, `buy_votes`, `sell_votes`. Candle columns are `Open/High/Low/Close/Volume`. `signal_candle.get("volume")` returns 0 silently; use `"Volume"`.
- `config.toml` values are read at import time into `src/common/config.py`.
- Some symbols are traded under surveillance series (`HFCL` becomes `HFCL-BE`) and are not MIS-eligible. See `SYMBOL_ALIASES` in `src/common/data_loader.py`.
- The holiday calendar in `src/intraday/agent.py` is hand-maintained and the agent refuses to start once it expires. Update it from the NSE circular each year.
- Monthly F&O expiry weekday should be verified against the current NSE circular. Do not hardcode assumptions.

## Workflow rules

- **All runtime settings and feature toggles live in `config.toml`** (loaded via `src/common/config.py`). Do not introduce hardcoded module-level feature flags or behavior toggles in `src/` modules (e.g. `SOME_FLAG = True`); expose them in `config.toml` under the appropriate section, load them with a safe default in `src/common/config.py`, and read `config.<FLAG>` from callers (patch `config.<FLAG>` in tests).
- Keep docs in sync with code. When behavior, commands or safety checks change, update `README.md`, `INSTRUCTIONS.md`, `AGENT.md`, `FLOW.md` / `diagram.html`, the header docstring of `trade.py`, `show_help()`, and any affected function docstrings, in the same change. (Same rule as `GEMINI.md`.)
- Add or update a test in `tests/` for every safety-relevant change. Tests must not write to real `data/` files; use `TEST` mode or a temp directory.
- **Mandatory strategy backtest validation (`trade.py backtest` parity)**: Whenever adding a new trading strategy or modifying any entry/exit/risk parameter in `config.toml`, always run `python trade.py backtest` (uses `_build_swing_portfolio_backtester()` in `src/swing/run_backtest.py` and `train_ratio=0.50`) and `python trade.py backtest --wfo` (rolling walk-forward across multiple folds). Never instantiate `SwingPortfolioBacktester()` directly with class defaults or use a simplified scratch simulator to make parameter decisions. Record before/after XIRR, ROI, Profit Factor, Win Rate, Max Drawdown, and Sharpe in the PR description.
- Before committing: unit tests, ruff, and pyright all pass.
- Do not commit or push unless asked. Work on a branch, not directly on `develop`.
