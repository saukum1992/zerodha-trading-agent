"""
Unit Tests for Swing / Long-Term Momentum Trend-Following Module.
Validates capital segregation, CNC delivery order isolation, risk gates,
Stage 2 metric calculations, and exit condition triggers.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.swing.portfolio_manager import (
    SwingPortfolioManager,
    calculate_indian_delivery_charges,
)
from src.swing.swing_engine import SwingTradingEngine


class TestSwingPortfolioManager(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.data_dir_patch = patch("src.swing.portfolio_manager.DATA_DIR", Path(self.test_dir))
        self.data_dir_patch.start()
        self.mgr = SwingPortfolioManager(mode="TEST")
        self.mgr.capital_budget = 100000.0
        self.mgr.max_positions = 5
        self.mgr.max_allocation_per_stock = 0.20

    def tearDown(self):
        self.data_dir_patch.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_budget_initialization_and_isolation(self):
        """Validates that initial capital is fully available and segregated."""
        self.assertEqual(self.mgr.get_deployed_capital(), 0.0)
        self.assertEqual(self.mgr.get_available_budget(), 100000.0)

    def test_add_position_and_budget_tracking(self):
        """Verifies capital is deducted when position is added and released on close."""
        pos = self.mgr.add_position(
            symbol="INFY",
            entry_price=1500.0,
            quantity=10,
            stop_loss=1380.0,
            trail_ema=1450.0,
            target_1=1725.0,
            target_2=1875.0,
            conviction_score=85.0,
            notes="Stage 2 Breakout",
        )
        self.assertEqual(pos["product"], "CNC")
        self.assertEqual(self.mgr.get_deployed_capital(), 15000.0)
        self.assertEqual(self.mgr.get_available_budget(), 85000.0)

        # Duplicate rejection
        can_open, reason = self.mgr.can_open_position("INFY", 10000.0)
        self.assertFalse(can_open)
        self.assertIn("already held", reason)

        # Close position
        trade = self.mgr.close_position("INFY", exit_price=1650.0, reason="Target 1 Hit")
        self.assertIsNotNone(trade)
        assert trade is not None
        self.assertEqual(trade["product"], "CNC")
        self.assertGreater(trade["net_pnl"], 0.0)
        self.assertEqual(self.mgr.get_deployed_capital(), 0.0)
        self.assertEqual(self.mgr.get_available_budget(), 100000.0)

    def test_risk_gates_max_positions_and_allocation(self):
        """Verifies max 5 positions and 20% max per-stock allocation gates."""
        # Test 20% allocation limit: ₹25,000 exceeds ₹20,000 (20% of ₹1L)
        can_open, reason = self.mgr.can_open_position("TCS", 25000.0)
        self.assertFalse(can_open)
        self.assertIn("exceeds per-stock allocation limit", reason)

        # Fill 5 positions
        for i in range(5):
            sym = f"STOCK{i}"
            can_open, _ = self.mgr.can_open_position(sym, 18000.0)
            self.assertTrue(can_open)
            self.mgr.add_position(
                symbol=sym,
                entry_price=1800.0,
                quantity=10,
                stop_loss=1650.0,
                trail_ema=1750.0,
                target_1=2070.0,
                target_2=2250.0,
            )

        # 6th position must be rejected by max_positions gate
        can_open, reason = self.mgr.can_open_position("STOCK5", 5000.0)
        self.assertFalse(can_open)
        self.assertIn("Max swing positions reached", reason)

    def test_delivery_charges_zero_brokerage(self):
        """Validates that Zerodha equity delivery charges have ₹0 brokerage."""
        charges = calculate_indian_delivery_charges(
            buy_price=1000.0, sell_price=1200.0, quantity=10
        )
        self.assertEqual(charges["brokerage"], 0.0)
        self.assertGreater(charges["stt"], 0.0)
        self.assertGreater(charges["total_charges"], 0.0)


class TestSwingTradingEngine(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.data_dir_patch = patch("src.swing.portfolio_manager.DATA_DIR", Path(self.test_dir))
        self.data_dir_patch.start()
        self.engine = SwingTradingEngine(mode="TEST", watchlist=["INFY", "TCS"])
        self.engine.portfolio_mgr.capital_budget = 100000.0

    def tearDown(self):
        self.data_dir_patch.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _generate_synthetic_stage2_data(self, n_bars: int = 250) -> pd.DataFrame:
        """Generates synthetic daily price history exhibiting a Stage 2 breakout."""
        dates = pd.date_range(end=pd.Timestamp.now(), periods=n_bars, freq="B")
        # Steady uptrend: base price ascending from 100 to 200
        trend = np.linspace(100.0, 200.0, n_bars)
        noise = np.random.normal(0, 1.0, n_bars)
        close = trend + noise
        high = close + 2.0
        low = close - 2.0
        open_p = close - 0.5
        # Volume expansion on the final breakout candle
        volume = np.full(n_bars, 100000.0)
        volume[-1] = 250000.0  # 2.5x volume expansion

        # Ensure final bar is a clean 20-day high breakout
        close[-1] = float(np.max(high[:-1])) + 5.0
        high[-1] = close[-1] + 2.0

        df = pd.DataFrame(
            {"Open": open_p, "High": high, "Low": low, "Close": close, "Volume": volume},
            index=dates,
        )
        return df

    def test_compute_swing_metrics(self):
        """Verifies calculation of 50-EMA, 200-SMA, RVol, ADX, and Stage 2 qualification."""
        df = self._generate_synthetic_stage2_data(250)
        metrics = self.engine.compute_swing_metrics(df)
        self.assertIsNotNone(metrics)
        assert metrics is not None
        self.assertTrue(metrics["is_stage_2"])
        self.assertTrue(metrics["is_breakout"])
        self.assertGreaterEqual(metrics["rvol"], 1.3)
        self.assertGreater(metrics["conviction_score"], 60.0)
        self.assertTrue(metrics["qualifies"])

    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    def test_regulatory_red_flag_veto(self, mock_reg):
        """Verifies that an NSE critical regulatory filing blocks a candidate setup."""
        mock_reg.return_value = {
            "has_critical_issue": True,
            "risk_level": "CRITICAL",
            "reason": "SEBI show-cause notice and forensic audit",
            "flags": ["SEBI Show-Cause Notice"],
        }
        df = self._generate_synthetic_stage2_data(250)
        with patch.object(self.engine, "fetch_daily_candles", return_value=df):
            candidates = self.engine.scan_watchlist()
            self.assertEqual(len(candidates), 0)

    def test_initial_stop_loss_exit_trigger(self):
        """Verifies that an 8% drop triggers an initial stop-loss exit."""
        # Add open position at ₹1,000 with SL at ₹920
        self.engine.portfolio_mgr.add_position(
            symbol="INFY",
            entry_price=1000.0,
            quantity=10,
            stop_loss=920.0,
            trail_ema=950.0,
            target_1=1150.0,
            target_2=1250.0,
        )

        # Mock current daily candle showing price plummeted to ₹900
        dates = pd.date_range(end=pd.Timestamp.now(), periods=50, freq="B")
        df_loss = pd.DataFrame(
            {
                "Open": np.full(50, 910.0),
                "High": np.full(50, 915.0),
                "Low": np.full(50, 895.0),
                "Close": np.full(50, 900.0),
                "Volume": np.full(50, 100000.0),
            },
            index=dates,
        )

        with patch("src.swing.swing_engine.is_market_open", return_value=(True, "Market is Open")):
            with patch.object(self.engine, "fetch_daily_candles", return_value=df_loss):
                with patch.object(
                    self.engine.order_mgr, "get_broker_cnc_quantity", return_value=10
                ):
                    with patch(
                        "src.swing.swing_engine.check_symbol_regulatory_flags",
                        return_value={"is_safe": True, "has_critical_issue": False},
                    ):
                        exits = self.engine.manage_open_positions()
                        self.assertEqual(len(exits), 1)
                        self.assertEqual(exits[0]["symbol"], "INFY")
                        self.assertIn("Initial Stop-Loss", exits[0]["exit_reason"])


if __name__ == "__main__":
    unittest.main()
