from typing import Dict, Any, Tuple
from src.auth import get_kite_client
from src import config

class RiskManager:
    """
    Risk Management System (RMS) to protect trading capital.
    Blocks orders if risk thresholds are violated.
    """
    def __init__(
        self,
        daily_budget: float = config.DAILY_BUDGET,
        max_daily_loss: float = config.MAX_DAILY_LOSS,
        max_risk_per_trade: float = config.MAX_RISK_PER_TRADE,
        max_open_positions: int = config.MAX_OPEN_POSITIONS
    ):
        self.daily_budget = daily_budget
        self.max_daily_loss = max_daily_loss
        self.max_risk_per_trade = max_risk_per_trade
        self.max_open_positions = max_open_positions
        self.kill_switch_triggered = False
        self.realized_daily_pnl = 0.0

    def record_trade_result(self, net_pnl: float):
        """
        Records realized net P&L from a closed trade.
        Triggers kill-switch if cumulative realized day loss breaches max_daily_loss.
        """
        self.realized_daily_pnl += net_pnl
        if self.realized_daily_pnl <= -self.max_daily_loss:
            self.kill_switch_triggered = True
            print(f"\n🚨 [RMS KILL-SWITCH ACTIVATED] Cumulative realized day loss (INR {self.realized_daily_pnl:,.2f}) reached limit (-INR {self.max_daily_loss:,.2f})!")

    def check_daily_loss(self, kite) -> Tuple[bool, str]:
        """
        Calculates today's MTM (Mark-To-Market) P&L from positions.
        If loss exceeds MAX_DAILY_LOSS, activates kill-switch.
        """
        if self.kill_switch_triggered:
            return False, "KILL-SWITCH ACTIVE: Max daily loss limit already reached today."

        # Check internal realized tracking first
        if self.realized_daily_pnl <= -self.max_daily_loss:
            self.kill_switch_triggered = True
            return False, f"KILL-SWITCH TRIGGERED: Realized loss INR {abs(self.realized_daily_pnl):,.2f} reached limit."

        try:
            positions = kite.positions().get("net", [])
            total_today_pnl = sum(p.get("pnl", 0.0) for p in positions)

            if total_today_pnl <= -self.max_daily_loss:
                self.kill_switch_triggered = True
                return False, (
                    f"KILL-SWITCH TRIGGERED: Today's loss of INR {abs(total_today_pnl):,.2f} "
                    f"exceeds max daily loss limit of INR {self.max_daily_loss:,.2f}."
                )

            return True, f"Risk OK: Current Day PnL is INR {total_today_pnl:+,.2f}."
        except Exception as e:
            # In paper mode or error, check fallback
            return True, f"Risk Check: Realized PnL is INR {self.realized_daily_pnl:+,.2f}."

    def validate_new_order(
        self,
        symbol: str,
        transaction_type: str,
        quantity: int,
        price: float,
        stop_loss_price: float = None,
        available_margin: float = 0.0,
        deployed_capital: float = 0.0
    ) -> Tuple[bool, str]:
        """
        Validates an incoming order against RMS rules before transmission.
        """
        if self.kill_switch_triggered:
            return False, "Order rejected: Kill-switch is active."

        # 1. Quantity check
        if quantity <= 0:
            return False, "Order rejected: Quantity must be greater than 0."

        # 2. Daily Budget check
        order_cost = price * quantity
        if transaction_type.upper() == "BUY":
            if (deployed_capital + order_cost) > self.daily_budget:
                return False, (
                    f"Order rejected: Order cost (INR {order_cost:,.2f}) + deployed capital "
                    f"(INR {deployed_capital:,.2f}) exceeds daily budget of INR {self.daily_budget:,.2f}."
                )

        # 3. Risk per trade check (if stop loss is provided)
        if stop_loss_price and transaction_type.upper() == "BUY":
            per_share_risk = price - stop_loss_price
            if per_share_risk > 0:
                total_trade_risk = per_share_risk * quantity
                if total_trade_risk > self.max_risk_per_trade:
                    return False, (
                        f"Order rejected: Trade risk INR {total_trade_risk:,.2f} exceeds "
                        f"maximum allowed risk per trade INR {self.max_risk_per_trade:,.2f}."
                    )

        # 4. Live Margin check for BUY orders in live mode
        if available_margin > 0 and transaction_type.upper() == "BUY" and order_cost > available_margin:
            return False, (
                f"Order rejected: Required margin (INR {order_cost:,.2f}) exceeds "
                f"available balance (INR {available_margin:,.2f})."
            )

        return True, "RMS checks passed."
