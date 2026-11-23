"""
Unit tests for Swing Trading CNC Strategies:
1. RSI Calculation (Wilder's smoothed RSI for 2-period and 14-period)
2. Strategy 2: Larry Connors RSI(2) Mean-Reversion (Scanning, Qualification, Sizing, and Exits)
3. Strategy 4: Sector Momentum Rotation (Sector Relative Strength ranking and Filtering)
4. Multi-Strategy Mode execution & strategy-specific position tracking
"""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytz

from src.common.indicators import calculate_rsi
from src.swing.swing_engine import SwingTradingEngine

IST = pytz.timezone("Asia/Kolkata")


class TestSwingStrategies(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _generate_price_series(
        self,
        n_bars: int = 250,
        trend_start: float = 100.0,
        trend_end: float = 200.0,
        daily_vol: float = 100000.0,
        base_date: pd.Timestamp | None = None,
    ) -> pd.DataFrame:
        end_ts = base_date or pd.Timestamp("2026-01-01")
        dates = pd.date_range(end=end_ts, periods=n_bars, freq="B")
        trend = np.linspace(trend_start, trend_end, n_bars)
        close = trend.copy()
        high = close + 2.0
        low = close - 2.0
        open_p = close - 0.5
        volume = np.full(n_bars, daily_vol)
        return pd.DataFrame(
            {"Open": open_p, "High": high, "Low": low, "Close": close, "Volume": volume},
            index=dates,
        )

    def test_calculate_rsi_edge_cases_and_accuracy(self):
        """Tests Wilder's RSI on strictly rising, strictly falling, and 2-period swings."""
        # Monotonically increasing -> RSI should approach 100
        rising = pd.Series([10.0 + i for i in range(20)])
        rsi_rising = calculate_rsi(rising, period=2)
        self.assertAlmostEqual(float(rsi_rising.iloc[-1]), 100.0, places=1)

        # Monotonically falling -> RSI should approach 0
        falling = pd.Series([100.0 - i * 2 for i in range(20)])
        rsi_falling = calculate_rsi(falling, period=2)
        self.assertAlmostEqual(float(rsi_falling.iloc[-1]), 0.0, places=1)

        # Flat prices -> 50.0
        flat = pd.Series([50.0] * 20)
        rsi_flat = calculate_rsi(flat, period=2)
        self.assertEqual(float(rsi_flat.iloc[-1]), 50.0)

        # DataFrame input support
        df_rising = pd.DataFrame({"Close": rising})
        rsi_df = calculate_rsi(df_rising, period=2)
        self.assertAlmostEqual(float(rsi_df.iloc[-1]), 100.0, places=1)

    def test_rsi2_mean_reversion_qualification(self):
        """Verifies Connors RSI(2) setup qualifies when Close > 200 SMA, Close < 5 SMA, and RSI(2) <= 10."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            engine = SwingTradingEngine(mode="TEST")
            engine.strategy_type = "RSI2_MEAN_REVERSION"
            engine.rsi2_entry_threshold = 10.0

            # Base uptrend above 200 SMA (starts at 100, reaches 200)
            df = self._generate_price_series(n_bars=250, trend_start=100.0, trend_end=200.0)
            # Create a 2-day sharp selloff to plunge RSI(2) <= 10 and Close < 5 SMA
            # Bar -2 drops from 200 to 180, Bar -1 drops to 160 (still well above 200 SMA which is ~150)
            df.iloc[-2, df.columns.get_loc("Close")] = 180.0
            df.iloc[-2, df.columns.get_loc("Low")] = 179.0
            df.iloc[-1, df.columns.get_loc("Close")] = 160.0
            df.iloc[-1, df.columns.get_loc("Low")] = 159.0

            metrics = engine.compute_swing_metrics(df)
            self.assertIsNotNone(metrics)
            assert metrics is not None
            self.assertTrue(metrics["current_price"] > metrics["sma_200"])
            self.assertTrue(metrics["current_price"] < metrics["sma_5"])
            self.assertLessEqual(metrics["rsi2"], 10.0)
            self.assertTrue(metrics["is_rsi2_setup"])

            # Test failure: If Close < 200 SMA, it must NOT qualify
            df_bear = df.copy()
            # Push price down to 80 (below 200 SMA)
            df_bear.iloc[-1, df_bear.columns.get_loc("Close")] = 80.0
            metrics_bear = engine.compute_swing_metrics(df_bear)
            self.assertIsNotNone(metrics_bear)
            assert metrics_bear is not None
            self.assertFalse(metrics_bear["is_rsi2_setup"])

    def test_rsi2_mean_reversion_exit_conditions(self):
        """Verifies RSI-2 position exits on 5-SMA reversion, RSI(2) >= 70, or 7-day time-stop."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            engine = SwingTradingEngine(mode="TEST")
            engine.strategy_type = "RSI2_MEAN_REVERSION"
            engine.rsi2_exit_threshold = 70.0
            engine.rsi2_max_holding_days = 7

            # Add an active RSI-2 position
            pos = engine.portfolio_mgr.add_position(
                symbol="TCS",
                entry_price=1000.0,
                quantity=10,
                stop_loss=950.0,
                trail_ema=980.0,
                target_1=1050.0,
                target_2=1080.0,
                conviction_score=85.0,
                strategy="RSI2_MEAN_REVERSION",
            )
            self.assertEqual(pos["strategy"], "RSI2_MEAN_REVERSION")

            # 1. Exit via 5-day SMA mean reversion
            # Current price (1030) >= 5-day SMA (1010)
            df_exit_sma = self._generate_price_series(
                n_bars=30, trend_start=1000.0, trend_end=1030.0
            )
            with (
                patch.object(engine, "fetch_daily_candles", return_value=df_exit_sma),
                patch("src.swing.swing_engine.is_market_open", return_value=(True, "Open")),
            ):
                exits = engine.manage_open_positions(ignore_hours=True)
                self.assertEqual(len(exits), 1)
                self.assertIn("RSI(2) Mean-Reversion Target Hit", exits[0]["exit_reason"])

            # 2. Re-add position and test Exit via 7-day Time-Stop
            engine.portfolio_mgr.add_position(
                symbol="TCS",
                entry_price=1000.0,
                quantity=10,
                stop_loss=950.0,
                trail_ema=980.0,
                target_1=1050.0,
                target_2=1080.0,
                conviction_score=85.0,
                strategy="RSI2_MEAN_REVERSION",
            )
            # Update entry_date and entry_time to 10 days ago
            ten_days_ago = (datetime.now(IST) - timedelta(days=10)).strftime("%Y-%m-%d")
            engine.portfolio_mgr.update_position(
                "TCS",
                {
                    "entry_date": ten_days_ago,
                    "entry_time": f"{ten_days_ago} 09:15:00 IST",
                },
            )

            # Create flat price at 990 (below 5-SMA so SMA target not hit, RSI around 50)
            df_stagnant = pd.DataFrame(
                {
                    "Open": [990.0] * 20,
                    "High": [995.0] * 20,
                    "Low": [985.0] * 20,
                    "Close": [990.0] * 20,
                    "Volume": [50000.0] * 20,
                },
                index=pd.date_range(end=pd.Timestamp.now(), periods=20, freq="B"),
            )
            # Make 5-SMA 1000 by having previous bars higher
            df_stagnant.iloc[-5:-1, df_stagnant.columns.get_loc("Close")] = 1010.0

            with (
                patch.object(engine, "fetch_daily_candles", return_value=df_stagnant),
                patch("src.swing.swing_engine.is_market_open", return_value=(True, "Open")),
            ):
                exits = engine.manage_open_positions(ignore_hours=True)
                self.assertEqual(len(exits), 1)
                self.assertIn("RSI(2) Time-Stop Hit", exits[0]["exit_reason"])

    def test_sector_momentum_rotation_scan_and_boost(self):
        """Verifies sector relative strength rankings boost top sectors and filter out laggards."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch(
                "src.common.config.KNOWN_SECTOR_MAP", {"INFY": "IT", "TCS": "IT", "SBIN": "BANKING"}
            ),
        ):
            engine = SwingTradingEngine(mode="TEST")
            engine.strategy_type = "SECTOR_ROTATION"
            engine.sector_rotation_top_n = 1
            engine.sector_rotation_min_rs = 0.0
            engine.watchlist = ["INFY", "SBIN"]

            # Benchmark flat
            now_ts = pd.Timestamp("2026-01-01")
            bench_df = pd.DataFrame(
                {"Close": [20000.0] * 100},
                index=pd.date_range(end=now_ts, periods=100, freq="B"),
            )

            # INFY (IT) has huge outperformance (+20% vs benchmark) and volume breakout
            df_infy = self._generate_price_series(
                250, trend_start=100.0, trend_end=200.0, base_date=now_ts
            )
            df_infy.iloc[-1, df_infy.columns.get_loc("Close")] = 205.0  # Breakout
            df_infy.iloc[-2:, df_infy.columns.get_loc("Volume")] = 200000.0  # 2.0x RVol

            # SBIN (BANKING) has underperformance / flat
            df_sbin = self._generate_price_series(
                250, trend_start=150.0, trend_end=150.0, base_date=now_ts
            )

            def mock_fetch(sym):
                if sym == "INFY":
                    return df_infy
                elif sym == "SBIN":
                    return df_sbin
                return None

            with (
                patch.object(engine, "fetch_daily_candles", side_effect=mock_fetch),
                patch.object(engine, "_get_benchmark_candles", return_value=bench_df),
                patch(
                    "src.swing.swing_engine.check_symbol_regulatory_flags",
                    return_value={"status": "PASSED", "risk_level": "SAFE"},
                ),
            ):
                candidates = engine.scan_watchlist()
                symbols = [c["symbol"] for c in candidates]
                # INFY should qualify because IT is the #1 leading sector
                self.assertIn("INFY", symbols)
                # SBIN should be excluded because BANKING is not in top 1 sector
                self.assertNotIn("SBIN", symbols)

                infy_cand = next(c for c in candidates if c["symbol"] == "INFY")
                self.assertEqual(infy_cand["strategy"], "SECTOR_ROTATION")
                # Conviction score should have received +10 bonus
                self.assertGreaterEqual(infy_cand["conviction_score"], 80.0)

    def test_multi_strategy_coexistence(self):
        """Verifies multi-strategy scan tags setups correctly as RSI2_MEAN_REVERSION or STAGE2_BREAKOUT."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            engine = SwingTradingEngine(mode="TEST")
            engine.strategy_type = "MULTI_STRATEGY"
            engine.watchlist = ["RELIANCE", "TCS"]

            # RELIANCE: Stage 2 breakout setup
            df_rel = self._generate_price_series(250, trend_start=100.0, trend_end=200.0)
            df_rel.iloc[-1, df_rel.columns.get_loc("Close")] = 205.0
            df_rel.iloc[-2:, df_rel.columns.get_loc("Volume")] = 200000.0

            # TCS: RSI(2) oversold setup
            df_tcs = self._generate_price_series(250, trend_start=100.0, trend_end=200.0)
            df_tcs.iloc[-2, df_tcs.columns.get_loc("Close")] = 180.0
            df_tcs.iloc[-1, df_tcs.columns.get_loc("Close")] = 160.0

            def mock_fetch(sym):
                if sym == "RELIANCE":
                    return df_rel
                elif sym == "TCS":
                    return df_tcs
                return None

            with (
                patch.object(engine, "fetch_daily_candles", side_effect=mock_fetch),
                patch.object(engine, "_get_benchmark_candles", return_value=None),
                patch(
                    "src.swing.swing_engine.check_symbol_regulatory_flags",
                    return_value={"status": "PASSED", "risk_level": "SAFE"},
                ),
            ):
                candidates = engine.scan_watchlist()
                strat_by_sym = {c["symbol"]: c["strategy"] for c in candidates}
                self.assertEqual(strat_by_sym.get("RELIANCE"), "STAGE2_BREAKOUT")
                self.assertEqual(strat_by_sym.get("TCS"), "RSI2_MEAN_REVERSION")


if __name__ == "__main__":
    unittest.main()
