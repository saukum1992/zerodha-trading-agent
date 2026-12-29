"""Unit tests for src/swing/liquid_cash.py (LIQUIDCASE PAPER sweep)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from src.swing.liquid_cash import LiquidCashSweepManager, calc_liquid_etf_charges


class TestLiquidCashSweepManager(unittest.TestCase):
    def test_calc_liquid_etf_charges(self) -> None:
        buy_fee = calc_liquid_etf_charges("BUY", 50_000.0)
        sell_fee = calc_liquid_etf_charges("SELL", 50_000.0)
        self.assertGreater(buy_fee, 0.0)
        self.assertGreater(sell_fee, 15.93)  # includes flat DP charge
        self.assertEqual(calc_liquid_etf_charges("SELL", 0.0), 0.0)

    def test_park_accrue_redeem_t0_t1_and_settle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = LiquidCashSweepManager(
                mode="PAPER",
                enabled=True,
                symbol="LIQUIDCASE",
                min_park_amount=15_000.0,
                cash_buffer=2_000.0,
                data_dir=Path(td),
            )
            # Below minimum -> no park
            u, gross, fee = mgr.park_idle_cash(10_000.0, today=date(2026, 12, 28), price=100.0)
            self.assertEqual((u, gross, fee), (0, 0.0, 0.0))

            # Park ₹52,000 (keeps ₹2,000 buffer -> ~₹50,000 invested)
            u, gross, fee = mgr.park_idle_cash(52_000.0, today=date(2026, 12, 28), price=100.0)
            self.assertGreater(u, 490)
            self.assertGreater(gross, 49_000.0)
            self.assertGreater(fee, 0.0)

            # Accrue daily yield once per trading day
            d1 = mgr.accrue_daily_yield(today=date(2026, 12, 29), market_price=100.03)
            self.assertGreater(d1, 0.0)
            d1_dup = mgr.accrue_daily_yield(today=date(2026, 12, 29), market_price=100.05)
            self.assertEqual(d1_dup, 0.0)

            # Redeem ₹20,000 -> 80% T+0, 20% T+1
            t0, t1, r_fee = mgr.redeem_for_buy(20_000.0, today=date(2026, 12, 29), price=100.03)
            self.assertGreaterEqual(t0, 20_000.0)
            self.assertGreater(t1, 0.0)
            self.assertGreater(r_fee, 15.93)
            self.assertGreater(mgr.pending_t1_cash, 0.0)

            # Same day does not settle T+1
            self.assertEqual(mgr.settle_pending_cash(today=date(2026, 12, 29)), 0.0)
            # Next trading day releases T+1
            settled = mgr.settle_pending_cash(today=date(2026, 12, 30))
            self.assertAlmostEqual(settled, t1, places=2)
            self.assertEqual(mgr.pending_t1_cash, 0.0)

            lines = mgr.format_status_lines()
            self.assertTrue(any("LIQUIDCASE" in ln for ln in lines))

    def test_disabled_in_live_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = LiquidCashSweepManager(mode="LIVE", enabled=True, data_dir=Path(td))
            self.assertFalse(mgr.enabled)
            self.assertEqual(mgr.park_idle_cash(100_000.0), (0, 0.0, 0.0))
            self.assertEqual(mgr.format_status_lines(), [])


if __name__ == "__main__":
    unittest.main()
