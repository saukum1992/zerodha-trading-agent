import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import src.common.order_manager
import src.intraday.agent
import src.intraday.risk_manager
from src.intraday.agent import TradingAgent
from src.intraday.risk_manager import RiskManager


class TestFailConservativeMTM(unittest.TestCase):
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
        # Ensure fresh state file for each test
        for p in self.temp_path.glob("rms_state_*.json"):
            try:
                p.unlink()
            except Exception:
                pass

    def test_failed_quote_uses_stop_loss_and_trips_daily_loss_kill_switch(self):
        """
        Verify that when quote feed fails for an active position, the agent uses
        pos['stop_loss'] as the mark price (never entry_price), tripping the daily
        loss kill-switch when worst-case loss exceeds max_daily_loss.
        """
        agent = TradingAgent(mode="TEST", strategy_name="Consensus")
        agent.order_manager.risk_manager.max_daily_loss = 2000.0
        agent.order_manager.risk_manager.realized_daily_pnl = 0.0

        # Position: 100 shares @ ₹1,000, Stop-Loss @ ₹970 (Worst case loss: -₹3,000)
        agent.active_positions = {
            "INFY": {
                "symbol": "INFY",
                "quantity": 100,
                "entry_price": 1000.0,
                "stop_loss": 970.0,
                "target": 1050.0,
            }
        }

        # Mock get_quotes to simulate feed failure returning empty dict
        agent.order_manager.get_quotes = MagicMock(return_value={})
        agent.square_off_all_positions = MagicMock()

        # Run cycle
        agent.run_cycle(ignore_hours=True)

        # Agent should trip daily loss and square off all positions
        agent.square_off_all_positions.assert_called_once_with(reason="Daily Loss Limit Breached")
        self.assertTrue(agent.order_manager.risk_manager.kill_switch_triggered)

    def test_risk_manager_fallback_to_stop_loss_without_current_prices(self):
        """
        Verify that RiskManager directly uses pos['stop_loss'] when current_prices is omitted,
        rather than assuming entry_price.
        """
        rm = RiskManager(mode="TEST", daily_budget=100000.0, max_daily_loss=2000.0)
        rm.realized_daily_pnl = 0.0
        active_pos = {
            "TCS": {
                "symbol": "TCS",
                "quantity": 50,
                "entry_price": 3000.0,
                "stop_loss": 2940.0,  # Loss: (2940 - 3000) * 50 = -₹3,000
            }
        }

        ok, msg = rm.check_daily_loss(active_positions=active_pos)
        self.assertFalse(ok)
        self.assertIn("KILL-SWITCH", msg)
        self.assertTrue(rm.kill_switch_triggered)


if __name__ == "__main__":
    unittest.main()
