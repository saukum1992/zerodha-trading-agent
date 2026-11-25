"""
Unit tests for LIVE-state guard when config.TRADING_MODE == 'PAPER'.
"""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from src.common import agent_logger, config
from src.common.gtt_registry import GTTRegistry
from src.intraday.risk_manager import RiskManager
from tests._isolation import IsolatedTestCase


class TestLiveStateGuard(IsolatedTestCase):
    def test_paper_config_refuses_live_risk_manager_and_gtt_registry(self):
        with (
            patch.object(config, "TRADING_MODE", "PAPER"),
            patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop("ALLOW_LIVE_STATE_IN_PAPER", None)
            with self.assertRaises(PermissionError):
                RiskManager(mode="LIVE")
            with self.assertRaises(PermissionError):
                GTTRegistry(mode="LIVE")

    def test_override_allows_live_state_and_logs_loud_warning(self):
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td)
            with (
                patch("src.common.agent_logger.LOGS_DIR", log_dir),
                patch.object(config, "TRADING_MODE", "PAPER"),
                patch.dict(os.environ, {"ALLOW_LIVE_STATE_IN_PAPER": "1"}),
            ):
                rm = RiskManager(mode="LIVE")
                reg = GTTRegistry(mode="LIVE")
                self.assertEqual(rm.mode, "LIVE")
                self.assertEqual(reg.mode, "LIVE")

            log_files = list(log_dir.glob("agent_*.log"))
            self.assertEqual(len(log_files), 1)
            txt = log_files[0].read_text(encoding="utf-8")
            self.assertIn("LIVE_STATE_OVERRIDE", txt)
            self.assertIn("STATE_INIT | component=RiskManager mode=LIVE", txt)
            self.assertIn("STATE_INIT | component=GTTRegistry mode=LIVE", txt)
            self.assertIn("commit=", txt)
            self.assertIn("argv=", txt)
            agent_logger.close_agent_logger()

    def test_normal_paper_and_test_flows_unaffected(self):
        with patch.object(config, "TRADING_MODE", "PAPER"):
            rm_p = RiskManager(mode="PAPER")
            rm_t = RiskManager(mode="TEST")
            reg_p = GTTRegistry(mode="PAPER")
            reg_t = GTTRegistry(mode="TEST")
            self.assertEqual(rm_p.mode, "PAPER")
            self.assertEqual(rm_t.mode, "TEST")
            self.assertEqual(reg_p.mode, "PAPER")
            self.assertEqual(reg_t.mode, "TEST")
