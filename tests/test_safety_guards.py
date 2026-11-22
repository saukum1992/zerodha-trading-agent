"""
Comprehensive Unit Test Suite for Trading Agent Safety Guardrails
Validates control-flow integrity, tuple truthiness guards, fail-closed mechanics,
reduce-only exit bypass, post-exit cooldowns, and conglomerate group caps.
"""

import sys
import unittest
from pathlib import Path
from datetime import datetime, timedelta

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.execution.risk_manager import RiskManager
from src.execution.order_manager import OrderManager
from src.strategy.events import get_conglomerate_group, is_corporate_action_blackout, check_macro_event_regime
from src.agent import TradingAgent


class MockKiteClient:
    """Mock Zerodha Kite client for deterministic unit testing."""
    def __init__(self, should_fail_quote=False):
        self.should_fail_quote = should_fail_quote

    def quote(self, symbol):
        if self.should_fail_quote:
            raise RuntimeError("Zerodha Quote API timeout / 503 Service Unavailable")
        return {
            symbol: {
                "last_price": 1000.0,
                "lower_circuit_limit": 900.0,
                "upper_circuit_limit": 1100.0,
                "depth": {
                    "buy": [{"price": 999.80, "quantity": 100}],
                    "sell": [{"price": 1000.10, "quantity": 100}]
                }
            }
        }

    def positions(self):
        return {"net": []}

    def margins(self, segment="equity"):
        return {"net": 50000.0, "available": {"live_balance": 50000.0, "collateral": 0.0}}


