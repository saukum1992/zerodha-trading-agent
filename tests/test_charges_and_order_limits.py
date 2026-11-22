import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import src.common.order_manager
import src.intraday.agent
import src.intraday.risk_manager
import src.swing.portfolio_manager
from src.common.indicators import calculate_indian_market_charges
from src.common.order_manager import OrderManager
from src.intraday.agent import TradingAgent
from src.swing.portfolio_manager import calculate_indian_delivery_charges


class MockOrderClient:
    def __init__(self):
        self.orders_list: list[dict] = []
        self.placed_calls: list[dict] = []
        self.cancelled_ids: list[str] = []
        self.modified_orders: list[dict] = []
        self.VARIETY_REGULAR = "regular"
        self.ORDER_TYPE_SL = "SL"

    def place_order(self, **kwargs):
        self.placed_calls.append(kwargs)
        return f"ORD_{len(self.placed_calls)}"

    def cancel_order(self, variety, order_id):
        self.cancelled_ids.append(order_id)
        return order_id

    def modify_order(self, **kwargs):
        self.modified_orders.append(kwargs)
        return kwargs.get("order_id")


class TestChargesAndOrderLimits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.TemporaryDirectory()
        cls.temp_path = Path(cls.test_dir.name)

        cls.orig_om_data = src.common.order_manager.DATA_DIR
        cls.orig_agent_data = src.intraday.agent.DATA_DIR
        cls.orig_rm_data = src.intraday.risk_manager.DATA_DIR
        cls.orig_spm_data = src.swing.portfolio_manager.DATA_DIR

        src.common.order_manager.DATA_DIR = cls.temp_path
        src.intraday.agent.DATA_DIR = cls.temp_path
        src.intraday.risk_manager.DATA_DIR = cls.temp_path
        src.swing.portfolio_manager.DATA_DIR = cls.temp_path

    @classmethod
    def tearDownClass(cls):
        src.common.order_manager.DATA_DIR = cls.orig_om_data
        src.intraday.agent.DATA_DIR = cls.orig_agent_data
        src.intraday.risk_manager.DATA_DIR = cls.orig_rm_data
        src.swing.portfolio_manager.DATA_DIR = cls.orig_spm_data
        cls.test_dir.cleanup()

    def setUp(self):
        # Reset timestamps and counts before each test
        OrderManager._order_call_timestamps.clear()

    def test_intraday_charges_include_sebi_fees_in_gst(self):
        """
        Validates that SEBI turnover fees are included in the GST base for intraday:
        GST = 18% of (brokerage + exchange_charges + sebi_charges).
        """
        buy_p = 1000.0
        sell_p = 1010.0
        qty = 100
        charges = calculate_indian_market_charges(buy_p, sell_p, qty)

        brokerage = charges["brokerage"]
        exchange = charges["exchange_charges"]
        sebi = charges["sebi_charges"]
        expected_gst = round((brokerage + exchange + sebi) * 0.18, 2)

        self.assertEqual(charges["gst"], expected_gst)
        # Verify SEBI charges are > 0 and contributed to GST
        self.assertGreater(sebi, 0.0)
        gst_without_sebi = round((brokerage + exchange) * 0.18, 2)
        # Turnover is 201,000 -> sebi = 0.20 -> (40.0 + 5.97 + 0.20)*0.18 = 8.3106 -> 8.31
        # Without sebi: (40.0 + 5.97)*0.18 = 8.2746 -> 8.27
        self.assertNotEqual(charges["gst"], gst_without_sebi)

    def test_delivery_charges_pinned_against_zerodha_calculator(self):
        """
        Pins delivery equity (CNC) charges against a hand-computed Zerodha calculator example:
          Buy: 10 shares @ ₹1,000.00 (Turnover: ₹10,000.00)
          Sell: 10 shares @ ₹1,100.00 (Turnover: ₹11,000.00)
          Total Turnover: ₹21,000.00
          Brokerage: ₹0.00
          STT (0.1% buy + 0.1% sell): ₹21.00
          Exchange Txn Charges (0.00297% NSE): ₹0.62
          SEBI Charges (₹10/crore): ₹0.02
          GST (18% on Brokerage + Exchange + SEBI): ₹0.12
          Stamp Duty (0.015% on Buy): ₹1.50
          DP Charges (₹13.50 + 18% GST): ₹15.93
          Total Statutory + Zerodha Charges: ₹39.19
        """
        charges = calculate_indian_delivery_charges(
            buy_price=1000.0, sell_price=1100.0, quantity=10
        )

        self.assertEqual(charges["brokerage"], 0.0)
        self.assertEqual(charges["stt"], 21.00)
        self.assertEqual(charges["exchange_charges"], 0.62)
        self.assertEqual(charges["sebi_charges"], 0.02)
        self.assertEqual(charges["gst"], 0.12)
        self.assertEqual(charges["stamp_duty"], 1.50)
        self.assertEqual(charges["dp_charges"], 15.93)
        self.assertEqual(charges["total_charges"], 39.19)

    def test_delivery_buy_only_has_no_dp_charges(self):
        """Validates that DP charges apply only upon selling shares, not on buy."""
        charges = calculate_indian_delivery_charges(buy_price=1000.0, sell_price=0.0, quantity=10)
        self.assertEqual(charges["dp_charges"], 0.0)

    def test_signal_column_case_sensitivity_fallback(self):
        """
        Verifies that monitor_active_positions reads strategy column 'signal'
        (lowercase) correctly in the fallback holding calculation.
        """
        agent = TradingAgent(mode="TEST")
        agent.active_positions = {
            "INFY": {
                "symbol": "INFY",
                "entry_price": 1000.0,
                "quantity": 10,
                "stop_loss": 980.0,
                "target": 1050.0,
                "trailing_stop": 980.0,
                "highest_price": 1000.0,
            }
        }

        # Mock strategy.generate_signals to return a DataFrame with lowercase 'signal' column
        mock_df = pd.DataFrame(
            {
                "Open": [1000.0] * 5,
                "High": [1010.0] * 5,
                "Low": [990.0] * 5,
                "Close": [1005.0] * 5,
                "signal": [0, 0, 0, -1, -1],  # SELL exit signal on -2 and -1 bars
            }
        )

        with patch("src.common.data_loader.get_historical_candles", return_value=mock_df):
            with patch.object(agent.strategy, "generate_signals", return_value=mock_df):
                with patch(
                    "src.common.indicators.calculate_atr",
                    return_value=pd.Series([5.0] * 5),
                ):
                    with patch.object(agent, "_record_closed_trade", return_value=None):
                        with patch(
                            "src.intraday.agent.send_telegram_alert",
                            return_value=None,
                        ):
                            with patch.object(
                                agent.order_manager,
                                "get_quotes",
                                return_value={"NSE:INFY": {"last_price": 1005.0}},
                            ):
                                # monitor with signals=[] to trigger fallback holding signal fetch
                                remaining_positions = agent.monitor_active_positions(signals=[])
                                # Fallback holding calculation must read signal = -1 and exit
                                self.assertEqual(remaining_positions, 0)
                                self.assertEqual(len(agent.active_positions), 0)

    def test_orders_today_count_covers_cancels_and_modifies(self):
        """
        Validates that orders_today_count tracks all order operations:
        places, cancels, and modifies.
        """
        om = OrderManager(mode="TEST")
        om.orders_today_count = 0

        # 1. Place simulated order
        om.place_order(
            symbol="INFY",
            transaction_type="BUY",
            quantity=10,
            price=1000.0,
            stop_loss_price=980.0,
            product="MIS",
        )
        self.assertEqual(om.orders_today_count, 1)

        # 2. Cancel order
        om.cancel_order("ORD_1")
        self.assertEqual(om.orders_today_count, 2)

        # 3. Modify stop-loss
        om.modify_stop_loss("ORD_2", 990.0)
        self.assertEqual(om.orders_today_count, 3)

    def test_rate_limiter_throttles_within_kite_limits(self):
        """
        Validates that _record_order_call throttles and enforces Kite's
        per-second rate limit (max 10 requests / second).
        """
        om = OrderManager(mode="TEST")
        om.orders_today_count = 0
        OrderManager._order_call_timestamps.clear()

        # Place 10 fast simulated calls
        for _ in range(10):
            om._record_order_call()
        self.assertEqual(len(OrderManager._order_call_timestamps), 10)

        # The 11th call within the same second must be throttled by ~0.05-1.0s
        t_before = time.time()
        om._record_order_call()
        t_after = time.time()

        self.assertGreaterEqual(t_after - t_before, 0.04)
        self.assertEqual(om.orders_today_count, 11)


if __name__ == "__main__":
    unittest.main()
