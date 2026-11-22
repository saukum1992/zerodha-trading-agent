import unittest
from datetime import datetime
from datetime import time as dtime

import pandas as pd
import pytz

from src.intraday.backtester import IntradayBacktester
from src.intraday.base_strategy import BaseStrategy


class MockAlwaysBuyStrategy(BaseStrategy):
    def __init__(self):
        super().__init__(name="MockAlwaysBuy")

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()
        data["signal"] = 1
        return data


class TestIntradayBacktester(unittest.TestCase):
    def setUp(self):
        # Generate 1 trading day of 15-minute candles (09:15 to 15:30)
        ist = pytz.timezone("Asia/Kolkata")
        date_str = "2026-11-20"
        times = [
            dtime(9, 15),
            dtime(9, 30),
            dtime(9, 45),
            dtime(10, 0),
            dtime(10, 15),
            dtime(10, 30),
            dtime(10, 45),
            dtime(11, 0),
            dtime(11, 15),
            dtime(11, 30),
            dtime(11, 45),
            dtime(12, 0),
            dtime(12, 15),
            dtime(12, 30),
            dtime(12, 45),
            dtime(13, 0),
            dtime(13, 15),
            dtime(13, 30),
            dtime(13, 45),
            dtime(14, 0),
            dtime(14, 15),
            dtime(14, 30),
            dtime(14, 45),
            dtime(15, 0),
            dtime(15, 15),
            dtime(15, 30),
        ]
        timestamps = [
            ist.localize(datetime.combine(datetime.strptime(date_str, "%Y-%m-%d").date(), t))
            for t in times
        ]
        prices = [100.0 + (i * 0.1) for i in range(len(times))]
        self.df = pd.DataFrame(
            {
                "Open": prices,
                "High": [p + 0.5 for p in prices],
                "Low": [p - 0.5 for p in prices],
                "Close": prices,
                "Volume": [10000] * len(times),
            },
            index=pd.DatetimeIndex(timestamps),
        )

    def test_mandatory_mis_squareoff_at_1515(self):
        strat = MockAlwaysBuyStrategy()
        backtester = IntradayBacktester(
            strategy=strat,
            initial_capital=100_000.0,
            use_closed_candles=False,
            use_trailing_sl=False,
            use_time_stop=False,
        )
        res = backtester.run("MOCK", self.df)

        self.assertGreater(res["total_trades"], 0)
        # Verify that the trade that was held into the close was squared off at 15:15
        last_trade = res["trades"][-1]
        self.assertIn("MIS Square-Off", last_trade.reason)
        # Verify charges were calculated and deducted
        self.assertGreater(last_trade.charges, 0.0)
        self.assertEqual(last_trade.net_pnl, round(last_trade.gross_pnl - last_trade.charges, 2))

    def test_midday_blackout_and_window_filter(self):
        strat = MockAlwaysBuyStrategy()
        backtester = IntradayBacktester(
            strategy=strat,
            entry_start_time=dtime(9, 45),
            entry_end_time=dtime(14, 15),
            midday_start_time=dtime(11, 30),
            midday_end_time=dtime(13, 15),
            use_closed_candles=False,
        )
        res = backtester.run("MOCK", self.df)
        for t in res["trades"]:
            entry_t = t.entry_date.time()
            self.assertGreaterEqual(entry_t, dtime(9, 45))
            self.assertLessEqual(entry_t, dtime(14, 15))
            self.assertFalse(dtime(11, 30) <= entry_t <= dtime(13, 15))


if __name__ == "__main__":
    unittest.main()