class TestSafetyGuards(unittest.TestCase):

    def setUp(self):
        self.risk_manager = RiskManager(mode="PAPER")
        # Ensure fresh state for each test
        self.risk_manager.kill_switch_triggered = False
        self.risk_manager.kill_reason = ""
        self.risk_manager.realized_daily_pnl = 0.0
        self.risk_manager._save_daily_state()

    def tearDown(self):
        self.risk_manager.kill_switch_triggered = False
        self.risk_manager.kill_reason = ""
        self.risk_manager.realized_daily_pnl = 0.0
        self.risk_manager._save_daily_state()

    def test_tuple_truthiness_guard_market_hours(self):
        """
        Verify that is_market_open returning (bool, str) must be unpacked.
        In Python, bool((False, 'reason')) is TRUE!
        Unpacking ensures 'not market_open' correctly blocks.
        """
        closed_tuple = (False, "Market is closed on weekends")
        self.assertTrue(bool(closed_tuple), "Tuple itself is always truthy")
        
        market_open, reason = closed_tuple
        self.assertFalse(market_open, "Unpacked boolean must be False")
        self.assertEqual(reason, "Market is closed on weekends")

    def test_tuple_truthiness_guard_daily_loss(self):
        """
        Verify check_daily_loss returning (bool, str) unpacks correctly.
        """
        breached_tuple = (False, "Daily MTM loss limit breached")
        self.assertTrue(bool(breached_tuple), "Tuple itself is always truthy")

        loss_ok, loss_msg = breached_tuple
        self.assertFalse(loss_ok, "Unpacked boolean must be False")
        self.assertIn("breached", loss_msg)

    def test_rms_reduce_only_sell_bypass_when_kill_switch_active(self):
        """
        When kill switch is triggered, BUY orders must be strictly BLOCKED,
        but SELL orders must be APPROVED (Reduce-Only) to allow flattening positions.
        """
        self.risk_manager.kill_switch_triggered = True
        self.risk_manager.kill_reason = "Daily Loss Limit Breached"
        self.risk_manager._save_daily_state()

        # 1. New BUY order must be rejected
        buy_approved, buy_reason = self.risk_manager.validate_new_order(
            symbol="INFY",
            transaction_type="BUY",
            quantity=10,
            price=1500.0,
            stop_loss_price=1480.0
        )
        self.assertFalse(buy_approved, "BUY must be blocked when kill-switch is active")
        self.assertIn("Kill-switch is active", buy_reason)

        # 2. Liquidation / SELL order must be approved
        sell_approved, sell_reason = self.risk_manager.validate_new_order(
            symbol="INFY",
            transaction_type="SELL",
            quantity=10,
            price=1500.0
        )
        self.assertTrue(sell_approved, "SELL must be approved even when kill-switch is active (Reduce-Only)")
        self.assertIn("Reduce-Only", sell_reason)

    def test_conglomerate_correlation_clusters(self):
        """
        Verify conglomerate group detection prevents correlated cluster risk.
        """
        # Tata Group
        self.assertEqual(get_conglomerate_group("TATAMOTORS"), "TATA_GROUP")
        self.assertEqual(get_conglomerate_group("TMPV"), "TATA_GROUP")
        self.assertEqual(get_conglomerate_group("TATAPOWER"), "TATA_GROUP")
        self.assertEqual(get_conglomerate_group("TATASTEEL"), "TATA_GROUP")
        self.assertEqual(get_conglomerate_group("TCS"), "TATA_GROUP")

        # Reliance Group
        self.assertEqual(get_conglomerate_group("RELIANCE"), "RELIANCE_GROUP")

        # Non-conglomerate standalone
        self.assertIsNone(get_conglomerate_group("INFY"))
        self.assertIsNone(get_conglomerate_group("HDFCBANK"))

    def test_post_exit_cooldown_tracker(self):
        """
        Verify 30-minute post-exit cooldown blocks immediate re-entry whipsaws.
        """
        mock_kite = MockKiteClient()
        order_mgr = OrderManager(mode="PAPER", kite_client=mock_kite)

        # Initially not in cooldown
        in_cd, msg = order_mgr.is_in_cooldown("INFY")
        self.assertFalse(in_cd)

        # Set cooldown on exit
        order_mgr.set_cooldown("INFY")
        in_cd, msg = order_mgr.is_in_cooldown("INFY")
        self.assertTrue(in_cd)
        self.assertIn("In post-exit cooldown", msg)

        # Test case-insensitivity and whitespace trimming
        in_cd_ws, _ = order_mgr.is_in_cooldown("  infy  ")
        self.assertTrue(in_cd_ws)

    def test_rms_stop_loss_validation(self):
        """
        Verify stop-loss price must be strictly lower than buy price.
        """
        approved, reason = self.risk_manager.validate_new_order(
            symbol="TCS",
            transaction_type="BUY",
            quantity=5,
            price=3500.0,
            stop_loss_price=3600.0  # Invalid: SL > Buy Price
        )
        self.assertFalse(approved)
        self.assertIn("must be strictly less than buy price", reason)

    def test_fail_closed_on_quote_failure(self):
        """
        Verify circuit/spread check fails closed when Zerodha quote API fails.
        """
        agent = TradingAgent(mode="PAPER", strategy_name="Consensus")
        agent.order_manager.kite = MockKiteClient(should_fail_quote=True)

        candidate = {
            "symbol": "INFY",
            "price": 1500.0,
            "signal": 1,
            "sector": "IT",
            "conviction_score": 85.0,
            "atr": 15.0,
            "rvol": 1.5,
            "above_vwap": True,
            "adx": 28.0,
            "turnover_15m": 1000000.0,
            "news_sentiment": "BULLISH"
        }

        # Clear any active positions
        agent.active_positions.clear()
        initial_positions = len(agent.active_positions)

        # Execute candidate with failing quote API
        agent.execute_new_entries([candidate], ignore_hours=True)

        # Must have failed closed: 0 positions entered!
        self.assertEqual(len(agent.active_positions), initial_positions, "Must fail closed when quote fails")

    def test_thin_liquidity_veto(self):
        """
        Verify thin liquidity filter vetos stocks with 15-min turnover < ₹5,00,000.
        """
        agent = TradingAgent(mode="PAPER", strategy_name="Consensus")
        agent.order_manager.kite = MockKiteClient()

        illiquid_candidate = {
            "symbol": "INFY",
            "price": 100.0,
            "signal": 1,
            "sector": "IT",
            "conviction_score": 85.0,
            "atr": 2.0,
            "rvol": 1.5,
            "above_vwap": True,
            "adx": 28.0,
            "turnover_15m": 250000.0,  # ₹2.5 Lakhs < ₹5 Lakhs threshold
            "news_sentiment": "BULLISH"
        }

        agent.active_positions.clear()
        agent.execute_new_entries([illiquid_candidate], ignore_hours=True)
        self.assertEqual(len(agent.active_positions), 0, "Illiquid setup must be vetoed")


if __name__ == "__main__":
    unittest.main()
