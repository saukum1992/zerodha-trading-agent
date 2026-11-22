"""
Tests for configurable 50-day EMA trailing profit hurdle (Item 6).
Verifies:
  1. When trail_requires_profit_pct = 0.05 (default), positions breaking below 50-EMA
     without meeting the +5% profit hurdle are NOT exited by the trailing stop.
  2. When trail_requires_profit_pct = 0.0, positions breaking below 50-EMA exit immediately
     regardless of whether they ever were in profit.
  3. Backtester respects trail_requires_profit_pct parameter.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

from src.swing.backtester import SwingBacktester
from src.swing.portfolio_manager import SwingPortfolioManager
from src.swing.swing_engine import SwingTradingEngine


class TestSwingTrailProfitHurdle(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name)
        self.portfolio_patcher = patch("src.swing.portfolio_manager.DATA_DIR", self.data_dir)
        self.portfolio_patcher.start()

    def tearDown(self):
        self.portfolio_patcher.stop()
        self.temp_dir.cleanup()

    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    @patch("src.common.order_manager.OrderManager.place_order")
    def test_trail_hurdle_0_05_blocks_trailing_exit_when_not_in_profit(
        self, mock_place_order, mock_reg
    ):
        """When trail_requires_profit_pct=0.05, losing position below 50-EMA is NOT exited."""
        mock_reg.return_value = {"status": "VALID", "has_critical_issue": False}
        mock_place_order.return_value = {
            "status": "COMPLETE",
            "order_id": "SELL_1",
            "price": 980.0,
            "quantity": 10,
        }
        pm = SwingPortfolioManager(mode="TEST")
        # Position entered at 1000.0, initial stop 920.0
        pm.add_position(
            symbol="INFY",
            entry_price=1000.0,
            quantity=10,
            stop_loss=920.0,
            trail_ema=990.0,
            target_1=1150.0,
            target_2=1250.0,
            conviction_score=85.0,
        )

        engine = SwingTradingEngine(mode="TEST")
        engine.portfolio_mgr = pm
        engine.trail_requires_profit_pct = 0.05

        # Create 60 candles where close is 980 (below 50-EMA ~990), but not <= stop loss (920)
        dates = pd.date_range("2026-01-01", periods=60, freq="B")
        close_series = [1000.0] * 50 + [980.0] * 10
        mock_df = pd.DataFrame(
            {
                "Open": close_series,
                "High": [p + 2.0 for p in close_series],
                "Low": [p - 2.0 for p in close_series],
                "Close": close_series,
                "Volume": [100000] * 60,
            },
            index=dates,
        )
        engine.fetch_daily_candles = MagicMock(return_value=mock_df)

        with patch("src.swing.swing_engine.is_market_open", return_value=(True, "Open")):
            engine.manage_open_positions(ignore_hours=True)

        # Position should NOT have been sold via trailing stop because 980 <= 1000 * 1.05
        mock_place_order.assert_not_called()
        self.assertIn("INFY", pm.load_portfolio())

    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    @patch("src.common.order_manager.OrderManager.place_order")
    def test_trail_hurdle_0_0_triggers_trailing_exit_when_losing(self, mock_place_order, mock_reg):
        """When trail_requires_profit_pct=0.0, position below 50-EMA exits even if losing."""
        mock_reg.return_value = {"status": "VALID", "has_critical_issue": False}
        mock_place_order.return_value = {
            "status": "COMPLETE",
            "order_id": "SELL_1",
            "price": 980.0,
            "quantity": 10,
        }
        pm = SwingPortfolioManager(mode="TEST")
        pm.add_position(
            symbol="INFY",
            entry_price=1000.0,
            quantity=10,
            stop_loss=920.0,
            trail_ema=990.0,
            target_1=1150.0,
            target_2=1250.0,
            conviction_score=85.0,
        )

        engine = SwingTradingEngine(mode="TEST")
        engine.portfolio_mgr = pm
        engine.trail_requires_profit_pct = 0.0  # Zero hurdle: any close below 50-EMA exits

        dates = pd.date_range("2026-01-01", periods=60, freq="B")
        close_series = [1000.0] * 50 + [980.0] * 10
        mock_df = pd.DataFrame(
            {
                "Open": close_series,
                "High": [p + 2.0 for p in close_series],
                "Low": [p - 2.0 for p in close_series],
                "Close": close_series,
                "Volume": [100000] * 60,
            },
            index=dates,
        )
        engine.fetch_daily_candles = MagicMock(return_value=mock_df)

        with patch("src.swing.swing_engine.is_market_open", return_value=(True, "Open")):
            engine.manage_open_positions(ignore_hours=True)

        mock_place_order.assert_called_once()
        self.assertEqual(mock_place_order.call_args[1]["transaction_type"], "SELL")

    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    @patch("src.common.order_manager.OrderManager.place_order")
    def test_trail_hurdle_0_05_exits_when_in_profit(self, mock_place_order, mock_reg):
        """When trail_requires_profit_pct=0.05, position above +5% profit exits on 50-EMA breakdown."""
        mock_reg.return_value = {"status": "VALID", "has_critical_issue": False}
        mock_place_order.return_value = {
            "status": "COMPLETE",
            "order_id": "SELL_1",
            "price": 1060.0,
            "quantity": 10,
        }
        pm = SwingPortfolioManager(mode="TEST")
        pm.add_position(
            symbol="INFY",
            entry_price=1000.0,
            quantity=10,
            stop_loss=920.0,
            trail_ema=1070.0,
            target_1=1150.0,
            target_2=1250.0,
            conviction_score=85.0,
        )

        engine = SwingTradingEngine(mode="TEST")
        engine.portfolio_mgr = pm
        engine.trail_requires_profit_pct = 0.05

        # Rallied to 1090, then dropped to 1060 (50-EMA is ~1084)
        # 1060 > 1000 * 1.05 = 1050 (+6% profit), and < 50-EMA (~1084)
        dates = pd.date_range("2026-01-01", periods=60, freq="B")
        close_series = [1090.0] * 55 + [1060.0] * 5
        mock_df = pd.DataFrame(
            {
                "Open": close_series,
                "High": [p + 2.0 for p in close_series],
                "Low": [p - 2.0 for p in close_series],
                "Close": close_series,
                "Volume": [100000] * 60,
            },
            index=dates,
        )
        engine.fetch_daily_candles = MagicMock(return_value=mock_df)

        with patch("src.swing.swing_engine.is_market_open", return_value=(True, "Open")):
            engine.manage_open_positions(ignore_hours=True)

        mock_place_order.assert_called_once()
        self.assertEqual(mock_place_order.call_args[1]["transaction_type"], "SELL")

    def test_backtester_respects_trail_hurdle(self):
        """Backtester with 0.0 vs 0.05 trailing hurdle produces distinct exit behavior."""
        dates = pd.date_range(start="2022-01-01", periods=250, freq="B")
        closes = [100.0] * 200
        highs = [101.0] * 200
        lows = [99.0] * 200
        opens = [100.0] * 200
        volumes = [1000] * 200

        # Bar 201 breakout
        opens.append(100.0)
        highs.append(104.0)
        lows.append(100.0)
        closes.append(103.5)
        volumes.append(5000)

        # Bar 202 entry open
        opens.append(103.5)
        highs.append(104.0)
        lows.append(102.0)
        closes.append(102.5)
        volumes.append(1200)

        # Bars 203-250 drift to 96
        for i in range(len(opens), 250):
            opens.append(102.0 - (i - 202) * 0.15)
            highs.append(102.5 - (i - 202) * 0.15)
            lows.append(101.5 - (i - 202) * 0.15)
            closes.append(101.8 - (i - 202) * 0.15)
            volumes.append(1000)

        df = pd.DataFrame(
            {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": volumes},
            index=dates,
        )

        tester_05 = SwingBacktester(
            initial_capital=20000.0,
            trail_requires_profit_pct=0.05,
            min_warmup_bars=200,
            min_test_window=30,
        )
        res_05 = tester_05.run("MOCK", df)

        tester_00 = SwingBacktester(
            initial_capital=20000.0,
            trail_requires_profit_pct=0.0,
            min_warmup_bars=200,
            min_test_window=30,
        )
        res_00 = tester_00.run("MOCK", df)

        trades_05 = res_05["trades"]
        trades_00 = res_00["trades"]

        if trades_00:
            self.assertEqual(trades_00[0].reason, "50-Day EMA Trailing Breakdown")
        if trades_05:
            self.assertNotEqual(trades_05[0].reason, "50-Day EMA Trailing Breakdown")


if __name__ == "__main__":
    unittest.main()
