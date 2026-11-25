"""
Unit tests for src/common/agent_logger.py:
- IST ISO timestamp, PID, mode formatting
- Redaction of tokens, secrets, API keys, and request_token= URLs
- Non-fatal behavior when log file cannot be written
"""

import logging
import tempfile
from pathlib import Path
from unittest.mock import patch

from src.common import agent_logger
from tests._isolation import IsolatedTestCase


class TestAgentLogger(IsolatedTestCase):
    def test_redaction_prevents_tokens_from_reaching_log_file(self):
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td)
            logger = agent_logger.get_agent_logger(mode="PAPER", log_dir=log_dir)
            logger.info(
                "Auth debug: access_token=super_secret_tok123 api_key=my_key_999 "
                "https://127.0.0.1/?action=login&status=success&request_token=req_abc_999 "
                "https://api.telegram.org/bot999999:AAABBBCCC/sendMessage"
            )
            for h in logger.handlers:
                h.flush()

            log_files = list(log_dir.glob("agent_*.log"))
            self.assertEqual(len(log_files), 1)
            content = log_files[0].read_text(encoding="utf-8")
            agent_logger.close_agent_logger()
            self.assertNotIn("super_secret_tok123", content)
            self.assertNotIn("my_key_999", content)
            self.assertNotIn("req_abc_999", content)
            self.assertNotIn("999999:AAABBBCCC", content)
            self.assertIn("[REDACTED]", content)
            self.assertIn("mode=PAPER", content)
            self.assertIn("pid=", content)
            self.assertIn("+05:30", content)

    def test_unwritable_log_dir_is_non_fatal(self):
        with tempfile.TemporaryDirectory() as td:
            bad_path = Path(td) / "not_a_dir"
            bad_path.write_text("blocker", encoding="utf-8")
            with patch("src.common.agent_logger._warned_log_failure", False):
                logger = agent_logger.get_agent_logger(mode="PAPER", log_dir=bad_path)
                logger.info("Should not raise even if handler failed")
                self.assertIsInstance(logger, logging.Logger)

    def test_loop_shutdown_logs_and_sends_telegram_alert(self):
        from unittest.mock import MagicMock

        from src.swing.swing_engine import SwingTradingEngine

        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td)
            mock_notifier = MagicMock()
            mock_notifier.poll_commands.return_value = []
            with (
                patch("src.common.agent_logger.LOGS_DIR", log_dir),
                patch("src.swing.swing_engine.get_telegram_notifier", return_value=mock_notifier),
                patch("src.swing.swing_engine.send_telegram_alert") as mock_alert,
                patch("src.swing.swing_engine.install_crash_and_signal_handlers"),
                patch("src.swing.swing_engine.MarketRegimeDetector") as mock_reg_cls,
                patch("src.swing.swing_engine.is_market_open", return_value=(False, "After 15:30 IST")),
            ):
                mock_reg_cls.return_value.detect_regime.return_value = {
                    "regime": "BULL",
                    "allow_longs": True,
                    "benchmark_close": 25000.0,
                    "benchmark_sma200": 24000.0,
                }
                eng = SwingTradingEngine(mode="PAPER", watchlist=["INFY"])
                eng.run_continuous_loop(poll_interval_seconds=1, ignore_hours=False, max_cycles=1)

            mock_alert.assert_called_once()
            log_files = list(log_dir.glob("agent_*.log"))
            self.assertEqual(len(log_files), 1)
            txt = log_files[0].read_text(encoding="utf-8")
            agent_logger.close_agent_logger()
            self.assertIn("STARTUP |", txt)
            self.assertIn("REGIME |", txt)
            self.assertIn("SHUTDOWN | reason=max_cycles_completed", txt)
