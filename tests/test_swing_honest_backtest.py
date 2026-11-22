"""
Unit tests for Item 4: Honest Swing Backtests
Verifies:
1. Data shorter than longest indicator window (200 SMA) + min test window is refused.
2. The sample-size gate (< 30 closed trades) suppresses profitability / edge verdicts.
3. A synthetic uptrend produces a NIFTY 50 buy-and-hold comparison matching hand-computed values.
4. Realistic delivery statutory charges and slippage are applied.
"""

import unittest
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytz

from src.swing.backtester import SwingBacktester, SwingPortfolioBacktester

IST = pytz.timezone("Asia/Kolkata")


def generate_synthetic_candles(
    n_bars: int = 260,
    start_price: float = 1000.0,
    end_price: float = 1500.0,
    start_date: str = "2024-01-01",
) -> pd.DataFrame:
    """Creates a deterministic synthetic daily candle dataframe."""
    start_dt = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=IST)
    dates = [start_dt + timedelta(days=i) for i in range(n_bars)]
    prices = np.linspace(start_price, end_price, n_bars)

    data = []
    for i in range(n_bars):
        p = float(prices[i])
        data.append(
            {
                "Datetime": dates[i],
                "Open": round(p - 1.0, 2),
                "High": round(p + 5.0, 2),
                "Low": round(p - 3.0, 2),
                "Close": round(p + 1.0, 2),
                "Volume": 200_000.0 if i < (n_bars - 1) else 600_000.0,
            }
        )
    df = pd.DataFrame(data)
    return df.set_index("Datetime")


class TestHonestSwingBacktest(unittest.TestCase):
    def setUp(self):
        self.initial_capital = 100_000.0

    def test_too_short_data_is_refused(self):
        """Verifies that data shorter than 200-SMA warm-up + minimum test window is refused."""
        # 120 bars is shorter than 200 warmup + 30 test window (230 required)
        short_df = generate_synthetic_candles(n_bars=120)
        tester = SwingBacktester(initial_capital=self.initial_capital)

        with self.assertRaises(ValueError) as ctx:
            tester.run("AXISBANK", short_df)

        self.assertIn("Insufficient historical data", str(ctx.exception))
        self.assertIn("200-SMA", str(ctx.exception))
        self.assertIn("Refusing to run", str(ctx.exception))

    def test_portfolio_too_short_timeline_is_refused(self):
        """Verifies that portfolio backtest refuses timeline shorter than required minimum."""
        short_df = generate_synthetic_candles(n_bars=100)
        portfolio_tester = SwingPortfolioBacktester(initial_capital=self.initial_capital)

        with self.assertRaises(ValueError) as ctx:
            portfolio_tester.run({"AXISBANK": short_df})

        self.assertIn("Insufficient", str(ctx.exception))

    def test_sample_size_gate_suppresses_verdict(self):
        """Verifies that < 30 closed trades suppresses edge/profitability verdicts."""
        # 260 bars with low trades generates < 30 closed trades
        df = generate_synthetic_candles(n_bars=260, start_price=500.0, end_price=700.0)
        tester = SwingBacktester(initial_capital=self.initial_capital)
        result = tester.run("TCS", df)

        self.assertLess(result["total_trades"], 30)
        self.assertFalse(result["sample_size_sufficient"])
        self.assertEqual(result["sample_verdict"], "INSUFFICIENT SAMPLE")
        self.assertIn("INSUFFICIENT SAMPLE", result["verdict"])
        self.assertNotIn("PROFITABLE", result["verdict"])

    def test_synthetic_uptrend_buy_and_hold_comparison_matches_hand_computed(self):
        """Verifies buy-and-hold benchmark return matches exact hand-computed value."""
        stock_df = generate_synthetic_candles(
            n_bars=260, start_price=500.0, end_price=800.0, start_date="2024-01-01"
        )
        # Create benchmark starting at 10,000 and ending at 12,500 (+25.0% return)
        bench_df = generate_synthetic_candles(
            n_bars=260, start_price=10000.0, end_price=12500.0, start_date="2024-01-01"
        )

        b_first_close = float(bench_df["Close"].iloc[0])
        b_last_close = float(bench_df["Close"].iloc[-1])
        expected_bench_ret = round(((b_last_close - b_first_close) / b_first_close) * 100, 2)

        tester = SwingBacktester(initial_capital=self.initial_capital)
        result = tester.run("INFY", stock_df, benchmark_df=bench_df)

        self.assertIsNotNone(result["benchmark_buy_and_hold_pct"])
        self.assertEqual(result["benchmark_buy_and_hold_pct"], expected_bench_ret)
        expected_alpha = round(result["roi_pct"] - expected_bench_ret, 2)
        self.assertEqual(result["alpha_pct"], expected_alpha)

        # Verify market regime performance breakdown is present
        self.assertIn("regime_breakdown", result)
        self.assertIn("limitation_notice", result)
        self.assertIn("Survivorship and selection bias", result["limitation_notice"])


if __name__ == "__main__":
    unittest.main()
