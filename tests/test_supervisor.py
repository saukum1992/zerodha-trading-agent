import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import src.common.order_manager
import src.intraday.agent


class TestLoopSupervisor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.TemporaryDirectory()
        cls.temp_path = Path(cls.test_dir.name)
        cls.orig_om_data = src.common.order_manager.DATA_DIR
        cls.orig_agent_data = src.intraday.agent.DATA_DIR
        src.common.order_manager.DATA_DIR = cls.temp_path
        src.intraday.agent.DATA_DIR = cls.temp_path

    @classmethod
    def tearDownClass(cls):
        src.common.order_manager.DATA_DIR = cls.orig_om_data
        src.intraday.agent.DATA_DIR = cls.orig_agent_data
        cls.test_dir.cleanup()

    def setUp(self):
        self.agent = src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        self.agent.emergency_kill_and_square_off = MagicMock()
        self.agent.notifier.poll_commands = MagicMock(return_value=[])

    @patch("src.intraday.agent.send_telegram_alert")
    @patch("time.sleep", return_value=None)
    def test_three_consecutive_errors_trigger_emergency_kill(self, _mock_sleep, mock_alert):
        """
        Verify that 3 consecutive unhandled cycle exceptions trigger emergency kill and halt.
        """
        self.agent.run_cycle = MagicMock(side_effect=RuntimeError("Transient Broker Feed Timeout"))

        self.agent.run_continuous_loop(poll_interval_seconds=2, ignore_hours=True)

        self.assertEqual(self.agent.run_cycle.call_count, 3)
        self.assertEqual(mock_alert.call_count, 3)
        self.agent.emergency_kill_and_square_off.assert_called_once_with(
            reason="Supervisor: 3 consecutive loop exceptions"
        )

    @patch("src.intraday.agent.send_telegram_alert")
    @patch("time.sleep", return_value=None)
    def test_single_error_recovers_without_triggering_kill(self, _mock_sleep, mock_alert):
        """
        Verify that a single error does not trip emergency kill if the subsequent cycle succeeds.
        """
        calls = [
            RuntimeError("Cycle 1 transient error"),
            None,
            RuntimeError("Cycle 3 transient error"),
            None,
        ]

        def side_effect(*_args, **_kwargs):
            action = calls.pop(0)
            if isinstance(action, Exception):
                raise action
            return None

        self.agent.run_cycle = MagicMock(side_effect=side_effect)

        self.agent.run_continuous_loop(poll_interval_seconds=2, ignore_hours=True, max_cycles=4)

        # 4 total cycles executed
        self.assertEqual(self.agent.run_cycle.call_count, 4)
        # 2 alerts sent for the 2 isolated errors
        self.assertEqual(mock_alert.call_count, 2)
        # emergency_kill_and_square_off was NEVER called
        self.agent.emergency_kill_and_square_off.assert_not_called()

    @patch("time.sleep", return_value=None)
    def test_keyboard_interrupt_stops_cleanly(self, _mock_sleep):
        """
        Verify KeyboardInterrupt halts cleanly without triggering emergency kill.
        """
        self.agent.run_cycle = MagicMock(side_effect=KeyboardInterrupt)

        self.agent.run_continuous_loop(poll_interval_seconds=2, ignore_hours=True)

        self.assertEqual(self.agent.run_cycle.call_count, 1)
        self.agent.emergency_kill_and_square_off.assert_not_called()


if __name__ == "__main__":
    unittest.main()
