"""
Deterministic Pre-Trade Risk & Compliance Gateway.

Provides a unified, deterministic pre-trade evaluation service that validates
all regulatory, exchange, sector, margin, daily loss, and MTM limits
before any order intent is submitted to the broker.
"""

from dataclasses import dataclass
from typing import Any

import pytz

from src.common import config
from src.common.events import is_corporate_action_blackout

IST = pytz.timezone("Asia/Kolkata")


@dataclass
class OrderIntent:
    symbol: str
    transaction_type: str  # BUY or SELL
    quantity: int
    price: float
    stop_loss_price: float | None = None
    target_price: float | None = None
    product: str = "MIS"  # MIS or CNC
    exchange: str = "NSE"
    order_type: str = "MARKET"  # MARKET or LIMIT
    sector: str = ""
    conviction_score: float = 0.0
    reason: str = ""
    idempotency_key: str = ""


class PreTradeValidator:
    """
    Unified pre-trade gateway separating signal generation from order execution.
    Produces an approved order intent or explicit fail-closed rejection.
    """

    def __init__(
        self, mode: str = config.TRADING_MODE, kite_client: Any = None, risk_manager: Any = None
    ):
        self.mode = mode.upper()
        self.kite = kite_client
        self.risk_manager = risk_manager
        self.max_sector_allocation = config.MAX_SECTOR_ALLOCATION
        self.max_open_positions = config.MAX_OPEN_POSITIONS
        self.max_daily_trades = config.MAX_DAILY_TRADES

    def validate_intent(
        self,
        intent: OrderIntent,
        active_positions: dict[str, Any] | None = None,
        sector_counts: dict[str, int] | None = None,
        active_conglomerates: set[str] | None = None,
        conglomerate_group: str | None = None,
        current_prices: dict[str, float] | None = None,
        available_margin: float | None = None,
        deployed_capital: float = 0.0,
        trades_today_count: int = 0,
    ) -> tuple[bool, str]:
        """
        Executes strict, deterministic pre-trade validation:
        1. Reduce-Only bypass for SELL exits.
        2. Sector governance (fails closed on unmapped sector).
        3. Sector exposure cap.
        4. Conglomerate correlation cap.
        5. Corporate action blackout (fails closed on unverified/missing calendar).
        6. Live daily loss & MTM risk hurdle.
        7. Margin & sizing sanity.
        """
        clean_side = intent.transaction_type.upper().strip()

        # Rule 1: Reduce-Only Exemption for exits
        if clean_side == "SELL":
            return True, "SELL / Exit approved (Reduce-Only)."

        # Rule 1b: Daily Trade Limit (Strictly max 1 trade per day for Intraday MIS to eliminate flat brokerage churning; Swing CNC entries are governed by swing.max_positions)
        intent_product = (getattr(intent, "product", None) or "MIS").upper().strip()
        if intent_product == "MIS":
            if clean_side == "BUY" and trades_today_count >= self.max_daily_trades:
                return (
                    False,
                    f"Daily Trade Cap Veto: Today's intraday trade limit ({self.max_daily_trades}) reached. No further entries allowed today.",
                )

        # Rule 2: Complete Sector Mapping Requirement (No silent 'General' catch-all)
        clean_sec = intent.sector.strip()
        if not clean_sec or clean_sec == "General":
            return (
                False,
                f"Sector Governance Veto: Unmapped sector for {intent.symbol}. Complete sector mapping required.",
            )

        # Rule 2b: Sector Whitelist / Blacklist Governance
        if clean_sec in config.SECTOR_BLACKLIST:
            return (
                False,
                f"Sector Blacklist Veto: Sector '{clean_sec}' is blacklisted from intraday trading.",
            )
        if config.SECTOR_WHITELIST and clean_sec not in config.SECTOR_WHITELIST:
            return (
                False,
                f"Sector Whitelist Veto: Sector '{clean_sec}' is not in allowed sector whitelist.",
            )

        # Rule 3: Sector Concentration Limit (Requires explicit sector_counts context)
        if sector_counts is None:
            return (
                False,
                f"Sector Governance Veto: Missing sector counts context for {intent.symbol}. Failing closed.",
            )
        current_sec_count = sector_counts.get(clean_sec, 0)
        if current_sec_count >= self.max_sector_allocation:
            return (
                False,
                f"Sector Concentration Limit: {clean_sec} already has {current_sec_count} active position(s) (Cap: {self.max_sector_allocation}).",
            )

        # Rule 4: Conglomerate Group Concentration Limit (Max 1 per corporate group)
        if conglomerate_group and active_conglomerates:
            if conglomerate_group in active_conglomerates:
                return (
                    False,
                    f"Conglomerate Group Cluster Veto: Active position already held in {conglomerate_group}.",
                )

        # Rule 5: Corporate Action / Earnings Blackout (T-1 to T+1) — Fail Closed
        is_corp_blackout, corp_status, corp_reason = is_corporate_action_blackout(
            intent.symbol, mode=self.mode
        )
        if corp_status == "FAILED":
            return (
                False,
                f"Corporate Action Data Failure: Unable to verify earnings/corporate action calendar for {intent.symbol}. Failing closed.",
            )
        if is_corp_blackout:
            return False, f"Event Blackout: {intent.symbol} in {corp_reason}."

        # Rule 6: Sizing & Price Sanity
        if intent.quantity <= 0:
            return False, f"Sizing Error: Quantity {intent.quantity} must be strictly > 0."
        if intent.price <= 0:
            return False, f"Pricing Error: Price ₹{intent.price} must be strictly > 0."

        if intent.stop_loss_price is None or intent.stop_loss_price <= 0:
            return False, "Stop-Loss Error: Mandatory stop-loss price must be provided and > 0."
        if intent.stop_loss_price >= intent.price:
            return (
                False,
                f"Stop-Loss Error: SL ₹{intent.stop_loss_price:.2f} must be strictly below buy price ₹{intent.price:.2f}.",
            )

        # Determine verified live available margin
        eff_margin = available_margin
        if (eff_margin is None or eff_margin <= 0.0) and self.mode == "LIVE":
            if self.kite is not None:
                try:
                    margins = self.kite.margins(segment="equity")
                    net_m = float(margins.get("net", 0.0))
                    live_bal = float(margins.get("available", {}).get("live_balance", 0.0))
                    eff_margin = net_m if net_m > 0 else live_bal
                except Exception:
                    eff_margin = 0.0
            else:
                eff_margin = 0.0
        elif eff_margin is None:
            eff_margin = 999999.0

        # Rule 7: Risk Manager Verification (Daily Loss, MTM, and Capital checks)
        # Intraday MIS trades go through RiskManager.validate_new_order.
        # Swing CNC trades are governed by dedicated SwingPortfolioManager, dedicated swing budget, and swing caps.
        if self.risk_manager is not None and intent_product != "CNC":
            allowed, msg = self.risk_manager.validate_new_order(
                symbol=intent.symbol,
                transaction_type=intent.transaction_type,
                quantity=intent.quantity,
                price=intent.price,
                stop_loss_price=intent.stop_loss_price,
                available_margin=eff_margin,
                deployed_capital=deployed_capital,
                active_positions=active_positions,
                current_prices=current_prices,
                kite_client=self.kite,
                product=intent.product,
            )
            if not allowed:
                return False, f"RMS Pre-Trade Rejection: {msg}"
        elif intent_product == "CNC" and clean_side == "BUY":
            order_cost = intent.price * intent.quantity
            swing_budget = getattr(config, "SWING_CAPITAL_BUDGET", 20000.0)
            if (deployed_capital + order_cost) > swing_budget * 1.05:
                return (
                    False,
                    f"Swing Budget Veto: Order cost INR {order_cost:,.2f} + deployed INR {deployed_capital:,.2f} exceeds dedicated swing budget INR {swing_budget:,.2f}.",
                )

        return True, "Pre-Trade Intent Approved."
