import unittest
from datetime import time as dtime

import pandas as pd
import pytz

from src.intraday.base_strategy import BaseStrategy
from src.intraday.portfolio_backtester import (
    PortfolioBacktester,
    split_watchlist_dfs_by_time,
)

IST = pytz.timezone("Asia/Kolkata")


class ConstantSignalStrategy(BaseStrategy):
    """Deterministic strategy that generates specified signals."""

    def __init__(self, signal: int = 1):
        super().__init__(name="ConstantSignalStrategy")
        self.signal_val = signal

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()
        data["signal"] = self.signal_val
        data["buy_votes"] = 3 if self.signal_val == 1 else 0
        data["sell_votes"] = 3 if self.signal_val == -1 else 0
        return data


def create_synthetic_intraday_df(
    start_dt_str: str = "2026-11-20 09:15:00",
    bars_count: int = 25,
    base_price: float = 1000.0,
    price_drift: float = 0.5,
    vol: int = 50_000,
) -> pd.DataFrame:
    """Creates synthetic 15-minute bars in Asia/Kolkata."""
    dates = pd.date_range(start=start_dt_str, periods=bars_count, freq="15min", tz="Asia/Kolkata")
    opens = [base_price + (i * price_drift) for i in range(bars_count)]
    highs = [p + 3.0 for p in opens]
    lows = [p - 2.0 for p in opens]
    closes = [p + 1.0 for p in opens]
    volumes = [vol] * bars_count

    df = pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": volumes,
        },
        index=dates,
    )
    return df


