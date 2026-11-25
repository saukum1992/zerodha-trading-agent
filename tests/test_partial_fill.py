import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import src.common.order_manager
import src.intraday.agent
import src.intraday.risk_manager
from src.common.order_manager import OrderManager


class MockPartialFillKite:
    """Mock Kite client for testing partial fills and auto-flatten behavior."""

    def __init__(self):
        self.orders_placed: list[dict] = []
        self.orders_cancelled: list[dict] = []
        self.order_history_status = "CANCELLED"
        self.filled_quantity = 4
        self.average_price = 1005.0
        self.EXCHANGE_NSE = "NSE"
        self.TRANSACTION_TYPE_BUY = "BUY"
        self.TRANSACTION_TYPE_SELL = "SELL"
        self.PRODUCT_MIS = "MIS"
        self.PRODUCT_CNC = "CNC"
        self.ORDER_TYPE_MARKET = "MARKET"
        self.ORDER_TYPE_LIMIT = "LIMIT"
        self.ORDER_TYPE_SL = "SL"
        self.VARIETY_REGULAR = "regular"
        self.VALIDITY_DAY = "DAY"

    def quote(self, symbols):
        if isinstance(symbols, str):
            symbols = [symbols]
        return {
            s: {
                "last_price": 1000.0,
                "lower_circuit_limit": 900.0,
                "upper_circuit_limit": 1100.0,
            }
            for s in symbols
        }

    def margins(self, segment="equity"):
        return {"net": 100000.0, "available": {"live_balance": 100000.0}}

    def positions(self):
        return {"net": [{"tradingsymbol": "INFY", "product": "MIS", "quantity": 10}]}

    def orders(self):
        return []

    def place_order(self, **kwargs):
        self.orders_placed.append(kwargs)
        return f"ORD_MOCK_{len(self.orders_placed)}"

    def cancel_order(self, **kwargs):
        self.orders_cancelled.append(kwargs)
        return True

    def modify_order(self, **kwargs):
        return True

    def order_history(self, order_id):
        return [
            {
                "order_id": order_id,
                "status": self.order_history_status,
                "filled_quantity": self.filled_quantity,
                "average_price": self.average_price,
            }
        ]


