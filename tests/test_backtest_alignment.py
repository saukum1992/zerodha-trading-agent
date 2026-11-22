import unittest

import pandas as pd

from src.intraday.backtester import IntradayBacktester
from src.intraday.base_strategy import BaseStrategy


class DummyStrategy(BaseStrategy):
    """Deterministic strategy that returns pre-computed signals."""

    def __init__(self, signals: list[int]):
        super().__init__(name="DummyStrategy")
        self.signals = signals

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        df["signal"] = self.signals
        return df


class TestBacktestAlignment(unittest.TestCase):
    def test_intra_bar_trailing_stop_look_ahead_trap(self):
        """
        Verify that trailing stop cannot peek at current bar's High before checking Low.
        In this synthetic test:
          - Bar 0 (09:30): Generates BUY signal, Close=100.0, ATR=2.0.
          - Bar 1 (09:45): Enters at Open=100.0. SL=97.60, Target=104.0. Bar range: High=101.0, Low=99.0, Close=100.5.
          - Bar 2 (10:00): Open=100.5. Bar experiences a wide swing: High=108.0, Low=95.0.
        Buggy logic: Updates peak_price to 108.0, raises SL to 106.0, then checks Low=95 <= 106.0 and exits at Open=100.5 with a profit.
        Aligned logic: Uses Bar 1 peak (101.0, SL=97.60). Low=95.0 hits SL at 97.60 for a loss.
        """
        dates = pd.to_datetime(
            [
                "2026-11-20 09:30:00+05:30",
                "2026-11-20 09:45:00+05:30",
                "2026-11-20 10:00:00+05:30",
                "2026-11-20 10:15:00+05:30",
            ]
        )

        df = pd.DataFrame(
            {
                "Open": [100.0, 100.0, 100.5, 96.0],
                "High": [101.0, 101.0, 108.0, 97.0],
                "Low": [99.0, 99.0, 95.0, 94.0],
                "Close": [100.0, 100.5, 96.0, 95.0],
                "Volume": [10000, 10000, 10000, 10000],
            },
            index=dates,
        )

        signals = [1, 0, 0, 0]
        strategy = DummyStrategy(signals)
        backtester = IntradayBacktester(strategy=strategy, slippage_pct=0.0005)

        results = backtester.run(symbol="TEST_STOCK", df=df)
        trades = results["trades"]

        self.assertEqual(len(trades), 1)
        t = trades[0]

        # In aligned execution, Bar 2 hits Stop Loss for a loss, NOT an inflated profit
        self.assertEqual(t.reason, "Stop Loss Hit")
        self.assertLess(t.exit_price, t.entry_price)
        self.assertLess(t.net_pnl, 0.0)

    def test_entry_and_strategy_exit_fill_at_next_bar_open(self):
        """
        Verify that entry fills at open[i] when bar i-1 has signal=1,
        and strategy exit fills at open[i] when bar i-1 has signal=-1.
        """
        dates = pd.to_datetime(
            [
                "2026-11-20 09:30:00+05:30",  # Bar 0: Signal = 1
                "2026-11-20 09:45:00+05:30",  # Bar 1: Enters at Open=102.0. Signal = -1
                "2026-11-20 10:00:00+05:30",  # Bar 2: Exits at Open=105.0
            ]
        )

        df = pd.DataFrame(
            {
                "Open": [100.0, 102.0, 105.0],
                "High": [101.0, 103.0, 106.0],
                "Low": [99.0, 101.5, 104.0],
                "Close": [100.0, 102.5, 105.5],
                "Volume": [10000, 10000, 10000],
            },
            index=dates,
        )

        signals = [1, -1, 0]
        strategy = DummyStrategy(signals)
        slip = 0.001  # 0.1%
        backtester = IntradayBacktester(strategy=strategy, slippage_pct=slip)

        results = backtester.run(symbol="TEST_STOCK", df=df)
        trades = results["trades"]

        self.assertEqual(len(trades), 1)
        t = trades[0]

        # Entry should be at Bar 1 Open * (1 + slip) = 102.0 * 1.001 = 102.102 -> round 102.10
        expected_entry = round(102.0 * (1.0 + slip), 2)
        # Exit should be at Bar 2 Open * (1 - slip) = 105.0 * 0.999 = 104.895 -> round 104.90
        expected_exit = round(105.0 * (1.0 - slip), 2)

        self.assertEqual(t.entry_price, expected_entry)
        self.assertEqual(t.exit_price, expected_exit)
        self.assertEqual(t.reason, "Strategy Exit Signal")


if __name__ == "__main__":
    unittest.main()