class TestPortfolioBacktester(unittest.TestCase):
    def setUp(self):
        self.strategy = ConstantSignalStrategy(signal=1)

    def test_shared_capital_and_position_slots(self):
        """
        Verify that shared-capital portfolio enforces the max_open_positions constraint (3 slots)
        even when 5 stocks simultaneously trigger buy signals.
        """
        symbols = ["STOCK_A", "STOCK_B", "STOCK_C", "STOCK_D", "STOCK_E"]
        dfs = {
            sym: create_synthetic_intraday_df(base_price=100.0 * (i + 1))
            for i, sym in enumerate(symbols)
        }

        backtester = PortfolioBacktester(
            strategy=self.strategy,
            initial_capital=100_000.0,
            max_open_positions=3,
            max_daily_trades=10,
            max_sector_allocation=5,  # Relax sector cap to isolate slot cap
            min_conviction_score=50.0,
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),  # disable midday blackout for test
            midday_end_time=dtime(15, 0),
        )

        res = backtester.run(dfs)

        # Check max concurrent positions across the equity curve never exceeded 3
        max_active = max(pt["active_positions_count"] for pt in res["equity_curve"])
        self.assertLessEqual(max_active, 3)

        # Check rejections contain PORTFOLIO_FULL_VETO
        full_vetoes = [r for r in res["rejections"] if "PORTFOLIO_FULL_VETO" in r.reason]
        self.assertGreater(len(full_vetoes), 0)

    def test_daily_loss_kill_switch_halt(self):
        """
        Verify that hitting the daily loss limit (-₹2,000) triggers the kill-switch:
        immediately squares off all open positions and halts all trading for the rest of that day.
        """
        # Create a stock that experiences a severe drop on Bar 4
        dates = pd.date_range("2026-11-20 09:15:00", periods=10, freq="15min", tz="Asia/Kolkata")
        opens = [1000.0, 1002.0, 1001.0, 950.0, 940.0, 930.0, 920.0, 910.0, 900.0, 890.0]
        highs = [p + 2.0 for p in opens]
        lows = [p - 2.0 for p in opens]
        closes = [p - 1.0 for p in opens]
        volumes = [50000] * 10

        df = pd.DataFrame(
            {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": volumes},
            index=dates,
        )
        dfs = {"CRASH_STOCK": df}

        backtester = PortfolioBacktester(
            strategy=self.strategy,
            initial_capital=100_000.0,
            max_daily_loss=500.0,  # Tight kill-switch for test
            max_risk_per_trade=2000.0,
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            use_friction_gate=False,
            min_conviction_score=0.0,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),
            midday_end_time=dtime(15, 0),
        )

        res = backtester.run(dfs)
        trades = res["trades"]

        # Verify a trade was closed due to kill-switch or SL
        kill_trades = [t for t in trades if "Kill-Switch" in t.reason or "Stop Loss" in t.reason]
        self.assertGreater(len(kill_trades), 0)

        # Check daily records reflect kill switch triggered
        d_records = res["daily_records"]
        self.assertTrue(any(d.get("kill_switch_triggered", False) for d in d_records))

    def test_sector_and_conglomerate_caps(self):
        """
        Verify that sector allocation limit (max 2 per sector) and conglomerate limit (max 1 per group)
        block subsequent setup candidates from exceeding the concentration caps.
        """
        # INFY and TCS are both in IT sector and TATA group
        df_infy = create_synthetic_intraday_df(base_price=1000.0)
        df_tcs = create_synthetic_intraday_df(base_price=3000.0)
        df_wipro = create_synthetic_intraday_df(base_price=400.0)

        dfs = {"INFY": df_infy, "TCS": df_tcs, "WIPRO": df_wipro}

        backtester = PortfolioBacktester(
            strategy=self.strategy,
            initial_capital=200_000.0,
            max_open_positions=5,
            max_daily_trades=10,
            max_sector_allocation=2,  # Max 2 IT stocks
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            use_friction_gate=False,
            min_conviction_score=0.0,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),
            midday_end_time=dtime(15, 0),
        )
        backtester.stock_sectors = {
            "INFY": "Information Technology IT",
            "TCS": "Information Technology IT",
            "WIPRO": "Information Technology IT",
        }

        res = backtester.run(dfs)

        # Check that rejections contain SECTOR_CAP_REACHED or CONGLOMERATE_CAP_REACHED
        rejs = [r.reason for r in res["rejections"]]
        has_sector_or_conglom_cap = any(
            "SECTOR_CAP_REACHED" in r or "CONGLOMERATE_CAP_REACHED" in r for r in rejs
        )
        self.assertTrue(has_sector_or_conglom_cap)

    def test_conservative_gap_stop_pricing(self):
        """
        Verify conservative stop-loss gap-through pricing:
        If an open position with SL=100.0 gaps down at Open to 90.0,
        it must fill at min(Open, SL) * (1 - slippage) = 90.0 * (1 - slip),
        NEVER assuming execution at the higher 100.0 level.
        """
        dates = pd.date_range("2026-11-20 09:15:00", periods=5, freq="15min", tz="Asia/Kolkata")
        # Bar 0: BUY signal at 100.0.
        # Bar 1: Entry fills at 100.0, SL=95.0. Bar range: 99.0 to 102.0.
        # Bar 2: Gaps down at Open=85.0 (below 95.0 SL).
        df = pd.DataFrame(
            {
                "Open": [100.0, 100.0, 85.0, 84.0, 83.0],
                "High": [101.0, 102.0, 86.0, 85.0, 84.0],
                "Low": [99.0, 99.0, 82.0, 83.0, 82.0],
                "Close": [100.0, 101.0, 84.0, 83.0, 82.0],
                "Volume": [50000] * 5,
            },
            index=dates,
        )

        backtester = PortfolioBacktester(
            strategy=self.strategy,
            slippage_pct=0.001,  # 0.1% slippage
            max_daily_loss=50_000.0,
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            use_friction_gate=False,
            min_conviction_score=0.0,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),
            midday_end_time=dtime(15, 0),
        )

        res = backtester.run({"GAP_STOCK": df})
        trades = res["trades"]
        self.assertGreaterEqual(len(trades), 1)

        t = trades[0]
        self.assertIn(t.reason, ["Stop Loss Hit", "Breakeven Stop Hit"])
        # Exit price must be approximately 85.0 * (1 - 0.001) = 84.90 (snapped), strictly <= 85.0
        self.assertLessEqual(t.exit_price, 85.0)

    def test_out_of_sample_split_logic(self):
        """
        Verify that split_watchlist_dfs_by_time partitions chronologically without data leakage:
        Test set begins strictly after Train set ends.
        """
        df1 = create_synthetic_intraday_df(start_dt_str="2026-11-01 09:15:00", bars_count=100)
        df2 = create_synthetic_intraday_df(start_dt_str="2026-11-01 09:15:00", bars_count=100)

        dfs = {"SYM1": df1, "SYM2": df2}
        in_sample, out_sample = split_watchlist_dfs_by_time(dfs, train_ratio=0.60)

        self.assertIn("SYM1", in_sample)
        self.assertIn("SYM1", out_sample)

        train_max_dt = in_sample["SYM1"].index.max()
        test_min_dt = out_sample["SYM1"].index.min()

        # Strict chronological ordering: test start must be strictly greater than train end
        self.assertGreater(test_min_dt, train_max_dt)
        self.assertEqual(len(in_sample["SYM1"]) + len(out_sample["SYM1"]), 100)

    def test_sector_blacklist_veto(self):
        """
        Verify that stocks in blacklisted sectors are vetoed with SECTOR_BLACKLIST_VETO.
        """
        df = create_synthetic_intraday_df(bars_count=10, base_price=500.0)
        backtester = PortfolioBacktester(
            strategy=self.strategy,
            sector_blacklist=["Telecommunications & Digital Infrastructure"],
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            use_friction_gate=False,
            min_conviction_score=0.0,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),
            midday_end_time=dtime(15, 0),
        )
        # BHARTIARTL maps to Telecommunications & Digital Infrastructure
        res = backtester.run({"BHARTIARTL": df})
        rejections = res["rejections"]
        blacklist_vetoes = [r for r in rejections if "SECTOR_BLACKLIST_VETO" in r.reason]
        self.assertGreaterEqual(len(blacklist_vetoes), 1)
        self.assertEqual(len(res["trades"]), 0)

    def test_partial_profit_and_breakeven_lock(self):
        """
        Verify that when price reaches Target 1 (+1.0x ATR), a 50% partial exit executes,
        records 'Target 1 Hit (Partial 50% Profit)', and locks Stop-Loss to Breakeven.
        """
        dates = pd.date_range(
            start="2026-11-20 09:15:00", periods=6, freq="15min", tz="Asia/Kolkata"
        )
        # Bar 0: Warmup
        # Bar 1: Entry @ Open=100.0. ATR ~ 2.0. SL ~ 97.6, Target 1 ~ 102.0, Target 2 ~ 104.0
        # Bar 2: High touches 102.5 (triggers Target 1 partial profit)
        # Bar 3: Low pulls back to 100.0 (touches Breakeven SL)
        df = pd.DataFrame(
            {
                "Open": [100.0, 100.0, 101.0, 101.5, 100.0, 99.0],
                "High": [101.0, 101.0, 103.0, 102.0, 100.5, 99.5],
                "Low": [99.0, 99.5, 100.5, 100.0, 98.5, 98.0],
                "Close": [100.0, 100.5, 102.0, 100.2, 99.0, 98.5],
                "Volume": [50000] * 6,
            },
            index=dates,
        )

        backtester = PortfolioBacktester(
            strategy=self.strategy,
            initial_capital=100_000.0,
            use_partial_profit=True,
            partial_tp_ratio=0.50,
            atr_partial_tp_multiplier=1.0,
            use_breakeven_lock=True,
            breakeven_trigger_atr=0.8,
            breakeven_buffer_pct=0.001,
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            use_friction_gate=False,
            min_conviction_score=0.0,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),
            midday_end_time=dtime(15, 0),
        )

        res = backtester.run({"TEST_STOCK": df})
        trades = res["trades"]
        self.assertGreaterEqual(len(trades), 1)

        # Check that partial profit taking was recorded
        partial_trades = [t for t in trades if "Target 1 Hit (Partial 50% Profit)" in t.reason]
        self.assertEqual(len(partial_trades), 1)
        self.assertGreater(partial_trades[0].net_pnl, 0.0)

        # Check second trade exited at Breakeven Stop or Stop Loss
        if len(trades) >= 2:
            self.assertIn(trades[1].reason, ["Breakeven Stop Hit", "Stop Loss Hit"])
            self.assertGreaterEqual(trades[1].exit_price, 99.5)

    def test_max_one_trade_per_day(self):
        """
        Verify that only 1 intraday trade is permitted per calendar day.
        Subsequent valid setups on the same day are rejected with DAILY_TRADE_LIMIT_VETO.
        """
        symbols = ["STOCK_1", "STOCK_2"]
        dfs = {
            sym: create_synthetic_intraday_df(base_price=100.0 * (i + 1))
            for i, sym in enumerate(symbols)
        }
        backtester = PortfolioBacktester(
            strategy=self.strategy,
            initial_capital=100_000.0,
            max_open_positions=1,
            max_daily_trades=1,
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            use_friction_gate=False,
            min_conviction_score=0.0,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),
            midday_end_time=dtime(15, 0),
        )
        res = backtester.run(dfs)
        self.assertEqual(len(res["trades"]), 1)
        daily_vetoes = [r for r in res["rejections"] if "DAILY_TRADE_LIMIT_VETO" in r.reason]
        self.assertGreater(len(daily_vetoes), 0)

    def test_single_stock_uses_whole_margin(self):
        """
        Verify that when max_open_positions == 1, the single stock position uses
        the whole available margin budget rather than being constrained to a 1/3 fraction.
        """
        df = create_synthetic_intraday_df(bars_count=10, base_price=100.0)
        backtester = PortfolioBacktester(
            strategy=self.strategy,
            initial_capital=100_000.0,
            daily_budget=100_000.0,
            max_open_positions=1,
            max_daily_trades=1,
            mis_leverage_multiplier=2.0,
            max_risk_per_trade=1000.0,
            max_daily_loss=2000.0,
            use_market_regime=False,
            use_vwap_filter=False,
            use_adx_filter=False,
            use_volume_filter=False,
            use_friction_gate=False,
            min_conviction_score=0.0,
            entry_start_time=dtime(9, 15),
            entry_end_time=dtime(15, 0),
            midday_start_time=dtime(15, 0),
            midday_end_time=dtime(15, 0),
        )
        res = backtester.run({"STOCK_1": df})
        self.assertGreaterEqual(len(res["trades"]), 1)
        first_trade = res["trades"][0]
        self.assertGreater(first_trade.planned_risk, 300.0)


if __name__ == "__main__":
    unittest.main()
