import os
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Optional

from src.auth import get_kite_client
from src import config
from src.execution.risk_manager import RiskManager

PAPER_ORDERS_LOG = Path(__file__).resolve().parent.parent.parent / "data" / "paper_orders.json"
PAPER_ORDERS_LOG.parent.mkdir(parents=True, exist_ok=True)

class OrderManager:
    """
    Unified Order Management System supporting both PAPER and LIVE execution.
    Follows official Kite Connect v3 conventions.
    """
    def __init__(self, mode: str = config.TRADING_MODE):
        self.mode = mode.upper()
        self.kite = get_kite_client()
        self.risk_manager = RiskManager()
        self._load_paper_orders()

    def _load_paper_orders(self):
        if PAPER_ORDERS_LOG.exists():
            try:
                with open(PAPER_ORDERS_LOG, "r") as f:
                    self.paper_orders = json.load(f)
            except Exception:
                self.paper_orders = []
        else:
            self.paper_orders = []

    def _save_paper_orders(self):
        with open(PAPER_ORDERS_LOG, "w") as f:
            json.dump(self.paper_orders, f, indent=2, default=str)

    def place_order(
        self,
        symbol: str,
        transaction_type: str, # BUY or SELL
        quantity: int,
        order_type: str = "MARKET", # MARKET or LIMIT
        price: Optional[float] = None,
        product: str = "MIS", # MIS (intraday) or CNC (delivery)
        exchange: str = "NSE",
        stop_loss_price: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Places order in either PAPER mode (simulation) or LIVE mode (Zerodha Kite).
        """
        # Fetch current available cash / collateral margin for risk checks
        available_margin = 0.0
        try:
            margins = self.kite.margins(segment="equity")
            available_margin = float(margins.get("net", margins.get("available", {}).get("live_balance", 0.0)))
        except Exception:
            pass

        # Estimate execution price if MARKET
        exec_price = price
        if not exec_price or exec_price <= 0:
            try:
                quote = self.kite.quote(f"{exchange}:{symbol}")
                exec_price = quote.get(f"{exchange}:{symbol}", {}).get("last_price", 0.0)
            except Exception:
                exec_price = 100.0 # Fallback test price

        # Calculate currently deployed capital across open positions
        deployed_capital = 0.0
        try:
            positions_file = Path(__file__).resolve().parent.parent.parent / "data" / "active_positions.json"
            if positions_file.exists():
                with open(positions_file, "r") as f:
                    pos_data = json.load(f)
                    deployed_capital = sum(p.get("quantity", 0) * p.get("entry_price", 0.0) for p in pos_data.values())
        except Exception:
            pass

        # 1. Run RMS checks
        allowed, msg = self.risk_manager.validate_new_order(
            symbol=symbol,
            transaction_type=transaction_type,
            quantity=quantity,
            price=exec_price,
            stop_loss_price=stop_loss_price,
            available_margin=available_margin if self.mode == "LIVE" else 999999.0,
            deployed_capital=deployed_capital
        )

        if not allowed:
            print(f"[RMS BLOCKED] {msg}")
            return {"status": "rejected", "reason": msg}

        # 2. Execution Routing
        if self.mode == "PAPER":
            # Simulate order placement
            order_id = f"PAPER_{uuid.uuid4().hex[:10].upper()}"
            simulated_order = {
                "order_id": order_id,
                "timestamp": datetime.now().isoformat(),
                "mode": "PAPER",
                "symbol": symbol,
                "exchange": exchange,
                "transaction_type": transaction_type.upper(),
                "order_type": order_type.upper(),
                "product": product.upper(),
                "quantity": quantity,
                "filled_quantity": quantity,
                "average_price": round(exec_price, 2),
                "status": "COMPLETE"
            }
            self.paper_orders.append(simulated_order)
            self._save_paper_orders()

            print("\n" + "=" * 55)
            print(f"📝 [PAPER TRADE EXECUTED] Order ID: {order_id}")
            print(f"   {transaction_type.upper()} {quantity}x {symbol} @ ₹{exec_price:,.2f} ({product})")
            print("=" * 55)
            return {"status": "success", "order_id": order_id, "mode": "PAPER", "price": exec_price}

        elif self.mode == "LIVE":
            # Real order via Kite Connect SDK constants
            print(f"\n⚠️ [LIVE ORDER] Submitting REAL ORDER to Zerodha {exchange}...")
            
            # Map SDK string constants
            sdk_variety = self.kite.VARIETY_REGULAR
            sdk_exchange = getattr(self.kite, f"EXCHANGE_{exchange.upper()}", self.kite.EXCHANGE_NSE)
            sdk_trans_type = getattr(self.kite, f"TRANSACTION_TYPE_{transaction_type.upper()}")
            sdk_product = getattr(self.kite, f"PRODUCT_{product.upper()}")
            sdk_order_type = getattr(self.kite, f"ORDER_TYPE_{order_type.upper()}")

            order_id = self.kite.place_order(
                variety=sdk_variety,
                exchange=sdk_exchange,
                tradingsymbol=symbol.upper(),
                transaction_type=sdk_trans_type,
                quantity=quantity,
                product=sdk_product,
                order_type=sdk_order_type,
                price=price if order_type.upper() == "LIMIT" else None,
                validity=self.kite.VALIDITY_DAY
            )
            print(f"✅ Real order placed successfully! Zerodha Order ID: {order_id}")

            # Place exchange-side Stop-Loss (SL-M) order immediately
            sl_order_id = None
            if transaction_type.upper() == "BUY" and stop_loss_price:
                try:
                    sl_order_id = self.kite.place_order(
                        variety=self.kite.VARIETY_REGULAR,
                        exchange=sdk_exchange,
                        tradingsymbol=symbol.upper(),
                        transaction_type=self.kite.TRANSACTION_TYPE_SELL,
                        quantity=quantity,
                        product=sdk_product,
                        order_type=self.kite.ORDER_TYPE_SL_M,
                        trigger_price=round(stop_loss_price, 1),
                        validity=self.kite.VALIDITY_DAY
                    )
                    print(f"🛡️ [Exchange SL Registered] Zerodha Stop-Loss Order ID: {sl_order_id} @ Trigger: ₹{stop_loss_price:,.2f}")
                except Exception as e:
                    print(f"[Warning] Could not place exchange SL-M order: {e}")

            return {
                "status": "success", 
                "order_id": order_id, 
                "sl_order_id": sl_order_id,
                "mode": "LIVE"
            }

    def cancel_order(self, order_id: str) -> bool:
        """Cancels an open order on the exchange."""
        if not order_id:
            return False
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
        """Modifies trigger price of an existing exchange SL-M order."""
        if not order_id:
            return False
        if self.mode == "LIVE":
            try:
                self.kite.modify_order(
                    variety=self.kite.VARIETY_REGULAR,
                    order_id=order_id,
                    trigger_price=round(new_trigger_price, 1),
                    order_type=self.kite.ORDER_TYPE_SL_M
                )
                print(f"🛡️ [Exchange SL Modified] Order {order_id} trigger price updated to ₹{new_trigger_price:,.2f}")
                return True
            except Exception as e:
                print(f"[Warning] Failed to modify exchange SL order {order_id}: {e}")
                return False
        return True

    def get_orders(self) -> list:
        """Retrieves daily order book."""
        if self.mode == "PAPER":
            return self.paper_orders
        else:
            return self.kite.orders()

    def square_off_all_mis(self) -> list:
        """
        Emergency square-off for all open intraday (MIS) positions.
        """
        print(f"[{self.mode}] Squaring off all open intraday positions...")
        if self.mode == "PAPER":
            print("Paper mode: All simulated open positions marked as squared off.")
            return []

        positions = self.kite.positions().get("net", [])
        closed_orders = []
        for pos in positions:
            if pos["product"] == "MIS" and pos["quantity"] != 0:
                qty = abs(pos["quantity"])
                side = "SELL" if pos["quantity"] > 0 else "BUY"
                print(f"Squaring off {pos['tradingsymbol']}: {side} {qty}")
                res = self.place_order(
                    symbol=pos["tradingsymbol"],
                    transaction_type=side,
                    quantity=qty,
                    order_type="MARKET",
                    product="MIS"
                )
                closed_orders.append(res)
        return closed_orders
