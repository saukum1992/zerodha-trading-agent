from datetime import datetime
from pathlib import Path
from typing import Any

import pytz

from src.common import config
from src.common.agent_logger import guard_live_state_in_paper
from src.common.atomic_io import StateFileCorruptError, atomic_write_json, load_json_state

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


class RiskManager:
    """
    Institutional Risk Management System (RMS) to protect trading capital.
    Maintains persistent daily loss tracking, mark-to-market risk monitoring,
    and blocks order transmission if risk thresholds are breached.
    """

    def __init__(
        self,
        mode: str = config.TRADING_MODE,
        daily_budget: float = config.DAILY_BUDGET,
        max_daily_loss: float = config.MAX_DAILY_LOSS,
        max_risk_per_trade: float = config.MAX_RISK_PER_TRADE,
        max_open_positions: int = config.MAX_OPEN_POSITIONS,
    ):
        self.mode = mode.upper()
        self.daily_budget = daily_budget
        self.max_daily_loss = max_daily_loss
        self.max_risk_per_trade = max_risk_per_trade
        self.max_open_positions = max_open_positions
        self.state_file = DATA_DIR / f"rms_state_{self.mode.lower()}.json"
        guard_live_state_in_paper("RiskManager", self.mode, self.state_file)

        self.kill_switch_triggered = False
        self.kill_reason = ""
        self.realized_daily_pnl = 0.0
        self._load_daily_state()

    def _get_today_str(self) -> str:
        return datetime.now(IST).strftime("%Y-%m-%d")

    def _load_daily_state(self):
        """Loads persistent RMS state. Resets automatically on new calendar trading day."""
        today = self._get_today_str()
        if self.state_file.exists():
            try:
                data = load_json_state(self.state_file, expected_type=dict, default_factory=dict)
                if data.get("date") == today:
                    self.realized_daily_pnl = float(data.get("realized_daily_pnl", 0.0))
                    self.kill_switch_triggered = bool(data.get("kill_switch_triggered", False))
                    self.kill_reason = str(data.get("kill_reason", ""))
                    self.orders_today_count = int(data.get("orders_today_count", 0))
                    self.cooldown_tracker = dict(data.get("cooldown_tracker", {}))
                    if self.kill_switch_triggered:
                        print(
                            f"🔒 [RMS State Loaded] Kill-switch is ACTIVE from earlier today ({self.kill_reason})."
                        )
                    return
            except (StateFileCorruptError, ValueError, TypeError) as e:
                # Fail closed: an unreadable RMS state must never silently clear a kill-switch
                # that may have been active. Halt new entries until an operator resolves it.
                self.realized_daily_pnl = getattr(self, "realized_daily_pnl", 0.0)
                self.kill_switch_triggered = True
                self.kill_reason = f"RMS state file unreadable ({e}); failing closed"
                self.orders_today_count = getattr(self, "orders_today_count", 0)
                self.cooldown_tracker = getattr(self, "cooldown_tracker", {})
                print(f"🚨 [RMS KILL-SWITCH ACTIVATED] {self.kill_reason}")
                self._save_daily_state()
                return

        # Reset state for a new trading day
        self.realized_daily_pnl = 0.0
        self.kill_switch_triggered = False
        self.kill_reason = ""
        self.orders_today_count = 0
        self.cooldown_tracker: dict[str, str] = {}
        self._save_daily_state()

    def _save_daily_state(self):
        """Persists current RMS state to disk."""
        data = {
            "date": self._get_today_str(),
            "mode": self.mode,
            "realized_daily_pnl": round(self.realized_daily_pnl, 2),
            "kill_switch_triggered": self.kill_switch_triggered,
            "kill_reason": self.kill_reason,
            "orders_today_count": getattr(self, "orders_today_count", 0),
            "cooldown_tracker": getattr(self, "cooldown_tracker", {}),
            "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        }
        try:
            atomic_write_json(self.state_file, data)
        except Exception as e:
            print(f"[Warning] Failed to persist RMS state: {e}")

    def record_trade_result(self, net_pnl: float):
        """
        Records realized net P&L from a closed trade.
        Triggers kill-switch if cumulative realized day loss breaches max_daily_loss.
        """
        self.realized_daily_pnl = round(self.realized_daily_pnl + net_pnl, 2)
        if self.realized_daily_pnl <= -self.max_daily_loss:
            self.kill_switch_triggered = True
            self.kill_reason = f"Cumulative realized day loss (INR {self.realized_daily_pnl:,.2f}) hit limit (-INR {self.max_daily_loss:,.2f})"
            print(f"\n🚨 [RMS KILL-SWITCH ACTIVATED] {self.kill_reason}!")
        self._save_daily_state()

    def check_daily_loss(
        self,
        active_positions: dict[str, Any] | None = None,
        current_prices: dict[str, float] | None = None,
        kite_client: Any | None = None,
    ) -> tuple[bool, str]:
        """
        Calculates today's total P&L (Realized + Mark-to-Market Unrealized).
        If cumulative loss exceeds MAX_DAILY_LOSS, activates kill-switch.
        """
        self._load_daily_state()
        if self.kill_switch_triggered:
            return False, f"KILL-SWITCH ACTIVE: {self.kill_reason}"

        unrealized_pnl = 0.0

        # In LIVE mode, query exchange net positions from Zerodha broker as ground truth
        if self.mode == "LIVE" and kite_client is not None:
            try:
                positions = kite_client.positions().get("net", [])
                # Ground Truth: Sum of realized + unrealized day P&L from Zerodha exchange
                broker_day_pnl = sum(
                    float(p.get("pnl", 0.0)) for p in positions if p.get("product") == "MIS"
                )
                total_day_pnl = round(broker_day_pnl, 2)
                self.realized_daily_pnl = round(
                    sum(
                        float(p.get("realised", 0.0))
                        for p in positions
                        if p.get("product") == "MIS"
                    ),
                    2,
                )
                unrealized_pnl = round(
                    sum(
                        float(p.get("unrealised", 0.0))
                        for p in positions
                        if p.get("product") == "MIS"
                    ),
                    2,
                )
            except Exception as e:
                # Fail-closed: Never fall back to stale realized P&L when broker positions cannot be fetched!
                msg = f"BROKER RECONCILIATION FAILURE: Unable to fetch live net positions from Zerodha ({e}). Failing closed to protect capital."
                print(f"🚨 [RMS BLOCKED] {msg}")
                return False, msg
        elif active_positions:
            # Calculate mark-to-market PnL for active positions
            for sym, pos in active_positions.items():
                qty = pos.get("quantity", 0)
                entry = pos.get("entry_price", 0.0)
                curr_price = 0.0
                if current_prices and sym in current_prices:
                    curr_price = current_prices[sym]
                elif kite_client is not None:
                    try:
                        q = (
                            kite_client.quote([f"NSE:{sym}"])
                            if hasattr(kite_client, "quote")
                            else {}
                        )
                        curr_price = float(
                            (q.get(f"NSE:{sym}") or q.get(sym, {})).get("last_price", 0.0)
                            if isinstance(q, dict)
                            else 0.0
                        )
                    except Exception as qe:
                        fallback_sl = float(pos.get("stop_loss", 0.0))
                        if fallback_sl > 0.0:
                            print(
                                f"⚠️ [FAIL-CONSERVATIVE MTM] MTM quote failed for {sym} ({qe}). "
                                f"Falling back to worst-case stop-loss mark price: ₹{fallback_sl:,.2f}."
                            )
                            curr_price = fallback_sl
                        else:
                            msg = f"MTM QUOTE FAILURE: Unable to quote active position {sym} ({qe}). Failing closed to prevent unmonitored risk."
                            print(f"🚨 [RMS BLOCKED] {msg}")
                            return False, msg
                else:
                    fallback_sl = float(pos.get("stop_loss", 0.0))
                    if fallback_sl > 0.0:
                        print(
                            f"⚠️ [FAIL-CONSERVATIVE MTM] No price feed available for {sym}. "
                            f"Falling back to worst-case stop-loss mark price: ₹{fallback_sl:,.2f} (NEVER entry price)."
                        )
                        curr_price = fallback_sl
                    else:
                        msg = f"MTM QUOTE INVALID: Price for active position {sym} returned 0.0 and no stop-loss defined. Failing closed."
                        print(f"🚨 [RMS BLOCKED] {msg}")
                        return False, msg

                if curr_price <= 0.0:
                    msg = f"MTM QUOTE INVALID: Price for active position {sym} returned {curr_price}. Failing closed to prevent unmonitored risk."
                    print(f"🚨 [RMS BLOCKED] {msg}")
                    return False, msg

                unrealized_pnl += (curr_price - entry) * qty

            total_day_pnl = round(self.realized_daily_pnl + unrealized_pnl, 2)
        else:
            total_day_pnl = round(self.realized_daily_pnl, 2)

        if total_day_pnl <= -self.max_daily_loss:
            self.kill_switch_triggered = True
            self.kill_reason = f"Total day PnL (INR {total_day_pnl:+,.2f} = Realized {self.realized_daily_pnl:+,.2f} + MTM {unrealized_pnl:+,.2f}) breached loss limit (-INR {self.max_daily_loss:,.2f})"
            self._save_daily_state()
            print(f"\n🚨 [RMS KILL-SWITCH ACTIVATED] {self.kill_reason}!")
            return False, f"KILL-SWITCH TRIGGERED: {self.kill_reason}"

        return (
            True,
            f"Risk OK: Total Day PnL is INR {total_day_pnl:+,.2f} (Realized: {self.realized_daily_pnl:+,.2f}, MTM: {unrealized_pnl:+,.2f}).",
        )

    def validate_new_order(
        self,
        symbol: str,
        transaction_type: str,
        quantity: int,
        price: float,
        stop_loss_price: float | None = None,
        available_margin: float = 0.0,
        deployed_capital: float = 0.0,
        active_positions: dict[str, Any] | None = None,
        current_prices: dict[str, float] | None = None,
        kite_client: Any | None = None,
        product: str = "MIS",
        max_risk_per_trade: float | None = None,
    ) -> tuple[bool, str]:
        """
        Validates an incoming order against RMS rules before transmission.
        Performs atomic pre-trade verification of cumulative daily loss and live MTM risk.
        """
        self._load_daily_state()

        # Reduce-Only Exception: SELL orders must ALWAYS be permitted to allow flattening and exits
        if transaction_type.upper() == "SELL":
            return True, "SELL / Exit order approved (Reduce-Only)."

        if self.kill_switch_triggered:
            return False, f"Order rejected: Kill-switch is active ({self.kill_reason})."

        # Pre-Trade Atomic Daily Loss & MTM Check
        if product.upper() == "CNC":
            from src.swing.portfolio_manager import SwingPortfolioManager

            spm = SwingPortfolioManager(mode=self.mode)
            today_str = datetime.now(IST).strftime("%Y-%m-%d")
            history = spm.load_trade_history()
            realized_today = sum(
                float(t.get("net_pnl", 0.0))
                for t in history
                if str(t.get("exit_date", "")).startswith(today_str)
            )
            portfolio = active_positions if active_positions is not None else spm.load_portfolio()
            unrealized = 0.0
            prices = current_prices or {}
            for sym, pos in portfolio.items():
                qty = int(pos.get("quantity", 0))
                entry = float(pos.get("entry_price", 0.0))
                cmp_p = prices.get(sym, entry)
                unrealized += (cmp_p - entry) * qty
            total_day_pnl = round(realized_today + unrealized, 2)
            max_swing_loss = getattr(config, "SWING_MAX_DAILY_LOSS", 3000.0)
            if total_day_pnl <= -max_swing_loss:
                return (
                    False,
                    f"Order rejected: Pre-trade swing daily loss check failed ({total_day_pnl:+,.2f} <= -{max_swing_loss:,.2f}).",
                )
        else:
            loss_ok, loss_msg = self.check_daily_loss(
                active_positions=active_positions,
                current_prices=current_prices,
                kite_client=kite_client,
            )
            if not loss_ok:
                return (
                    False,
                    f"Order rejected: Pre-trade live daily loss check failed ({loss_msg}).",
                )

        # 1. Quantity check (strictly > 0)
        if quantity <= 0:
            return (
                False,
                f"Order rejected: Quantity ({quantity}) must be strictly greater than 0.",
            )

        # 2. Price check
        if price <= 0:
            return (
                False,
                f"Order rejected: Price ({price}) must be strictly greater than 0.",
            )

        # 3. Stop-loss validation (Blocker #5: mandatory and strictly below buy price)
        if transaction_type.upper() == "BUY":
            if stop_loss_price is None or stop_loss_price <= 0:
                return (
                    False,
                    "Order rejected: Stop-loss price must be provided and > 0 for BUY orders.",
                )
            if stop_loss_price >= price:
                return (
                    False,
                    f"Order rejected: Stop-loss price (₹{stop_loss_price:.2f}) must be strictly less than buy price (₹{price:.2f}).",
                )

            per_share_risk = price - stop_loss_price
            total_trade_risk = per_share_risk * quantity
            effective_max_risk = (
                max_risk_per_trade if max_risk_per_trade is not None else self.max_risk_per_trade
            )
            if product.upper() == "CNC" and max_risk_per_trade is None:
                # Swing orders use segregated delivery allocation risk rather than intraday per-trade cap
                effective_max_risk = max(
                    self.max_risk_per_trade,
                    config.SWING_CAPITAL_BUDGET
                    * config.SWING_MAX_ALLOCATION_PER_STOCK
                    * config.SWING_STOP_LOSS_PCT,
                )
            elif product.upper() == "MIS" and config.MAX_OPEN_POSITIONS == 1:
                # When trading only one stock intraday, allow whole-margin sizing up to calibrated single-trade risk limit
                effective_max_risk = max(self.max_risk_per_trade, 1000.0)
            if total_trade_risk > effective_max_risk:
                return False, (
                    f"Order rejected: Trade risk INR {total_trade_risk:,.2f} exceeds "
                    f"maximum allowed risk per trade INR {effective_max_risk:,.2f}."
                )
        elif transaction_type.upper() == "SELL":
            if stop_loss_price is not None and stop_loss_price <= price:
                return (
                    False,
                    f"Order rejected: Stop-loss price (₹{stop_loss_price:.2f}) must be strictly greater than sell price (₹{price:.2f}).",
                )

        # 4. Daily Budget check
        order_cost = price * quantity
        if transaction_type.upper() == "BUY":
            budget_limit = (
                getattr(config, "SWING_CAPITAL_BUDGET", 100000.0)
                if product.upper() == "CNC"
                else self.daily_budget
            )
            if (deployed_capital + order_cost) > budget_limit:
                return False, (
                    f"Order rejected: Order cost (INR {order_cost:,.2f}) + deployed capital "
                    f"(INR {deployed_capital:,.2f}) exceeds budget of INR {budget_limit:,.2f}."
                )

        # 5. Live Margin check for LIVE mode (Blocker #5: guard against non-positive available margin)
        if self.mode == "LIVE" and transaction_type.upper() == "BUY":
            if available_margin <= 0:
                return (
                    False,
                    f"Order rejected: Available live equity margin is zero or negative (INR {available_margin:,.2f}).",
                )
            if order_cost > available_margin:
                return False, (
                    f"Order rejected: Required order cost (INR {order_cost:,.2f}) exceeds "
                    f"available live margin (INR {available_margin:,.2f})."
                )

        return True, "RMS checks passed."


# Domain alias
IntradayRiskManager = RiskManager