class TestSideAwarePartialFill(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.TemporaryDirectory()
        cls.temp_path = Path(cls.test_dir.name)
        cls.orig_om_data = src.common.order_manager.DATA_DIR
        cls.orig_agent_data = src.intraday.agent.DATA_DIR
        cls.orig_rm_data = src.intraday.risk_manager.DATA_DIR
        src.common.order_manager.DATA_DIR = cls.temp_path
        src.intraday.agent.DATA_DIR = cls.temp_path
        src.intraday.risk_manager.DATA_DIR = cls.temp_path

    @classmethod
    def tearDownClass(cls):
        src.common.order_manager.DATA_DIR = cls.orig_om_data
        src.intraday.agent.DATA_DIR = cls.orig_agent_data
        src.intraday.risk_manager.DATA_DIR = cls.orig_rm_data
        cls.test_dir.cleanup()

    def setUp(self):
        self.p_mode = patch("src.common.config.TRADING_MODE", "LIVE")
        self.p_mode.start()
        self.addCleanup(self.p_mode.stop)
        self.mock_kite = MockPartialFillKite()
        self.om = OrderManager(mode="LIVE", kite_client=self.mock_kite)
        self.om.orders_today_count = 0
        if self.om.risk_manager:
            self.om.risk_manager.orders_today_count = 0
        self.om.pre_trade_validator.validate_intent = MagicMock(return_value=(True, "Approved"))

    @patch("time.sleep", return_value=None)
    def test_sell_partial_fill_never_places_second_sell(self, _mock_sleep):
        """
        Verify that when a SELL exit partially fills (e.g. 4/10 shares) and is cancelled,
        OrderManager returns status='partial' and NEVER places an accidental second SELL.
        """
        self.mock_kite.filled_quantity = 4
        self.mock_kite.average_price = 1005.0

        res = self.om.place_order(
            symbol="INFY",
            transaction_type="SELL",
            quantity=10,
            price=1000.0,
            product="MIS",
            idempotency_key="TEST_EXIT_1",
        )

        self.assertEqual(res.get("status"), "partial")
        self.assertEqual(res.get("quantity"), 4)
        self.assertEqual(res.get("remaining_quantity"), 6)
        self.assertEqual(res.get("price"), 1005.0)

        # Confirm only ONE place_order call occurred on broker (the initial SELL)
        self.assertEqual(len(self.mock_kite.orders_placed), 1)
        self.assertEqual(self.mock_kite.orders_placed[0]["transaction_type"], "SELL")
        self.assertEqual(self.mock_kite.orders_placed[0]["quantity"], 10)

    @patch("time.sleep", return_value=None)
    def test_buy_partial_fill_auto_flattens_immediately(self, _mock_sleep):
        """
        Verify that when a BUY order partially fills and is cancelled,
        OrderManager auto-flattens by selling the filled shares immediately.
        """
        self.mock_kite.positions = MagicMock(return_value={"net": []})
        self.mock_kite.filled_quantity = 3
        self.mock_kite.average_price = 998.0

        res = self.om.place_order(
            symbol="INFY",
            transaction_type="BUY",
            quantity=10,
            price=1000.0,
            product="MIS",
            idempotency_key="TEST_BUY_1",
        )

        self.assertEqual(res.get("status"), "rejected")
        # 1 BUY order placed + 1 auto-flatten SELL order placed = 2 orders placed
        self.assertEqual(len(self.mock_kite.orders_placed), 2)
        self.assertEqual(self.mock_kite.orders_placed[0]["transaction_type"], "BUY")
        self.assertEqual(self.mock_kite.orders_placed[1]["transaction_type"], "SELL")
        self.assertEqual(self.mock_kite.orders_placed[1]["quantity"], 3)

    @patch("time.sleep", return_value=None)
    def test_agent_monitor_handles_partial_sell_and_rearms_sl(self, _mock_sleep):
        """
        Verify that TradingAgent.monitor_active_positions handles a partial SELL exit:
        - Logs partial closed trade for filled quantity
        - Retains position with remaining quantity
        - Re-arms exchange SL order for remaining quantity
        """
        agent = src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        agent.mode = "LIVE"
        agent.order_manager.mode = "LIVE"
        agent.order_manager.kite = self.mock_kite
        agent.order_manager.pre_trade_validator.validate_intent = MagicMock(
            return_value=(True, "Approved")
        )

        agent.active_positions = {
            "INFY": {
                "symbol": "INFY",
                "entry_time": "2026-11-22 10:00:00",
                "entry_price": 1000.0,
                "quantity": 10,
                "stop_loss": 980.0,
                "target": 1040.0,
                "sl_order_id": "SL_OLD_1",
                "planned_risk": 200.0,
            }
        }

        # Mock place_order to simulate partial SELL execution
        def mock_place_order(**kwargs):
            if kwargs.get("transaction_type") == "SELL":
                return {
                    "status": "partial",
                    "quantity": 4,
                    "remaining_quantity": 6,
                    "price": 1005.0,
                    "order_id": "ORD_PARTIAL_1",
                }
            return {"status": "success", "order_id": "SL_NEW_1"}

        agent.order_manager.place_order = MagicMock(side_effect=mock_place_order)
        agent.order_manager.place_stop_loss_order = MagicMock(return_value="SL_NEW_1")

        # Trigger monitor with price >= target to induce exit
        signals = [{"symbol": "INFY", "price": 1050.0, "signal": 0}]
        agent.monitor_active_positions(signals=signals)

        # Position should still be active with remaining quantity = 6
        self.assertIn("INFY", agent.active_positions)
        self.assertEqual(agent.active_positions["INFY"]["quantity"], 6)
        self.assertEqual(agent.active_positions["INFY"]["sl_order_id"], "SL_NEW_1")
        # SL order re-armed for remaining 6 shares at updated stop loss
        updated_sl = float(agent.active_positions["INFY"]["stop_loss"])
        agent.order_manager.place_stop_loss_order.assert_called_once_with(
            symbol="INFY", quantity=6, trigger_price=updated_sl, product="MIS"
        )


if __name__ == "__main__":
    unittest.main()
