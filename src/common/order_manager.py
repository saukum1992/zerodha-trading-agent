import hashlib
import json
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pytz

from src.common import config
from src.common.atomic_io import atomic_write_json, load_json_state
from src.common.auth import get_kite_client, is_token_valid
from src.common.pre_trade import OrderIntent, PreTradeValidator


# Fallback exception definitions if kiteconnect is not loaded or in mock environments
class InputException(Exception):
    pass


class OrderException(Exception):
    pass


class PermissionException(Exception):
    pass


try:
    import sys

    if "kiteconnect.exceptions" in sys.modules:
        _ke = sys.modules["kiteconnect.exceptions"]
        InputException = getattr(_ke, "InputException", InputException)
        OrderException = getattr(_ke, "OrderException", OrderException)
        PermissionException = getattr(_ke, "PermissionException", PermissionException)
except Exception:
    pass

IST = pytz.timezone("Asia/Kolkata")

_QUOTE_LOCK = threading.Lock()
_LAST_QUOTE_TIME: float = 0.0

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def snap_to_tick(price: float, tick_size: float = 0.05) -> float:
    """Snaps price to the instrument's exchange tick size (defaults to ₹0.05)."""
    if not price or price <= 0:
        return 0.0
    step = tick_size if tick_size and tick_size > 0 else 0.05
    return round(round(price / step) * step, 2)


def get_instrument_tick_size(
    kite: Any,
    symbol: str,
    exchange: str = "NSE",
    tick_cache: dict[str, float] | None = None,
    default_tick: float = 0.05,
) -> float:
    """
    Resolves the exchange tick size for a trading symbol from Kite instruments master.
    Optionally populates/reads tick_cache; falls back to default_tick when unavailable.
    """
    from src.common.data_loader import SYMBOL_ALIASES

    clean_sym = symbol.upper().strip()
    trading_symbol = SYMBOL_ALIASES.get(clean_sym, clean_sym)
    cache = tick_cache if tick_cache is not None else {}

    if trading_symbol in cache:
        return cache[trading_symbol]
    if clean_sym in cache:
        return cache[clean_sym]

    if kite is not None and not cache and callable(getattr(kite, "instruments", None)):
        try:
            instruments = kite.instruments(exchange.upper())
            if isinstance(instruments, list):
                for item in instruments:
                    if not isinstance(item, dict):
                        continue
                    tsym = str(item.get("tradingsymbol", "")).upper().strip()
                    raw_tick = item.get("tick_size")
                    if tsym and isinstance(raw_tick, (int, float)) and float(raw_tick) > 0:
                        cache[tsym] = float(raw_tick)
        except Exception:
            pass

    return cache.get(trading_symbol) or cache.get(clean_sym) or default_tick


