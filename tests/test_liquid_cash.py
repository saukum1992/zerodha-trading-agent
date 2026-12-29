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

    def test_live_mode_fails_closed_without_price_or_order_manager(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = LiquidCashSweepManager(mode="LIVE", enabled=True, data_dir=Path(td))
            self.assertTrue(mgr.enabled)
            # No price fetcher -> refuses to guess 100.0
            self.assertEqual(mgr.park_idle_cash(100_000.0), (0, 0.0, 0.0))
            # Explicit price but no order_manager -> refuses to mutate state
            self.assertEqual(mgr.park_idle_cash(100_000.0, price=105.0), (0, 0.0, 0.0))
            self.assertEqual(mgr.current_value, 0.0)

    def test_live_mode_parks_and_redeems_only_after_broker_fill(self) -> None:
        class FakeOrderMgr:
            def __init__(self) -> None:
                self.calls: list[dict[str, object]] = []
                self.next_status = "COMPLETE"
                self.broker_qty = 0

            def get_broker_cnc_quantity(self, symbol: str) -> int:
                return self.broker_qty

            def place_order(self, **kwargs: object) -> dict[str, object]:
                self.calls.append(kwargs)
                if self.next_status != "COMPLETE":
                    return {"status": self.next_status, "message": "vetoed"}
                qty = int(str(kwargs["quantity"]))
                px = float(str(kwargs["price"]))
                if kwargs["transaction_type"] == "BUY":
                    self.broker_qty += qty
                else:
                    self.broker_qty = max(0, self.broker_qty - qty)
                return {"status": "COMPLETE", "filled_quantity": qty, "average_price": px}

        with tempfile.TemporaryDirectory() as td:
            om = FakeOrderMgr()
            mgr = LiquidCashSweepManager(
                mode="LIVE",
                enabled=True,
                symbol="LIQUIDCASE",
                min_park_amount=15_000.0,
                cash_buffer=2_000.0,
                data_dir=Path(td),
                order_manager=om,
                price_fetcher=lambda _sym: 100.0,
            )
            # Rejected BUY leaves state untouched
            om.next_status = "REJECTED"
            self.assertEqual(mgr.park_idle_cash(52_000.0, today=date(2026, 12, 29)), (0, 0.0, 0.0))
            self.assertEqual(mgr.current_value, 0.0)

            # Confirmed BUY updates state
            om.next_status = "COMPLETE"
            u, gross, fee = mgr.park_idle_cash(52_000.0, today=date(2026, 12, 29))
            self.assertGreater(u, 490)
            self.assertGreater(gross, 49_000.0)
            self.assertGreater(fee, 0.0)
            self.assertEqual(om.calls[-1]["sector"], "Cash / Liquid ETF")
            self.assertEqual(om.calls[-1]["product"], "CNC")

            # Rejected SELL leaves units untouched and returns 0
            om.next_status = "REJECTED"
            self.assertEqual(
                mgr.redeem_for_buy(20_000.0, today=date(2026, 12, 29)), (0.0, 0.0, 0.0)
            )
            self.assertEqual(int(mgr.state["units"]), u)

            # Confirmed SELL reduces units and tracks T+1
            om.next_status = "COMPLETE"
            t0, t1, r_fee = mgr.redeem_for_buy(20_000.0, today=date(2026, 12, 29))
            self.assertGreaterEqual(t0, 20_000.0)
            self.assertGreater(t1, 0.0)
            self.assertGreater(r_fee, 15.93)
            self.assertLess(int(mgr.state["units"]), u)


if __name__ == "__main__":
    unittest.main()
