"""
Unit tests for Regulatory Feed Safety (Item 1).
Validates:
  1. A FAILED feed does not call place_order with SELL, and the position stays in the portfolio.
  2. A VALID feed with a critical flag does exit.
  3. A None response and malformed items produce FAILED / clean parsing, not an unhandled exception.
  4. The entry path still blocks on FAILED.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import requests

import src.swing.portfolio_manager
import src.swing.swing_engine
from src.common.news.nse_disclosures import NSEDisclosureFetcher
from src.swing.portfolio_manager import SwingPortfolioManager
from src.swing.swing_engine import SwingTradingEngine


class TestRegulatoryFeedSafety(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp_dir.name)

        # Patch DATA_DIR in portfolio_manager to isolate test files
        self.orig_pm_dir = src.swing.portfolio_manager.DATA_DIR
        src.swing.portfolio_manager.DATA_DIR = self.tmp_path

    def tearDown(self):
        src.swing.portfolio_manager.DATA_DIR = self.orig_pm_dir
        self.tmp_dir.cleanup()

    @patch("src.swing.swing_engine.send_telegram_alert")
    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    def test_failed_regulatory_feed_does_not_liquidate_position(self, mock_reg, mock_alert):
        """A FAILED feed must NOT sell held position; position remains in portfolio."""
        mgr = SwingPortfolioManager(mode="TEST")
        # Add an active position for AXISBANK
        mgr.add_position(
            symbol="AXISBANK",
            entry_price=1000.0,
            quantity=10,
            stop_loss=920.0,
            trail_ema=950.0,
            target_1=1150.0,
            target_2=1250.0,
        )

        engine = SwingTradingEngine(mode="TEST")
        # Mock daily candles so price check doesn't trigger SL or TP
        dates = pd.date_range("2026-01-01", periods=60, freq="B")
        mock_df = pd.DataFrame(
            {
                "Open": [1000.0] * 60,
                "High": [1020.0] * 60,
                "Low": [990.0] * 60,
                "Close": [1005.0] * 60,
                "Volume": [100000.0] * 60,
            },
            index=dates,
        )
        engine.fetch_daily_candles = MagicMock(return_value=mock_df)
        engine.order_mgr.place_order = MagicMock()

        # Simulate regulatory feed failure
        mock_reg.return_value = {
            "status": "FAILED",
            "has_critical_issue": True,
            "risk_level": "UNKNOWN",
            "reason": "NSE Regulatory Announcements feed failed/rate-limited ('NoneType' object has no attribute 'get').",
        }

        exit_actions = engine.manage_open_positions(ignore_hours=True)

        # OrderManager.place_order must NOT be called for SELL
        engine.order_mgr.place_order.assert_not_called()
        self.assertEqual(len(exit_actions), 0)

        # Position must remain in portfolio
        portfolio = mgr.load_portfolio()
        self.assertIn("AXISBANK", portfolio)
        self.assertEqual(portfolio["AXISBANK"]["quantity"], 10)

        # Telegram alert must be dispatched
        mock_alert.assert_called_once()
        self.assertIn("NSE announcements feed failed", mock_alert.call_args[0][0])

    @patch("src.swing.swing_engine.send_telegram_alert")
    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    def test_valid_critical_flag_does_exit(self, mock_reg, mock_alert):
        """A VALID feed with has_critical_issue=True MUST trigger emergency regulatory exit."""
        mgr = SwingPortfolioManager(mode="TEST")
        mgr.add_position(
            symbol="INFY",
            entry_price=1500.0,
            quantity=5,
            stop_loss=1380.0,
            trail_ema=1420.0,
            target_1=1725.0,
            target_2=1875.0,
        )

        engine = SwingTradingEngine(mode="TEST")
        dates = pd.date_range("2026-01-01", periods=60, freq="B")
        mock_df = pd.DataFrame(
            {
                "Open": [1500.0] * 60,
                "High": [1520.0] * 60,
                "Low": [1480.0] * 60,
                "Close": [1510.0] * 60,
                "Volume": [100000.0] * 60,
            },
            index=dates,
        )
        engine.fetch_daily_candles = MagicMock(return_value=mock_df)

        # Simulate VALID critical red flag (SEBI raid / probe)
        mock_reg.return_value = {
            "status": "VALID",
            "has_critical_issue": True,
            "risk_level": "CRITICAL",
            "reason": "Critical Red Flag Detected: Forensic Audit / CIRP",
        }

        exit_actions = engine.manage_open_positions(ignore_hours=True)

        self.assertEqual(len(exit_actions), 1)
        self.assertEqual(exit_actions[0]["symbol"], "INFY")
        self.assertIn("Emergency Regulatory Exit", exit_actions[0]["exit_reason"])

        # Position should be closed out of portfolio in TEST mode
        portfolio = mgr.load_portfolio()
        self.assertNotIn("INFY", portfolio)

    def test_disclosure_fetcher_handles_none_session_and_malformed_json(self):
        """Validates that NSEDisclosureFetcher handles None sessions, non-list, and malformed items without unhandled exceptions."""
        fetcher = NSEDisclosureFetcher()

        # 1. When session is None (cookie priming failed)
        with patch.object(fetcher, "_get_session", return_value=None):
            results, status, err = fetcher.fetch_disclosures_with_status("INFY")
            self.assertEqual(status, "FAILED")
            self.assertEqual(len(results), 0)
            self.assertIn("cookie priming failed", str(err))

        # 2. When response status is 200 but json() returns None or a non-list
        mock_session = MagicMock(spec=requests.Session)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = None  # None response
        mock_session.get.return_value = mock_resp

        with patch.object(fetcher, "_get_session", return_value=mock_session):
            results, status, err = fetcher.fetch_disclosures_with_status("INFY")
            self.assertEqual(status, "FAILED")
            self.assertEqual(len(results), 0)
            self.assertIn("expected list", str(err))

        # 3. When response contains None and malformed non-dict items
        mock_resp.json.return_value = [
            None,
            "malformed_string",
            {"symbol": "INFY", "desc": "Auditor Resignation", "attchmntText": "Resigned"},
        ]
        with patch.object(fetcher, "_get_session", return_value=mock_session):
            results, status, err = fetcher.fetch_disclosures_with_status("INFY")
            self.assertEqual(status, "VALID")
            self.assertIsNone(err)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["symbol"], "INFY")
            self.assertEqual(results[0]["category"], "Auditor Resignation")

    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    def test_entry_path_still_blocks_on_failed(self, mock_reg):
        """Entry path must continue to fail closed when regulatory feed status is FAILED."""
        engine = SwingTradingEngine(mode="TEST", watchlist=["TCS"])

        dates = pd.date_range("2026-01-01", periods=100, freq="B")
        mock_df = pd.DataFrame(
            {
                "Open": [100.0] * 100,
                "High": [105.0] * 100,
                "Low": [95.0] * 100,
                "Close": [100.0] * 100,
                "Volume": [100000.0] * 100,
            },
            index=dates,
        )
        # Force a qualifying Stage 2 breakout setup
        mock_df.loc[mock_df.index[-1], "Close"] = 120.0
        mock_df.loc[mock_df.index[-1], "High"] = 120.0
        mock_df.loc[mock_df.index[-1], "Volume"] = 300000.0

        engine.fetch_daily_candles = MagicMock(return_value=mock_df)
        engine._get_benchmark_candles = MagicMock(return_value=mock_df)

        # Regulatory feed is FAILED
        mock_reg.return_value = {
            "status": "FAILED",
            "has_critical_issue": True,
            "risk_level": "UNKNOWN",
            "reason": "NSE Regulatory Announcements feed failed/rate-limited.",
        }

        candidates = engine.scan_watchlist()
        # TCS must be blocked from entry
        self.assertEqual(len(candidates), 0)


if __name__ == "__main__":
    unittest.main()
