"""
Unit tests for CNC Delivery Hardening Parameters:
1. Minervini 52-Week High & Low proximity filters
2. 200-Day SMA Slope filter
3. 20-day Daily Turnover liquidity floor
4. Time-Stop exit for stagnant positions exceeding max_holding_days
"""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytz

from src.common.order_manager import OrderManager
from src.swing.swing_engine import SwingTradingEngine

IST = pytz.timezone("Asia/Kolkata")


class TestSwingCNCParameters(unittest.TestCase):
    def setUp(self):
        self.mock_kite = MagicMock()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _generate_synthetic_df(
        self,
        n_bars: int = 250,
        trend_start: float = 100.0,
        trend_end: float = 200.0,
        daily_vol: float = 100000.0,
    ) -> pd.DataFrame:
        dates = pd.date_range(end=pd.Timestamp.now(), periods=n_bars, freq="B")
        trend = np.linspace(trend_start, trend_end, n_bars)
        close = trend.copy()
        high = close + 2.0
        low = close - 2.0
        open_p = close - 0.5
        volume = np.full(n_bars, daily_vol)
        volume[-1] = daily_vol * 2.0

        # Breakout on last bar
        close[-1] = float(np.max(high[:-1])) + 2.0
        high[-1] = close[-1] + 2.0

        return pd.DataFrame(
            {"Open": open_p, "High": high, "Low": low, "Close": close, "Volume": volume},
            index=dates,
        )

    def test_52w_high_and_low_filters(self):
        """Verifies that stocks >20% below 52w high or <25% above 52w low are rejected."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            engine = SwingTradingEngine(mode="TEST")
            engine.min_dist_to_52w_high_pct = 0.80  # within 20% of 52w high
            engine.min_dist_from_52w_low_pct = 0.25  # >= 25% above 52w low

            # Case A: Stock is within 20% of 52w high (close=200, 52w high=202) -> Passes
            df_pass = self._generate_synthetic_df(250, trend_start=100.0, trend_end=200.0)
            metrics_pass = engine.compute_swing_metrics(df_pass)
            self.assertIsNotNone(metrics_pass)
            assert metrics_pass is not None
            self.assertTrue(metrics_pass["within_52w_high"])
            self.assertTrue(metrics_pass["above_52w_low"])
            self.assertTrue(metrics_pass["qualifies"])

            # Case B: Stock had a massive spike to 400 earlier in the year, now at 200 (50% below 52w high)
            df_fail_high = df_pass.copy()
            df_fail_high.iloc[50, df_fail_high.columns.get_loc("High")] = 400.0
            metrics_fail = engine.compute_swing_metrics(df_fail_high)
            self.assertIsNotNone(metrics_fail)
            assert metrics_fail is not None
            self.assertFalse(metrics_fail["within_52w_high"])
            self.assertFalse(metrics_fail["qualifies"])

            # Case C: Stock is only 5% above 52w low
            df_fail_low = self._generate_synthetic_df(250, trend_start=190.0, trend_end=200.0)
            df_fail_low.iloc[10, df_fail_low.columns.get_loc("Low")] = 195.0
            metrics_low = engine.compute_swing_metrics(df_fail_low)
            self.assertIsNotNone(metrics_low)
            assert metrics_low is not None
            self.assertFalse(metrics_low["above_52w_low"])
            self.assertFalse(metrics_low["qualifies"])

    def test_200_sma_slope_filter(self):
        """Verifies that a declining 200-SMA blocks qualification when sma_200_slope_positive is True."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            engine = SwingTradingEngine(mode="TEST")
            engine.sma_200_slope_positive = True

            # Downtrend that turned into a sudden late bounce, so 200 SMA is declining
            dates = pd.date_range(end=pd.Timestamp.now(), periods=250, freq="B")
            # Starts at 300, falls to 150 over 220 bars, then sharp bounce to 250
            trend = np.concatenate(
                [
                    np.linspace(300.0, 150.0, 220),
                    np.linspace(150.0, 250.0, 30),
                ]
            )
            df_declining_sma = pd.DataFrame(
                {
                    "Open": trend - 1,
                    "High": trend + 3,
                    "Low": trend - 3,
                    "Close": trend,
                    "Volume": np.full(250, 100000.0),
                },
                index=dates,
            )
            df_declining_sma.iloc[-1, df_declining_sma.columns.get_loc("Close")] = 255.0
            df_declining_sma.iloc[-1, df_declining_sma.columns.get_loc("High")] = 258.0
            df_declining_sma.iloc[-1, df_declining_sma.columns.get_loc("Volume")] = 300000.0

            metrics = engine.compute_swing_metrics(df_declining_sma)
            self.assertIsNotNone(metrics)
            assert metrics is not None
            # 200 SMA slope should fail because 200-day rolling mean was higher 20 days ago
            self.assertFalse(metrics["sma_200_slope_pass"])
            self.assertFalse(metrics["qualifies"])

    def test_daily_turnover_liquidity_floor(self):
        """Verifies that stocks with average daily turnover below min_daily_turnover_cr are rejected."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            engine = SwingTradingEngine(mode="TEST")
            engine.min_daily_turnover_cr = 1.0  # ₹1 Crore minimum daily turnover

            # Stock price = ₹50, Volume = 5,000 shares/day -> Turnover = ₹2.5 Lakhs (0.025 Cr) << 1 Cr
            df_illiquid = self._generate_synthetic_df(
                250, trend_start=40.0, trend_end=50.0, daily_vol=5000.0
            )
            metrics_illiquid = engine.compute_swing_metrics(df_illiquid)
            self.assertIsNotNone(metrics_illiquid)
            assert metrics_illiquid is not None
            self.assertFalse(metrics_illiquid["turnover_pass"])
            self.assertFalse(metrics_illiquid["qualifies"])

            # Liquid stock: price = ₹1000, Volume = 50,000 shares/day -> Turnover = ₹5 Cr >> 1 Cr
            df_liquid = self._generate_synthetic_df(
                250, trend_start=800.0, trend_end=1000.0, daily_vol=50000.0
            )
            metrics_liquid = engine.compute_swing_metrics(df_liquid)
            self.assertIsNotNone(metrics_liquid)
            assert metrics_liquid is not None
            self.assertTrue(metrics_liquid["turnover_pass"])

    @patch("src.swing.swing_engine.send_telegram_alert")
    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    @patch("src.swing.swing_engine.is_market_open")
    def test_time_stop_exit_for_stagnant_position(self, mock_is_open, mock_reg, mock_tg):
        """A position held >= max_holding_days with stagnant profit (<5%) triggers a Time-Stop exit."""
        mock_is_open.return_value = (True, "Open")
        mock_reg.return_value = {"status": "VALID", "has_critical_issue": False}

        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="TEST")
            engine = SwingTradingEngine(mode="TEST", order_manager=om)
            engine.time_stop_mode = "fixed"
            engine.max_holding_days = 30

            # 1. Add position entered 35 days ago (stagnant return: entry 1000, CMP 1020 = +2.0% < 5%)
            past_date = (datetime.now(IST) - timedelta(days=35)).strftime("%Y-%m-%d %H:%M:%S")
            engine.portfolio_mgr.add_position(
                symbol="WIPRO",
                entry_price=1000.0,
                quantity=10,
                stop_loss=920.0,
                trail_ema=980.0,
                target_1=1150.0,
                target_2=1250.0,
            )
            # Override entry_time to 35 days ago
            engine.portfolio_mgr.update_position("WIPRO", {"entry_time": past_date})

            df_curr = pd.DataFrame(
                {
                    "Open": [1015.0],
                    "High": [1025.0],
                    "Low": [1010.0],
                    "Close": [1020.0],  # +2.0% gain, above 50-EMA (980) and above SL (920)
                    "Volume": [100000],
                }
            )
            engine.fetch_daily_candles = MagicMock(return_value=df_curr)  # type: ignore

            exits = engine.manage_open_positions(ignore_hours=True)

            self.assertEqual(len(exits), 1)
            trade = exits[0]
            self.assertEqual(trade["symbol"], "WIPRO")
            self.assertIn("Time-Stop Hit", trade["exit_reason"])
            # Portfolio should now be empty
            self.assertEqual(len(engine.portfolio_mgr.load_portfolio()), 0)


if __name__ == "__main__":
    unittest.main()
