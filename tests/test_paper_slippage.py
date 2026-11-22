import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import src.common.config
import src.common.order_manager
import src.intraday.agent
import src.intraday.risk_manager
from src.common.indicators import calculate_indian_market_charges
from src.common.order_manager import OrderManager, snap_to_tick
from src.intraday.agent import TradingAgent


class TestPaperSlippageAndFriction(unittest.TestCase):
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
        for f in self.temp_path.glob("*.json"):
            try:
                f.unlink()
            except Exception:
                pass

    def test_paper_fill_prices_slipped_and_snapped_to_tick(self):
        """
        Verify that BUY orders slip upward and SELL orders slip downward,
        with each execution price snapped to NSE ₹0.05 tick size.
        """
        om = OrderManager(mode="TEST")
        om.pre_trade_validator.validate_intent = MagicMock(return_value=(True, "Approved"))

        with patch.object(src.common.config, "PAPER_SLIPPAGE_PCT", 0.0005):
            # 1. BUY: 1000.0 -> 1000.0 * 1.0005 = 1000.50
            buy_res = om.place_order(
                symbol="INFY",
                transaction_type="BUY",
                quantity=10,
                price=1000.0,
                product="MIS",
            )
            expected_buy = snap_to_tick(1000.0 * 1.0005)
            self.assertEqual(buy_res["status"], "success")
            self.assertEqual(buy_res["price"], expected_buy)
            self.assertEqual(buy_res["price"], 1000.50)

            # 2. SELL: 1000.0 -> 1000.0 * 0.9995 = 999.50
            sell_res = om.place_order(
                symbol="INFY",
                transaction_type="SELL",
                quantity=10,
                price=1000.0,
                product="MIS",
            )
            expected_sell = snap_to_tick(1000.0 * 0.9995)
            self.assertEqual(sell_res["status"], "success")
            self.assertEqual(sell_res["price"], expected_sell)
            self.assertEqual(sell_res["price"], 999.50)

    def test_friction_gate_rejects_marginal_trade_with_slippage_included(self):
        """
        Verify that a marginal setup whose expected profit passes 5x statutory charges alone,
        is rejected when 2-way slippage is included in roundtrip friction.
        """
        price = 1000.0
        qty = 50
        statutory = calculate_indian_market_charges(price, price * 1.005, qty)["total_charges"]
        # Without slippage, 5x friction is:
        threshold_without_slip = 5.0 * statutory

        # Let expected profit be slightly above 5x statutory (e.g. threshold_without_slip + 10)
        marginal_profit = threshold_without_slip + 10.0
        target_price = price + (marginal_profit / qty)

        # Slippage: price * qty * 2 * 0.0005 = 1000 * 50 * 0.001 = ₹50.0
        slip_pct = 0.0005
        slippage_cost = price * qty * 2.0 * slip_pct
        friction_with_slip = statutory + slippage_cost

        # Confirm math: profit passes without slippage but fails with slippage
        self.assertGreaterEqual(marginal_profit, threshold_without_slip)
        self.assertLess(marginal_profit, 5.0 * friction_with_slip)

        agent = TradingAgent(mode="TEST")
        agent.calculate_conviction_score = MagicMock(return_value=85.0)
        agent.order_manager.place_order = MagicMock(return_value={"status": "success"})
        # Mock get_quotes to avoid circuit/spread vetos
        agent.order_manager.get_quotes = MagicMock(
            return_value={
                "NSE:INFY": {
                    "last_price": price,
                    "lower_circuit_limit": 900.0,
                    "upper_circuit_limit": 1100.0,
                    "depth": {"buy": [{"price": 999.95}], "sell": [{"price": 1000.05}]},
                }
            }
        )

        marginal_setup = [
            {
                "symbol": "INFY",
                "price": price,
                "signal": 1,
                "atr": 5.0,
                "stop_loss": 995.0,
                "target": target_price,
                "score": 85.0,
                "sector": "Information Technology",
                "adx": 30.0,
                "rvol": 2.0,
                "turnover_15m": 2000000.0,
                "vwap": 990.0,
                "above_vwap": True,
            }
        ]

        with patch.object(src.common.config, "PAPER_SLIPPAGE_PCT", 0.0):
            with patch(
                "src.common.news.nse_disclosures.check_symbol_regulatory_flags",
                return_value={"status": "VALID", "score": 0},
            ):
                agent.evaluate_and_trade(marginal_setup, allow_longs=True, ignore_hours=True)

        # Without slippage, setup passes friction gate and place_order is called
        agent.order_manager.place_order.assert_called_once()

        # Reset mock
        agent.order_manager.place_order.reset_mock()

        with patch.object(src.common.config, "PAPER_SLIPPAGE_PCT", slip_pct):
            with patch(
                "src.common.news.nse_disclosures.check_symbol_regulatory_flags",
                return_value={"status": "VALID", "score": 0},
            ):
                agent.evaluate_and_trade(marginal_setup, allow_longs=True, ignore_hours=True)

        # With slippage included, the order is vetoed by FRICTION VETO and NOT placed
        agent.order_manager.place_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