class OrderManager:
    """
    Unified Order Management System supporting both PAPER and LIVE execution.
    Complies with NSE Cash Equity regulations (SL-Limit, ₹0.05 tick snapping, order polling,
    broker state reconciliation, idempotent client order tags, and post-exit cooldowns).
    """

    def __init__(
        self,
        mode: str = config.TRADING_MODE,
        kite_client: Any = None,
        risk_manager: Any = None,
    ):
        self.mode = mode.upper()
        if kite_client is not None:
            self.kite = kite_client
        elif self.mode == "LIVE":
            self.kite = get_kite_client()
        elif is_token_valid(config.TOKEN_FILE_PATH):
            try:
                self.kite = get_kite_client()
            except Exception:
                self.kite = None
        else:
            self.kite = None
        if risk_manager is not None:
            self.risk_manager = risk_manager
        else:
            try:
                from src.intraday.risk_manager import RiskManager

                self.risk_manager = RiskManager(mode=self.mode)
            except Exception:
                self.risk_manager = None
        self.orders_log_file = DATA_DIR / f"orders_{self.mode.lower()}.json"
        self.positions_log_file = DATA_DIR / f"active_positions_{self.mode.lower()}.json"
        from src.common.gtt_registry import GTTRegistry

        self.gtt_registry = GTTRegistry(mode=self.mode)
        self._tick_size_cache: dict[str, float] = {}
        self._tick_cache_loaded: bool = False
        self._load_orders()

        # Operational Execution Guardrails
        self.max_daily_orders = 30
        self.max_daily_trades = config.MAX_DAILY_TRADES
        self.max_open_positions = config.MAX_OPEN_POSITIONS
        self.orders_today_count = 0
        self.trades_today_count = 0  # Intraday MIS trades count today
        self.cnc_trades_today_count = 0  # Swing CNC trades count today
        self.orders_today_date = datetime.now(IST).date()
        self.cooldown_tracker: dict[str, datetime] = {}
        self.cooldown_duration_minutes = 30
        self.pending_reconcile_symbols: set[str] = set()

        # Restore persisted state from RiskManager
        if self.risk_manager is not None:
            self.orders_today_count = getattr(self.risk_manager, "orders_today_count", 0)
            persisted_cd = getattr(self.risk_manager, "cooldown_tracker", {})
            for sym, iso_str in persisted_cd.items():
                try:
                    self.cooldown_tracker[sym] = datetime.fromisoformat(iso_str)
                except Exception:
                    pass

        self.pre_trade_validator = PreTradeValidator(
            mode=self.mode, kite_client=self.kite, risk_manager=self.risk_manager
        )

    _ORDER_CALL_LOCK = threading.Lock()
    _order_call_timestamps: list[float] = []

    def _record_order_call(self) -> None:
        """
        Records an order API call (place, modify, cancel) in orders_today_count
        and enforces Kite's per-second (10/s) and per-minute (200/min) order rate limits.
        """
        now_date = datetime.now(IST).date()
        if now_date > self.orders_today_date:
            self.orders_today_count = 0
            self.orders_today_date = now_date

        with OrderManager._ORDER_CALL_LOCK:
            now = time.time()
            OrderManager._order_call_timestamps = [
                t for t in OrderManager._order_call_timestamps if now - t < 60.0
            ]

            recent_1s = [t for t in OrderManager._order_call_timestamps if now - t < 1.0]
            if len(recent_1s) >= 10:
                oldest_1s = recent_1s[0]
                sleep_sec = max(0.05, 1.05 - (now - oldest_1s))
                time.sleep(sleep_sec)
                now = time.time()
                OrderManager._order_call_timestamps = [
                    t for t in OrderManager._order_call_timestamps if now - t < 60.0
                ]

            if len(OrderManager._order_call_timestamps) >= 200:
                oldest_60s = OrderManager._order_call_timestamps[0]
                sleep_sec = max(0.1, 60.05 - (now - oldest_60s))
                time.sleep(sleep_sec)
                now = time.time()

            OrderManager._order_call_timestamps.append(now)
            self.orders_today_count += 1
            if self.risk_manager is not None:
                self.risk_manager.orders_today_count = self.orders_today_count
                self.risk_manager._save_daily_state()

    def get_tick_size(self, symbol: str, exchange: str = "NSE") -> float:
        """Returns the broker-reported tick size for symbol in LIVE mode, else ₹0.05."""
        if self.mode != "LIVE" or not self.kite:
            return 0.05
        if not self._tick_cache_loaded:
            self._tick_cache_loaded = True
            return get_instrument_tick_size(
                self.kite,
                symbol=symbol,
                exchange=exchange,
                tick_cache=self._tick_size_cache,
                default_tick=0.05,
            )
        from src.common.data_loader import SYMBOL_ALIASES

        clean_sym = symbol.upper().strip()
        trading_symbol = SYMBOL_ALIASES.get(clean_sym, clean_sym)
        return (
            self._tick_size_cache.get(trading_symbol)
            or self._tick_size_cache.get(clean_sym)
            or 0.05
        )

    def is_pending_reconcile(self, symbol: str) -> bool:
        """Returns True if symbol has an unresolved order state pending broker reconciliation."""
        return symbol.upper().strip() in self.pending_reconcile_symbols

    def is_in_cooldown(self, symbol: str) -> tuple[bool, str]:
        """Checks if a symbol is in post-exit cooldown to prevent immediate re-entry whipsaws."""
        clean_sym = symbol.upper().strip()
        last_exit = self.cooldown_tracker.get(clean_sym)
        if last_exit:
            elapsed = (datetime.now() - last_exit).total_seconds() / 60.0
            if elapsed < self.cooldown_duration_minutes:
                remaining = int(self.cooldown_duration_minutes - elapsed)
                return True, f"In post-exit cooldown ({remaining}m remaining)"
        return False, "Not in cooldown"

    def set_cooldown(self, symbol: str):
        """Sets post-exit cooldown timestamp and persists to disk."""
        now_dt = datetime.now()
        self.cooldown_tracker[symbol.upper().strip()] = now_dt
        if self.risk_manager is not None:
            self.risk_manager.cooldown_tracker = {
                sym: dt.isoformat() for sym, dt in self.cooldown_tracker.items()
            }
            self.risk_manager._save_daily_state()

    def reconcile_with_broker(
        self, active_positions: dict[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """
        Reconciles local active_positions dictionary against Zerodha Kite's live net positions.
        The broker's order/position state is the ground truth (broker wins!).
        Returns (reconciled_positions, closed_detected_list).
        """
        if self.mode != "LIVE" or not self.kite:
            return active_positions, []

        try:
            broker_positions = self.kite.positions().get("net", [])
            live_net_map = {
                pos["tradingsymbol"]: pos
                for pos in broker_positions
                if pos.get("product") == "MIS" and pos.get("quantity", 0) > 0  # Long-only agent
            }

            reconciled = dict(active_positions)
            closed_detected = []
            from src.common.data_loader import SYMBOL_ALIASES

            # 1. If local state tracks a position that Zerodha shows closed (qty == 0), extract exit fill
            for symbol in list(reconciled.keys()):
                tsym = SYMBOL_ALIASES.get(symbol, symbol)
                if tsym not in live_net_map and symbol not in live_net_map:
                    print(
                        f"⚠️ [Broker Reconciliation] Local position {symbol} was closed on Zerodha (Exchange SL or external fill). Syncing state."
                    )
                    closed_info = dict(reconciled[symbol])
                    exit_price = closed_info.get("stop_loss", closed_info.get("entry_price", 0.0))
                    sl_id = closed_info.get("sl_order_id")
                    if sl_id:
                        try:
                            hist = self.kite.order_history(sl_id)
                            if hist and hist[-1].get("status") == "COMPLETE":
                                exit_price = float(hist[-1].get("average_price", exit_price))
                        except Exception:
                            pass
                    closed_info["exit_price"] = exit_price
                    closed_info["exit_reason"] = "Exchange Stop-Loss / Broker Square-Off"
                    closed_detected.append(closed_info)
                    del reconciled[symbol]

            # 2. If Zerodha has an open MIS position that local state missed (manual trade or crash recovery):
            for tsym, b_pos in live_net_map.items():
                qty = b_pos.get("quantity", 0)
                if qty <= 0:
                    print(
                        f"🚨 [UNMANAGED SHORT DETECTED] Broker reports non-positive quantity ({qty}) for {tsym}. Ignoring."
                    )
                    continue

                buy_price = float(b_pos.get("average_price", 0.0))
                clean_sym = tsym.replace("-BE", "").replace("-BZ", "").replace("-SM", "")
                if clean_sym not in reconciled and tsym not in reconciled:
                    print(
                        f"⚠️ [Broker Reconciliation] Detected unmanaged open position on Zerodha: {tsym} ({qty} shares @ ₹{buy_price:,.2f}). Importing to active positions."
                    )
                    reconciled[clean_sym] = {
                        "symbol": clean_sym,
                        "entry_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "entry_price": buy_price,
                        "quantity": qty,
                        "stop_loss": round(buy_price * 0.985, 2),
                        "target": round(buy_price * 1.03, 2),
                        "peak_price": buy_price,
                        "sector": "General",
                        "order_id": None,
                        "sl_order_id": None,
                    }

            # 3. Resolve pending reconcile symbols once broker order/position truth is fetched
            if self.pending_reconcile_symbols:
                try:
                    broker_orders = self.kite.orders() or []
                    open_symbols = {
                        str(o.get("tradingsymbol", ""))
                        .replace("-BE", "")
                        .replace("-BZ", "")
                        .replace("-SM", "")
                        .upper()
                        for o in broker_orders
                        if o.get("status") in ("OPEN", "TRIGGER PENDING", "UPDATE PENDING")
                    }
                    self.pending_reconcile_symbols = {
                        s for s in self.pending_reconcile_symbols if s in open_symbols
                    }
                except Exception:
                    self.pending_reconcile_symbols -= set(reconciled.keys())

            return reconciled, closed_detected
        except Exception as e:
            print(f"[Warning] Broker reconciliation failed: {e}")
            return active_positions, []

    def _load_orders(self):
        # Missing file -> fresh book. Corrupt file raises StateFileCorruptError (fail closed):
        # the order book backs idempotency and order-count limits, so never silently reset it.
        self.orders = load_json_state(
            self.orders_log_file, expected_type=list, default_factory=list
        )

    def _save_orders(self):
        try:
            atomic_write_json(self.orders_log_file, self.orders)
        except Exception as e:
            print(f"[Warning] Failed to save order book: {e}")

    def get_available_margin(self) -> float:
        """
        Fetches current verified available live equity margin from Zerodha Kite API.
        Returns 0.0 on network/auth failure in LIVE mode (failing closed).
        In PAPER/TEST mode, returns 999999.0 virtual margin buffer.
        """
        if self.mode != "LIVE" or not self.kite:
            return 999999.0
        try:
            margins = self.kite.margins(segment="equity")
            net_m = float(margins.get("net", 0.0))
            live_bal = float(margins.get("available", {}).get("live_balance", 0.0))
            return net_m if net_m > 0 else live_bal
        except Exception as e:
            print(f"[Warning] Failed to fetch live equity margins from Zerodha: {e}")
            return 0.0

    def _get_yfinance_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """
        Fetches latest prices via yfinance when DATA_SOURCE is 'yfinance'.
        Returns the same augmented dict shape as Zerodha kite.quote()
        (keyed by both 'NSE:<SYM>' and '<SYM>').
        """
        if not symbols:
            return {}

        try:
            import yfinance as yf
        except Exception as e:
            print(f"⚠️ [QUOTE ERROR] yfinance unavailable for {symbols}: {e}")
            return {}

        augmented: dict[str, dict[str, Any]] = {}
        for raw_sym in symbols:
            s = raw_sym.strip().upper()
            if not s:
                continue
            exchange, base = s.split(":", 1) if ":" in s else ("NSE", s)
            yf_ticker = (
                f"{base}.BO"
                if exchange == "BSE"
                else (base if base.endswith(".NS") or base.endswith(".BO") else f"{base}.NS")
            )
            price = 0.0
            try:
                ticker = yf.Ticker(yf_ticker)
                fast_info = getattr(ticker, "fast_info", None)
                if fast_info is not None:
                    last = (
                        fast_info.get("last_price")
                        if hasattr(fast_info, "get")
                        else getattr(fast_info, "last_price", None)
                    )
                    if isinstance(last, (int, float)) and last > 0:
                        price = float(last)
                if price <= 0:
                    hist = ticker.history(period="1d")
                    if hist is not None and not hist.empty and "Close" in hist.columns:
                        close_val = float(hist["Close"].iloc[-1])
                        if close_val > 0:
                            price = close_val
            except Exception as e:
                print(f"⚠️ [QUOTE ERROR] Failed to fetch yfinance quote for {yf_ticker}: {e}")
                continue

            if price > 0:
                payload: dict[str, Any] = {"last_price": round(price, 2)}
                augmented[f"{exchange}:{base}"] = payload
                augmented[base] = payload

        return augmented

    def _get_kite_cli_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """
        Fetches batched live quotes via ``kite-cli`` when DATA_SOURCE is 'kite_cli'.
        Returns the same augmented dict shape as Zerodha kite.quote().
        """
        try:
            from src.common.kite_cli_client import fetch_quotes

            return fetch_quotes(symbols)
        except Exception as e:
            print(f"⚠️ [QUOTE ERROR] kite-cli quote failed for {symbols}: {e}")
            return {}

    def get_quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """
        Thread-safe, batched quote provider respecting config.DATA_SOURCE.
        Uses ``yfinance`` when DATA_SOURCE == 'yfinance', ``kite-cli`` when
        DATA_SOURCE == 'kite_cli', otherwise rate-throttled Zerodha Kite quote API (1 req/sec).
        """
        global _LAST_QUOTE_TIME
        if not symbols:
            return {}

        data_src = getattr(config, "DATA_SOURCE", "zerodha").lower()
        if data_src == "yfinance":
            return self._get_yfinance_quotes(symbols)
        if data_src == "kite_cli":
            return self._get_kite_cli_quotes(symbols)

        if self.kite is None:
            return {}

        with _QUOTE_LOCK:
            now = time.time()
            elapsed = now - _LAST_QUOTE_TIME
            if elapsed < 1.05:
                time.sleep(1.05 - elapsed)
            _LAST_QUOTE_TIME = time.time()

            try:
                batch = [s if ":" in s else f"NSE:{s}" for s in symbols]
                res = self.kite.quote(batch)
                if isinstance(res, dict):
                    augmented = dict(res)
                    for k, v in list(res.items()):
                        if ":" in k:
                            stripped = k.split(":", 1)[1]
                            if stripped not in augmented and isinstance(v, dict):
                                augmented[stripped] = v
                    return augmented
                return {}
            except Exception as e:
                print(f"⚠️ [QUOTE ERROR] Failed to fetch quotes for {symbols}: {e}")
                return {}

    def place_order(
        self,
        symbol: str,
        transaction_type: str,  # BUY or SELL
        quantity: int,
        order_type: str = "MARKET",  # MARKET or LIMIT
        price: float | None = None,
        product: str = "MIS",  # MIS (intraday) or CNC (delivery)
        exchange: str = "NSE",
        stop_loss_price: float | None = None,
        target_price: float | None = None,
        sector: str | None = None,
        conviction_score: float = 0.0,
        reason: str = "",
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        """
        Places order in either PAPER mode (simulation) or LIVE mode (Zerodha Kite).
        Enforces strict tick snapping, price validation, and exchange SL-Limit placement.
        Mandatorily routes through PreTradeValidator so no caller can bypass compliance rules.
        """
        # Resolve any symbol aliases and surveillance series (e.g. HFCL -> HFCL-BE, TATAMOTORS -> TMPV)
        from src.common.data_loader import SYMBOL_ALIASES, get_instrument_token_map

        clean_sym = symbol.upper().strip()
        trading_symbol = SYMBOL_ALIASES.get(clean_sym, clean_sym)
        if "-" not in trading_symbol:
            tm = get_instrument_token_map()
            for suffix in ("-BE", "-BZ", "-SM"):
                if f"{trading_symbol}{suffix}" in tm:
                    trading_symbol = f"{trading_symbol}{suffix}"
                    break

        # Fetch current available live equity margin for risk checks
        available_margin = self.get_available_margin()

        # Estimate execution price if MARKET
        exec_price = price
        if not exec_price or exec_price <= 0:
            try:
                quote = self.get_quotes([f"{exchange}:{trading_symbol}"])
                exec_price = float(
                    quote.get(f"{exchange}:{trading_symbol}", {}).get("last_price", 0.0)
                )
            except Exception:
                exec_price = 0.0

        # Blocker #3 Fix: strictly reject if no valid price can be determined (no 100.0 fallback!)
        if not exec_price or exec_price <= 0:
            msg = f"Order rejected: Unable to determine valid market price for {symbol} (Quote returned 0.0 or failed)."
            print(f"[RMS BLOCKED] {msg}")
            return {"status": "rejected", "reason": msg}

        exec_price = snap_to_tick(exec_price)

        # Calculate currently deployed capital across mode-specific open positions
        deployed_capital = 0.0
        pos_data: dict[str, Any] = {}
        if product.upper() == "CNC":
            try:
                from src.swing.portfolio_manager import SwingPortfolioManager

                spm = SwingPortfolioManager(mode=self.mode)
                pos_data = spm.load_portfolio()
                deployed_capital = spm.get_deployed_capital()
            except Exception:
                pos_data = {}
                deployed_capital = 0.0
        else:
            try:
                if self.positions_log_file.exists():
                    with open(self.positions_log_file) as f:
                        pos_data = json.load(f)
                        deployed_capital = sum(
                            p.get("quantity", 0) * p.get("entry_price", 0.0)
                            for p in pos_data.values()
                        )
            except Exception:
                deployed_capital = 0.0

        # Date rollover check for daily order and trade count
        now_date = datetime.now(IST).date()
        if now_date > self.orders_today_date:
            self.orders_today_count = 0
            self.trades_today_count = 0
            self.cnc_trades_today_count = 0
            self.orders_today_date = now_date

        # Daily Trade Limit Guardrail (Applies ONLY to Intraday MIS BUY entries; SELL exits and Swing CNC are strictly exempt)
        if (
            product.upper() == "MIS"
            and transaction_type.upper() == "BUY"
            and self.trades_today_count >= self.max_daily_trades
        ):
            msg = f"Order rejected: Daily BUY trade limit reached ({self.trades_today_count}/{self.max_daily_trades}) for {self.orders_today_date}."
            print(f"[RMS BLOCKED] {msg}")
            return {"status": "rejected", "reason": msg}

        # Daily Order Count Guardrail (Applies ONLY to BUY entries; SELL exits are strictly exempt)
        if transaction_type.upper() == "BUY" and self.orders_today_count >= self.max_daily_orders:
            msg = f"Order rejected: Daily BUY order limit reached ({self.orders_today_count}/{self.max_daily_orders}) for {self.orders_today_date}."
            print(f"[RMS BLOCKED] {msg}")
            return {"status": "rejected", "reason": msg}

        # Symbol Cooldown Guardrail
        if transaction_type.upper() == "BUY":
            in_cooldown, cd_msg = self.is_in_cooldown(symbol)
            if in_cooldown:
                print(f"[RMS BLOCKED] Order rejected for {symbol}: {cd_msg}")
                return {"status": "rejected", "reason": cd_msg}

        # Independent Position Cap Gate (enforced independently from agent)
        if transaction_type.upper() == "BUY":
            active_pos_count = len(pos_data)
            if self.mode == "LIVE" and self.kite:
                try:
                    b_positions = self.kite.positions().get("net", [])
                    b_active = len(
                        [
                            p
                            for p in b_positions
                            if p.get("product") == product and p.get("quantity", 0) > 0
                        ]
                    )
                    active_pos_count = max(active_pos_count, b_active)
                except Exception as e:
                    msg = (
                        f"Order rejected: Unable to verify broker positions ({e}). Failing closed."
                    )
                    print(f"[RMS BLOCKED] {msg}")
                    return {"status": "rejected", "reason": msg}

            effective_max_positions = (
                config.SWING_MAX_POSITIONS if product.upper() == "CNC" else self.max_open_positions
            )
            if active_pos_count >= effective_max_positions:
                msg = f"Order rejected: Maximum concurrent open positions limit reached ({active_pos_count}/{effective_max_positions})."
                print(f"[RMS BLOCKED] {msg}")
                return {"status": "rejected", "reason": msg}

        # Mandatory Unified PreTradeValidator Enforcement (Unified Compliance Gateway)
        # Guarantees that intraday, swing, direct, or test callers cannot bypass limits
        from src.common.events import get_conglomerate_group

        active_positions_dict = (
            pos_data if "pos_data" in locals() and isinstance(pos_data, dict) else {}
        )
        cand_group = get_conglomerate_group(symbol)
        active_conglomerates = {
            get_conglomerate_group(p.get("symbol", ""))
            for p in active_positions_dict.values()
            if get_conglomerate_group(p.get("symbol", "")) is not None
        }
        current_sector_counts: dict[str, int] = {}
        for p in active_positions_dict.values():
            sec = p.get("sector") or config.KNOWN_SECTOR_MAP.get(p.get("symbol", ""), "")
            if sec:
                current_sector_counts[sec] = current_sector_counts.get(sec, 0) + 1

        resolved_sector = sector or config.KNOWN_SECTOR_MAP.get(clean_sym, "")

        intent = OrderIntent(
            symbol=symbol,
            transaction_type=transaction_type,
            quantity=quantity,
            price=exec_price,
            stop_loss_price=stop_loss_price,
            target_price=target_price,
            product=product,
            exchange=exchange,
            order_type=order_type,
            sector=resolved_sector,
            conviction_score=conviction_score,
            reason=reason or f"OrderManager route for {symbol}",
        )

        intent_approved, intent_reason = self.pre_trade_validator.validate_intent(
            intent=intent,
            active_positions=active_positions_dict if active_positions_dict else None,
            sector_counts=current_sector_counts,
            active_conglomerates=active_conglomerates,
            conglomerate_group=cand_group,
            available_margin=available_margin,
            deployed_capital=deployed_capital,
            trades_today_count=self.trades_today_count,
        )

        if not intent_approved:
            print(f"[RMS BLOCKED] PreTradeValidator rejected order for {symbol}: {intent_reason}")
            return {"status": "rejected", "reason": intent_reason}

        # 2. Execution Routing
        if self.mode in ("PAPER", "TEST"):
            slip_pct = config.PAPER_SLIPPAGE_PCT
            if transaction_type.upper() == "BUY":
                fill_price = snap_to_tick(exec_price * (1.0 + slip_pct))
            else:
                fill_price = snap_to_tick(exec_price * (1.0 - slip_pct))

            order_id = f"{self.mode}_{uuid.uuid4().hex[:10].upper()}"
            simulated_order = {
                "order_id": order_id,
                "timestamp": datetime.now().isoformat(),
                "mode": self.mode,
                "symbol": symbol,
                "exchange": exchange,
                "transaction_type": transaction_type.upper(),
                "order_type": order_type.upper(),
                "product": product.upper(),
                "quantity": quantity,
                "filled_quantity": quantity,
                "average_price": fill_price,
                "status": "COMPLETE",
            }
            self.orders.append(simulated_order)
            self._save_orders()
            self._record_order_call()

            print("\n" + "=" * 55)
            print(f"📝 [{self.mode} TRADE EXECUTED] Order ID: {order_id}")
            print(
                f"   {transaction_type.upper()} {quantity}x {symbol} @ ₹{fill_price:,.2f} ({product}) [Slipped {slip_pct * 100:.3f}%]"
            )
            print("=" * 55)
            if transaction_type.upper() == "BUY":
                if product.upper() == "MIS":
                    self.trades_today_count += 1
                else:
                    self.cnc_trades_today_count += 1

            gtt_id = (
                f"GTT_SIM_{int(time.time() * 1000)}"
                if (
                    product.upper() == "CNC"
                    and transaction_type.upper() == "BUY"
                    and stop_loss_price
                )
                else None
            )

            return {
                "status": "success",
                "order_id": order_id,
                "gtt_id": gtt_id,
                "mode": self.mode,
                "price": fill_price,
                "quantity": quantity,
            }

        elif self.mode == "LIVE":
            print(f"\n⚠️ [LIVE ORDER] Submitting REAL ORDER to Zerodha {exchange}...")

            sdk_variety = self.kite.VARIETY_REGULAR
            sdk_exchange = getattr(
                self.kite, f"EXCHANGE_{exchange.upper()}", self.kite.EXCHANGE_NSE
            )
            sdk_trans_type = getattr(self.kite, f"TRANSACTION_TYPE_{transaction_type.upper()}")
            sdk_product = getattr(self.kite, f"PRODUCT_{product.upper()}")
            sdk_order_type = getattr(self.kite, f"ORDER_TYPE_{order_type.upper()}")

            # Exit Race Guard: Check live broker holdings + positions before dispatching SELL
            if transaction_type.upper() == "SELL":
                try:
                    if product.upper() == "CNC":
                        held = 0
                        holdings = self.kite.holdings() or []
                        for h in holdings:
                            if h.get("tradingsymbol") == trading_symbol:
                                held += int(h.get("quantity", 0)) + int(h.get("t1_quantity", 0))
                        pos_cnc = sum(
                            int(p.get("quantity", 0))
                            for p in (self.kite.positions().get("net", []) or [])
                            if p.get("tradingsymbol") == trading_symbol
                            and p.get("product") == "CNC"
                        )
                        broker_net_qty = max(
                            held, pos_cnc
                        )  # don't sum: today's buys can show in both
                    else:
                        positions = self.kite.positions().get("net", []) or []
                        m = [
                            p
                            for p in positions
                            if p.get("tradingsymbol") == trading_symbol
                            and p.get("product") == sdk_product
                        ]
                        broker_net_qty = m[0].get("quantity", 0) if m else 0

                    if broker_net_qty <= 0:
                        print(
                            f"🛡️ [Exit Race Guard] No {product} holding for {trading_symbol} on broker (Quantity: {broker_net_qty}). Aborting SELL."
                        )
                        return {
                            "status": "rejected",
                            "reason": f"No {product} holding for {trading_symbol} at broker",
                            "price": exec_price,
                            "quantity": 0,
                            "mode": "LIVE",
                        }
                    # Cap quantity to actual net position on broker
                    quantity = min(quantity, broker_net_qty)
                except Exception as pe:
                    print(f"[Warning] Could not verify broker holdings/positions before SELL: {pe}")
                    return {
                        "status": "rejected",
                        "reason": f"Could not verify holdings: {pe}",
                        "price": exec_price,
                        "quantity": 0,
                        "mode": "LIVE",
                    }

            tick_size = self.get_tick_size(symbol, exchange=exchange)
            limit_price = (
                snap_to_tick(price, tick_size=tick_size)
                if (order_type.upper() == "LIMIT" and price)
                else None
            )

            # Deterministic client tag: "AGY" + sha1(f"{IST date}|{symbol}|{side}|{product}|{key}").hexdigest()[:14].upper()
            ist_today = datetime.now(IST).strftime("%Y-%m-%d")
            tag_payload = f"{ist_today}|{clean_sym}|{transaction_type.upper()}|{product.upper()}|{idempotency_key}"
            tag_hash = hashlib.sha1(tag_payload.encode("utf-8")).hexdigest()[:14].upper()
            client_tag = f"AGY{tag_hash}"

            # Look for existing order with deterministic tag before placing (Idempotency Guard)
            existing_order_id = None
            try:
                existing_orders = self.kite.orders() or []
                for o in existing_orders:
                    if o.get("tag") == client_tag:
                        existing_order_id = str(o.get("order_id"))
                        print(
                            f"🔄 [Idempotency] Found existing order {existing_order_id} with tag {client_tag}. Adopting order without duplicate placement."
                        )
                        break
            except Exception as e:
                print(f"[Warning] Failed to query existing orders for tag {client_tag}: {e}")

            if existing_order_id:
                order_id = existing_order_id
            else:
                try:
                    self._record_order_call()
                    order_id = self.kite.place_order(
                        variety=sdk_variety,
                        exchange=sdk_exchange,
                        tradingsymbol=trading_symbol,
                        transaction_type=sdk_trans_type,
                        quantity=quantity,
                        product=sdk_product,
                        order_type=sdk_order_type,
                        price=limit_price,
                        validity=self.kite.VALIDITY_DAY,
                        tag=client_tag,
                    )
                except Exception as e:
                    if e.__class__.__name__ in (
                        "InputException",
                        "OrderException",
                        "PermissionException",
                    ) or isinstance(e, (InputException, OrderException, PermissionException)):
                        print(
                            f"❌ [LIVE Order Rejected] Definite rejection by broker for tag {client_tag}: {e}"
                        )
                        return {
                            "status": "rejected",
                            "reason": str(e),
                            "order_id": None,
                            "mode": "LIVE",
                        }

                    # Timeout, network disruption, or unknown exception: wait ~1s and re-check exchange by tag
                    print(
                        f"⚠️ [LIVE Order Exception] Exception during place_order (tag: {client_tag}): {e}. Waiting to verify on exchange..."
                    )
                    time.sleep(1.0)
                    recovered_order_id = None
                    try:
                        recent_orders = self.kite.orders() or []
                        for o in recent_orders:
                            if o.get("tag") == client_tag:
                                recovered_order_id = str(o.get("order_id"))
                                break
                    except Exception as re_err:
                        print(f"[Warning] Failed to re-check orders after exception: {re_err}")

                    if recovered_order_id:
                        print(
                            f"✅ [LIVE Order Recovered] Found order {recovered_order_id} on exchange with tag {client_tag}. Adopting order."
                        )
                        order_id = recovered_order_id
                    else:
                        print(
                            f"❓ [LIVE Order Unknown] Order with tag {client_tag} not found on exchange after exception: {e}"
                        )
                        self.pending_reconcile_symbols.add(clean_sym)
                        return {
                            "status": "unknown",
                            "tag": client_tag,
                            "reason": str(e),
                            "order_id": None,
                            "mode": "LIVE",
                        }
            print(f"✅ Real order placed! Zerodha Order ID: {order_id} (Tag: {client_tag})")

            # Verify order status via polling
            time.sleep(0.5)
            status, last_order = self._poll_order_status(order_id, max_retries=5)
            print(f"🔍 Order {order_id} status: {status}")

            if status != "COMPLETE":
                print(
                    f"❌ [LIVE Order Unfilled] Order {order_id} status is {status}. Cancelling working order..."
                )
                try:
                    self._record_order_call()
                    self.kite.cancel_order(variety=sdk_variety, order_id=order_id)
                except Exception as ce:
                    print(f"[Warning] Order cancel request returned: {ce}")

                time.sleep(0.5)
                # Re-check in case partial fill occurred right before cancel confirmation
                post_cancel_status, post_order = self._poll_order_status(order_id, max_retries=2)
                partial_qty = int(post_order.get("filled_quantity", 0))
                partial_avg_price = float(
                    post_order.get("average_price", exec_price or price or 0.0)
                )
                if partial_qty > 0:
                    if transaction_type.upper() == "BUY":
                        if product.upper() == "CNC":
                            print(
                                f"⚠️ [Partial Fill on CNC BUY] {partial_qty} shares filled for {trading_symbol}. Placing GTT for filled quantity..."
                            )
                            gtt_id = None
                            if stop_loss_price:
                                try:
                                    gtt_id = self.place_gtt_stop_loss(
                                        symbol=trading_symbol,
                                        quantity=partial_qty,
                                        trigger_price=stop_loss_price,
                                        last_price=partial_avg_price,
                                        exchange=exchange,
                                    )
                                except Exception as e:
                                    print(f"🚨 [GTT Placement Failed on partial fill]: {e}")
                            self.cnc_trades_today_count += 1
                            return {
                                "status": "partial",
                                "order_id": order_id,
                                "gtt_id": gtt_id,
                                "price": partial_avg_price,
                                "quantity": partial_qty,
                                "mode": "LIVE",
                            }
                        else:
                            print(
                                f"⚠️ [Partial Fill on BUY] {partial_qty} shares filled for {trading_symbol}. Auto-flattening immediately..."
                            )
                            try:
                                self.kite.place_order(
                                    variety=self.kite.VARIETY_REGULAR,
                                    exchange=sdk_exchange,
                                    tradingsymbol=trading_symbol,
                                    transaction_type=self.kite.TRANSACTION_TYPE_SELL,
                                    quantity=partial_qty,
                                    product=sdk_product,
                                    order_type=self.kite.ORDER_TYPE_MARKET,
                                    validity=self.kite.VALIDITY_DAY,
                                )
                            except Exception as fe:
                                print(f"🔥 [FATAL] Auto-flattening partial fill failed: {fe}")
                    elif transaction_type.upper() == "SELL":
                        print(
                            f"⚠️ [Partial Fill on SELL] {partial_qty} shares exited for {trading_symbol}. Not selling again to prevent shorting."
                        )
                        return {
                            "status": "partial",
                            "quantity": partial_qty,
                            "remaining_quantity": quantity - partial_qty,
                            "price": partial_avg_price,
                            "order_id": order_id,
                            "mode": "LIVE",
                        }

                return {
                    "status": "rejected",
                    "reason": f"Order {order_id} timed out / cancelled on exchange (status: {status})",
                    "order_id": order_id,
                    "mode": "LIVE",
                }

            filled_qty = int(last_order.get("filled_quantity") or quantity)
            avg_price = float(last_order.get("average_price") or exec_price or price or 0.0)
            if filled_qty <= 0:
                print(f"❌ [LIVE Order Zero Fills] Order {order_id} reported 0 filled quantity.")
                return {
                    "status": "rejected",
                    "reason": f"Order {order_id} filled quantity is 0",
                    "order_id": order_id,
                    "mode": "LIVE",
                }

            if transaction_type.upper() == "SELL" and filled_qty < quantity:
                print(
                    f"⚠️ [Partial SELL Complete] Filled {filled_qty}/{quantity} shares for {trading_symbol} @ ₹{avg_price:,.2f}."
                )
                return {
                    "status": "partial",
                    "quantity": filled_qty,
                    "remaining_quantity": quantity - filled_qty,
                    "price": avg_price,
                    "order_id": order_id,
                    "mode": "LIVE",
                }

            # Place exchange-side Stop-Loss Limit (SL) order immediately using confirmed filled quantity
            # For CNC delivery orders: places durable Kite GTT (single-leg sell)
            # For MIS intraday orders: places VALIDITY_DAY exchange SL-Limit order
            sl_order_id = None
            gtt_id = None
            if transaction_type.upper() == "BUY" and stop_loss_price:
                trigger_price = snap_to_tick(stop_loss_price, tick_size=tick_size)
                if product.upper() == "CNC":
                    sl_limit_price = snap_to_tick(
                        trigger_price * (1.0 - config.SWING_GTT_LIMIT_BUFFER_PCT),
                        tick_size=tick_size,
                    )
                else:
                    sl_limit_price = snap_to_tick(trigger_price * 0.997, tick_size=tick_size)

                if product.upper() == "CNC":
                    gtt_type = getattr(self.kite, "GTT_TYPE_SINGLE", "single")
                    order_item = {
                        "exchange": sdk_exchange,
                        "tradingsymbol": trading_symbol,
                        "transaction_type": getattr(self.kite, "TRANSACTION_TYPE_SELL", "SELL"),
                        "quantity": int(filled_qty),
                        "order_type": getattr(self.kite, "ORDER_TYPE_LIMIT", "LIMIT"),
                        "product": sdk_product,
                        "price": float(sl_limit_price),
                    }
                    gtt_placed = False
                    for attempt in range(2):
                        try:
                            gtt_res = self.kite.place_gtt(
                                trigger_type=gtt_type,
                                tradingsymbol=trading_symbol,
                                exchange=sdk_exchange,
                                trigger_values=[trigger_price],
                                last_price=avg_price,
                                orders=[order_item],
                            )
                            raw_id = (
                                gtt_res.get("trigger_id", gtt_res)
                                if isinstance(gtt_res, dict)
                                else gtt_res
                            )
                            gtt_id = str(raw_id)
                            self.gtt_registry.add_gtt(
                                gtt_id=gtt_id,
                                symbol=trading_symbol,
                                quantity=int(filled_qty),
                                trigger_price=trigger_price,
                                limit_price=sl_limit_price,
                                status="active",
                            )
                            print(
                                f"🛡️ [Exchange GTT Registered] GTT ID: {gtt_id} for {filled_qty}x {trading_symbol} @ Trigger: ₹{trigger_price:,.2f}, Limit: ₹{sl_limit_price:,.2f}"
                            )
                            gtt_placed = True
                            break
                        except Exception as ge:
                            print(
                                f"⚠️ [GTT Placement Attempt {attempt + 1} Failed] {trading_symbol}: {ge}"
                            )
                            if attempt == 0:
                                time.sleep(1.0)

                    if not gtt_placed:
                        gtt_id = "gtt_pending"
                        warn_msg = (
                            f"⚠️ [GTT Rejected — Pending Re-arm] Broker rejected GTT for {trading_symbol} (T+0 unsettled holding). "
                            f"Retained position under software stop-loss @ ₹{trigger_price:,.2f}. Will retry on next cycle."
                        )
                        print(warn_msg)
                        from src.common.alerts.telegram_notifier import send_telegram_alert

                        send_telegram_alert(
                            f"⚠️ *[GTT REJECTED — PENDING RE-ARM]*\n"
                            f"Broker rejected GTT for `{trading_symbol}` ({filled_qty} shares).\n"
                            f"Position retained under software stop-loss (₹{trigger_price:,.2f}). Will retry next cycle."
                        )
                else:
                    try:
                        sl_order_id = self.kite.place_order(
                            variety=self.kite.VARIETY_REGULAR,
                            exchange=sdk_exchange,
                            tradingsymbol=trading_symbol,
                            transaction_type=self.kite.TRANSACTION_TYPE_SELL,
                            quantity=filled_qty,
                            product=sdk_product,
                            order_type=self.kite.ORDER_TYPE_SL,
                            price=sl_limit_price,
                            trigger_price=trigger_price,
                            validity=self.kite.VALIDITY_DAY,
                        )
                        print(
                            f"🛡️ [Exchange SL-Limit Registered] Order ID: {sl_order_id} @ Trigger: ₹{trigger_price:,.2f}, Limit: ₹{sl_limit_price:,.2f}"
                        )
                    except Exception as e:
                        print(
                            f"🚨 [CRITICAL: SL-Limit Failed] Could not place exchange SL-Limit order for {trading_symbol}: {e}"
                        )
                        print(
                            f"🚨 Auto-flattening naked position ({filled_qty} shares) immediately via MARKET order..."
                        )
                        try:
                            flatten_res = self.kite.place_order(
                                variety=self.kite.VARIETY_REGULAR,
                                exchange=sdk_exchange,
                                tradingsymbol=trading_symbol,
                                transaction_type=self.kite.TRANSACTION_TYPE_SELL,
                                quantity=filled_qty,
                                product=sdk_product,
                                order_type=self.kite.ORDER_TYPE_MARKET,
                                validity=self.kite.VALIDITY_DAY,
                            )
                            print(
                                f"🛡️ Position successfully flattened on exchange (Flatten Order ID: {flatten_res}). Zero naked risk."
                            )
                        except Exception as fe:
                            print(f"🔥 [FATAL] Auto-flatten market order also failed: {fe}!")

                        return {
                            "status": "rejected",
                            "reason": f"SL-Limit placement failed ({e}); position auto-flattened",
                            "order_id": order_id,
                            "mode": "LIVE",
                        }

            if transaction_type.upper() == "BUY":
                if product.upper() == "MIS":
                    self.trades_today_count += 1
                else:
                    self.cnc_trades_today_count += 1

            status_res = "partial" if filled_qty < quantity else "success"
            return {
                "status": status_res,
                "order_id": order_id,
                "sl_order_id": sl_order_id,
                "gtt_id": gtt_id,
                "price": avg_price,
                "quantity": filled_qty,
                "mode": "LIVE",
            }

        return {
            "status": "rejected",
            "reason": f"Unknown trading mode: {self.mode}",
        }

    def _poll_order_status(self, order_id: str, max_retries: int = 5) -> tuple[str, dict[str, Any]]:
        """Polls Zerodha order history to confirm completion status and fill details."""
        last_entry: dict[str, Any] = {}
        for _ in range(max_retries):
            try:
                hist = self.kite.order_history(order_id)
                if hist:
                    last_entry = hist[-1]
                    status = last_entry.get("status", "UNKNOWN")
                    if status in ("COMPLETE", "REJECTED", "CANCELLED"):
                        return status, last_entry
            except Exception:
                pass
            time.sleep(0.3)
        return last_entry.get("status", "PENDING"), last_entry

    def cancel_order(self, order_id: str) -> bool:
        """Cancels an open order on the exchange and confirms cancellation."""
        if not order_id:
            return False
        self._record_order_call()
        if self.mode == "LIVE":
            try:
                self.kite.cancel_order(variety=self.kite.VARIETY_REGULAR, order_id=order_id)
                print(f"🛡️ [Exchange Order Cancelled] Order ID: {order_id}")
                return True
            except Exception as e:
                print(f"[Warning] Failed to cancel order {order_id}: {e}")
                return False
        return True

    def modify_stop_loss(self, order_id: str, new_trigger_price: float) -> bool:
        """Modifies trigger and limit price of an existing exchange SL-Limit order."""
        if not order_id:
            return False
        self._record_order_call()
        if self.mode == "LIVE":
            try:
                trigger_price = snap_to_tick(new_trigger_price)
                limit_price = snap_to_tick(trigger_price * 0.997)
                self.kite.modify_order(
                    variety=self.kite.VARIETY_REGULAR,
                    order_id=order_id,
                    trigger_price=trigger_price,
                    price=limit_price,
                    order_type=self.kite.ORDER_TYPE_SL,
                )
                print(
                    f"🛡️ [Exchange SL-Limit Modified] Order {order_id} updated: Trigger ₹{trigger_price:,.2f}, Limit ₹{limit_price:,.2f}"
                )
                return True
            except Exception as e:
                print(f"[Warning] Failed to modify exchange SL order {order_id}: {e}")
                return False
        return True

    def place_gtt_stop_loss(
        self,
        symbol: str,
        quantity: int,
        trigger_price: float,
        last_price: float = 0.0,
        exchange: str = "NSE",
    ) -> str | None:
        """Places a durable Kite GTT single-leg stop-loss order for CNC delivery positions."""
        if not symbol or quantity <= 0 or trigger_price <= 0:
            return None
        self._record_order_call()
        if self.mode == "LIVE":
            if not self.kite:
                return None
            from src.common.data_loader import SYMBOL_ALIASES

            clean_sym = symbol.upper().strip()
            trading_symbol = SYMBOL_ALIASES.get(clean_sym, clean_sym)
            sdk_exchange = getattr(
                self.kite, f"EXCHANGE_{exchange.upper()}", self.kite.EXCHANGE_NSE
            )
            sdk_product = getattr(self.kite, "PRODUCT_CNC", "CNC")
            tick_size = self.get_tick_size(symbol, exchange=exchange)
            trig = snap_to_tick(trigger_price, tick_size=tick_size)
            limit_p = snap_to_tick(
                trig * (1.0 - config.SWING_GTT_LIMIT_BUFFER_PCT), tick_size=tick_size
            )
            lp = last_price if last_price > 0 else trig
            orders = [
                {
                    "exchange": sdk_exchange,
                    "tradingsymbol": trading_symbol,
                    "transaction_type": getattr(self.kite, "TRANSACTION_TYPE_SELL", "SELL"),
                    "quantity": int(quantity),
                    "order_type": getattr(self.kite, "ORDER_TYPE_LIMIT", "LIMIT"),
                    "product": sdk_product,
                    "price": float(limit_p),
                }
            ]
            gtt_type = getattr(self.kite, "GTT_TYPE_SINGLE", "single")
            try:
                res = self.kite.place_gtt(
                    trigger_type=gtt_type,
                    tradingsymbol=trading_symbol,
                    exchange=sdk_exchange,
                    trigger_values=[trig],
                    last_price=lp,
                    orders=orders,
                )
                raw_id = res.get("trigger_id", res) if isinstance(res, dict) else res
                gtt_id = str(raw_id)
                self.gtt_registry.add_gtt(
                    gtt_id=gtt_id,
                    symbol=trading_symbol,
                    quantity=quantity,
                    trigger_price=trig,
                    limit_price=limit_p,
                    status="active",
                )
                print(
                    f"🛡️ [Exchange GTT Registered] GTT ID: {gtt_id} for {quantity}x {trading_symbol} @ Trigger: ₹{trig:,.2f}, Limit: ₹{limit_p:,.2f}"
                )
                return gtt_id
            except Exception as e:
                print(f"🚨 [GTT Placement Failed] Failed to place GTT for {trading_symbol}: {e}")
                raise
        elif self.mode in ("PAPER", "TEST"):
            sim_id = f"GTT_SIM_{int(time.time() * 1000)}"
            tick_size = self.get_tick_size(symbol, exchange=exchange)
            trig = snap_to_tick(trigger_price, tick_size=tick_size)
            limit_p = snap_to_tick(
                trig * (1.0 - config.SWING_GTT_LIMIT_BUFFER_PCT), tick_size=tick_size
            )
            self.gtt_registry.add_gtt(
                gtt_id=sim_id,
                symbol=symbol,
                quantity=quantity,
                trigger_price=trig,
                limit_price=limit_p,
                status="active",
            )
            return sim_id
        return None

    def modify_gtt_stop_loss(
        self,
        gtt_id: str,
        symbol: str,
        quantity: int,
        new_trigger_price: float,
        last_price: float = 0.0,
        exchange: str = "NSE",
    ) -> bool:
        """Modifies trigger and limit price of an existing exchange GTT stop-loss order."""
        if not gtt_id:
            return False
        self._record_order_call()
        if self.mode == "LIVE":
            if not self.kite:
                return False
            from src.common.data_loader import SYMBOL_ALIASES

            clean_sym = symbol.upper().strip()
            trading_symbol = SYMBOL_ALIASES.get(clean_sym, clean_sym)
            sdk_exchange = getattr(
                self.kite, f"EXCHANGE_{exchange.upper()}", self.kite.EXCHANGE_NSE
            )
            sdk_product = getattr(self.kite, "PRODUCT_CNC", "CNC")
            tick_size = self.get_tick_size(symbol, exchange=exchange)
            trig = snap_to_tick(new_trigger_price, tick_size=tick_size)
            limit_p = snap_to_tick(
                trig * (1.0 - config.SWING_GTT_LIMIT_BUFFER_PCT), tick_size=tick_size
            )
            lp = last_price if last_price > 0 else trig
            orders = [
                {
                    "exchange": sdk_exchange,
                    "tradingsymbol": trading_symbol,
                    "transaction_type": getattr(self.kite, "TRANSACTION_TYPE_SELL", "SELL"),
                    "quantity": int(quantity),
                    "order_type": getattr(self.kite, "ORDER_TYPE_LIMIT", "LIMIT"),
                    "product": sdk_product,
                    "price": float(limit_p),
                }
            ]
            gtt_type = getattr(self.kite, "GTT_TYPE_SINGLE", "single")
            trigger_id = int(gtt_id) if gtt_id.isdigit() else gtt_id
            try:
                self.kite.modify_gtt(
                    trigger_id=trigger_id,
                    trigger_type=gtt_type,
                    tradingsymbol=trading_symbol,
                    exchange=sdk_exchange,
                    trigger_values=[trig],
                    last_price=lp,
                    orders=orders,
                )
                self.gtt_registry.update_gtt(
                    gtt_id=str(gtt_id),
                    trigger_price=trig,
                    limit_price=limit_p,
                    quantity=quantity,
                )
                print(
                    f"🛡️ [Exchange GTT Modified] GTT {gtt_id} for {trading_symbol} updated: Trigger ₹{trig:,.2f}, Limit ₹{limit_p:,.2f}"
                )
                return True
            except Exception as e:
                print(f"[Warning] Failed to modify GTT {gtt_id} for {symbol}: {e}")
                return False
        elif self.mode in ("PAPER", "TEST"):
            tick_size = self.get_tick_size(symbol, exchange=exchange)
            trig = snap_to_tick(new_trigger_price, tick_size=tick_size)
            limit_p = snap_to_tick(
                trig * (1.0 - config.SWING_GTT_LIMIT_BUFFER_PCT), tick_size=tick_size
            )
            self.gtt_registry.update_gtt(
                gtt_id=str(gtt_id),
                trigger_price=trig,
                limit_price=limit_p,
                quantity=quantity,
            )
            return True
        return True

    def delete_gtt_order(self, gtt_id: str) -> bool:
        """Cancels an exchange GTT stop order."""
        if not gtt_id:
            return False
        self._record_order_call()
        if self.mode == "LIVE":
            if not self.kite:
                return False
            trigger_id = int(gtt_id) if gtt_id.isdigit() else gtt_id
            try:
                self.kite.delete_gtt(trigger_id=trigger_id)
                self.gtt_registry.remove_gtt(str(gtt_id))
                print(f"🛡️ [Exchange GTT Cancelled] GTT ID: {gtt_id}")
                return True
            except Exception as e:
                print(f"[Warning] Failed to cancel GTT {gtt_id}: {e}")
                return False
        elif self.mode in ("PAPER", "TEST"):
            self.gtt_registry.remove_gtt(str(gtt_id))
            return True
        return True

    def get_active_gtts(self) -> list[dict[str, Any]]:
        """Fetches list of active GTT orders from Zerodha Kite."""
        if self.mode == "LIVE" and self.kite:
            try:
                self._record_order_call()
                res = self.kite.get_gtts()
                if isinstance(res, list):
                    return [g for g in res if g.get("status") == "active"]
            except Exception as e:
                print(f"[Warning] Failed to fetch active GTT orders: {e}")
                return []
        return []

    def get_broker_cnc_quantity(self, symbol: str) -> int:
        """Returns net quantity of symbol held at broker across positions and holdings."""
        if not self.kite:
            return 0
        from src.common.data_loader import SYMBOL_ALIASES

        clean_sym = symbol.upper().strip()
        trading_symbol = SYMBOL_ALIASES.get(clean_sym, clean_sym)
        total_qty = 0
        try:
            positions = self.kite.positions().get("net", [])
            for pos in positions:
                p_sym = pos.get("tradingsymbol", "").upper().strip()
                if (p_sym == clean_sym or p_sym == trading_symbol) and pos.get("product") == "CNC":
                    total_qty += int(pos.get("quantity", 0))
        except Exception as e:
            print(f"[Warning] Failed to fetch broker positions for {symbol}: {e}")

        try:
            holdings = self.kite.holdings()
            if isinstance(holdings, list):
                for h in holdings:
                    h_sym = h.get("tradingsymbol", "").upper().strip()
                    if h_sym == clean_sym or h_sym == trading_symbol:
                        total_qty += int(h.get("quantity", 0)) + int(h.get("t1_quantity", 0))
        except Exception as e:
            print(f"[Warning] Failed to fetch broker holdings for {symbol}: {e}")

        return total_qty

    def place_stop_loss_order(
        self,
        symbol: str,
        quantity: int,
        trigger_price: float,
        product: str = "MIS",
        exchange: str = "NSE",
    ) -> str | None:
        """Places or re-arms an exchange SL-Limit order (or GTT for CNC) for an open position."""
        if product.upper() == "CNC":
            return self.place_gtt_stop_loss(
                symbol=symbol,
                quantity=quantity,
                trigger_price=trigger_price,
                exchange=exchange,
            )
        if self.mode != "LIVE" or not self.kite:
            return None
        self._record_order_call()
        from src.common.data_loader import SYMBOL_ALIASES

        clean_sym = symbol.upper().strip()
        trading_symbol = SYMBOL_ALIASES.get(clean_sym, clean_sym)
        sdk_exchange = getattr(self.kite, f"EXCHANGE_{exchange.upper()}", self.kite.EXCHANGE_NSE)
        sdk_product = getattr(self.kite, f"PRODUCT_{product.upper()}", self.kite.PRODUCT_MIS)
        tick_size = self.get_tick_size(symbol, exchange=exchange)
        trig = snap_to_tick(trigger_price, tick_size=tick_size)
        limit_p = snap_to_tick(trig * 0.997, tick_size=tick_size)
        try:
            sl_id = self.kite.place_order(
                variety=self.kite.VARIETY_REGULAR,
                exchange=sdk_exchange,
                tradingsymbol=trading_symbol,
                transaction_type=self.kite.TRANSACTION_TYPE_SELL,
                quantity=quantity,
                product=sdk_product,
                order_type=self.kite.ORDER_TYPE_SL,
                price=limit_p,
                trigger_price=trig,
                validity=self.kite.VALIDITY_DAY,
            )
            print(
                f"🛡️ [Exchange SL-Limit Re-armed] Order ID: {sl_id} for {quantity}x {trading_symbol} @ Trigger: ₹{trig:,.2f}"
            )
            return str(sl_id)
        except Exception as e:
            print(f"🚨 [SL Placement Warning] Could not place SL order for {trading_symbol}: {e}")
            return None

    def get_orders(self) -> list:
        """Retrieves daily order book."""
        if self.mode in ("PAPER", "TEST"):
            return self.orders
        else:
            try:
                res = self.kite.orders()
                return res if isinstance(res, list) else []
            except Exception:
                return []

    def cancel_all_pending_orders(self, product: str = "MIS") -> list[str]:
        """
        Cancels all open and trigger-pending orders on the exchange to prevent
        unintended fills or naked positions during emergency shutdown or square-off.
        """
        if self.mode != "LIVE" or not self.kite:
            return []

        cancelled_ids = []
        try:
            open_orders = self.kite.orders()
            for o in open_orders:
                status = o.get("status")
                prod = o.get("product")
                if status in ("OPEN", "TRIGGER PENDING", "MODIFY PENDING"):
                    if not product or prod == product:
                        oid = o.get("order_id")
                        variety = o.get("variety", self.kite.VARIETY_REGULAR)
                        try:
                            self._record_order_call()
                            self.kite.cancel_order(variety=variety, order_id=oid)
                            cancelled_ids.append(oid)
                            print(
                                f"🛡️ [Exchange Order Cancelled] Cancelled pending {prod} order {oid} ({o.get('tradingsymbol')})"
                            )
                        except Exception as ce:
                            print(f"[Warning] Failed to cancel pending order {oid}: {ce}")
        except Exception as e:
            print(f"[Error] Failed to fetch orders for cancellation: {e}")

        return cancelled_ids

    def square_off_all_mis(self) -> tuple[list[dict[str, Any]], bool]:
        """
        Emergency square-off for all open intraday (MIS) positions on the exchange.
        1. Cancels ALL pending orders on the exchange first.
        2. Places market exit orders for open positions.
        3. Polls broker to confirm net MIS exposure is strictly 0.
        Returns: (closed_orders, is_broker_confirmed_flat)
        """
        print(f"[{self.mode}] Squaring off all open intraday positions on exchange...")
        if self.mode in ("PAPER", "TEST"):
            return [], True

        # Step 1: Cancel all pending orders first to eliminate resting limit/trigger risk
        self.cancel_all_pending_orders(product="MIS")

        closed_orders = []
        try:
            positions = self.kite.positions().get("net", [])
            for pos in positions:
                if pos.get("product") == "MIS" and pos.get("quantity", 0) != 0:
                    qty = abs(pos["quantity"])
                    side = "SELL" if pos["quantity"] > 0 else "BUY"
                    print(f"Squaring off {pos['tradingsymbol']}: {side} {qty}")
                    res = self.place_order(
                        symbol=pos["tradingsymbol"],
                        transaction_type=side,
                        quantity=qty,
                        order_type="MARKET",
                        product="MIS",
                    )
                    closed_orders.append(res)
        except Exception as e:
            print(f"[Error] Error during exchange square-off: {e}")

        # Step 3: Broker-Confirmed Flattening Verification
        is_flat = False
        for _ in range(5):
            time.sleep(0.5)
            try:
                post_pos = self.kite.positions().get("net", [])
                open_mis = [
                    p for p in post_pos if p.get("product") == "MIS" and p.get("quantity", 0) != 0
                ]
                if not open_mis:
                    print(
                        "✅ [Broker-Confirmed] All MIS positions confirmed flat on Zerodha exchange."
                    )
                    is_flat = True
                    break
            except Exception:
                pass

        return closed_orders, is_flat
