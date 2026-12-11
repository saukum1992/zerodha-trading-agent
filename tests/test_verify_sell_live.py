"""
Unit tests for `scripts/verify_sell_live.py`.
"""

import importlib.util
import io
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

from tests._isolation import IsolatedTestCase

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "verify_sell_live.py"


def _load_verify_sell_live() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_sell_live", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_sell_live"] = module
    spec.loader.exec_module(module)
    return module


class _FakeKite:
    VARIETY_REGULAR = "regular"
    EXCHANGE_NSE = "NSE"
    TRANSACTION_TYPE_BUY = "BUY"
    TRANSACTION_TYPE_SELL = "SELL"
    PRODUCT_CNC = "CNC"
    PRODUCT_MIS = "MIS"
    ORDER_TYPE_LIMIT = "LIMIT"
    ORDER_TYPE_MARKET = "MARKET"
    VALIDITY_DAY = "DAY"

    def __init__(self, holdings: list[dict[str, Any]] | None = None) -> None:
        self._holdings = holdings or []
        self.placed_orders: list[dict[str, Any]] = []
        self.cancelled_orders: list[tuple[str, str]] = []
        self.status_by_id: dict[str, list[dict[str, Any]]] = {}

    def profile(self) -> dict[str, Any]:
        return {"user_name": "Test User", "user_id": "ZZ0001", "broker": "ZERODHA"}

    def margins(self, segment: str = "equity") -> dict[str, Any]:
        return {"net": 25000.0, "available": {"live_balance": 25000.0}}

    def holdings(self) -> list[dict[str, Any]]:
        return self._holdings

    def positions(self) -> dict[str, list[dict[str, Any]]]:
        return {"net": []}

    def orders(self) -> list[dict[str, Any]]:
        return []

    def instruments(self, exchange: str = "NSE") -> list[dict[str, Any]]:
        return [
            {"tradingsymbol": "MOTHERSON", "tick_size": 0.05},
            {"tradingsymbol": "SUNDRMFAST", "tick_size": 0.10},
        ]

    def quote(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        return {
            s: {
                "last_price": 1070.70 if s.endswith("SUNDRMFAST") else 100.0,
                "lower_circuit_limit": 813.40 if s.endswith("SUNDRMFAST") else 80.0,
                "upper_circuit_limit": 1220.00 if s.endswith("SUNDRMFAST") else 120.0,
            }
            for s in symbols
        }

    def place_order(self, **kwargs: Any) -> str:
        self.placed_orders.append(kwargs)
        order_id = f"ORD_{len(self.placed_orders)}"
        if kwargs.get("order_type") == self.ORDER_TYPE_LIMIT:
            self.status_by_id[order_id] = [{"status": "OPEN", "status_message": None}]
        else:
            self.status_by_id[order_id] = [
                {"status": "COMPLETE", "average_price": 100.0, "status_message": None}
            ]
        return order_id

    def cancel_order(self, variety: str, order_id: str) -> str:
        self.cancelled_orders.append((variety, order_id))
        self.status_by_id[order_id] = [{"status": "CANCELLED", "status_message": None}]
        return order_id

    def order_history(self, order_id: str) -> list[dict[str, Any]]:
        return self.status_by_id.get(order_id, [{"status": "UNKNOWN"}])


class TestVerifySellLive(IsolatedTestCase):
    """Verify preflight, safety guards, limit-cancel, market round-trip, and error diagnosis."""

    def test_preflight_default_places_zero_orders(self) -> None:
        mod = _load_verify_sell_live()
        kite = _FakeKite(
            holdings=[
                {
                    "tradingsymbol": "MOTHERSON",
                    "quantity": 5,
                    "t1_quantity": 0,
                    "authorised_quantity": 0,
                    "last_price": 100.0,
                }
            ]
        )
        stdout_buf = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(mod, "get_kite_client", return_value=kite),
            patch("sys.stdout", stdout_buf),
        ):
            os.environ.pop("CONFIRM_REAL_ORDER", None)
            mod.main(["MOTHERSON"])

        self.assertEqual(kite.placed_orders, [])
        out = stdout_buf.getvalue()
        self.assertIn("PREFLIGHT CHECK (READ-ONLY)", out)
        self.assertIn("Needs eDIS TPIN or DDPI before CNC SELL", out)
        self.assertIn("PreTradeValidator SELL Check (CNC)", out)

    def test_live_mode_blocked_without_confirm_env(self) -> None:
        mod = _load_verify_sell_live()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CONFIRM_REAL_ORDER", None)
            with self.assertRaises(SystemExit) as ctx:
                mod.main(["MOTHERSON", "--mode", "limit-cancel"])
        self.assertEqual(ctx.exception.code, 1)

    def test_compute_safe_limit_sell_price_respects_circuit_and_tick(self) -> None:
        mod = _load_verify_sell_live()
        self.assertEqual(mod.compute_safe_limit_sell_price(100.0, upper_circuit=120.0), 108.0)
        self.assertEqual(mod.compute_safe_limit_sell_price(100.0, upper_circuit=105.0), 104.95)
        with self.assertRaises(ValueError):
            mod.compute_safe_limit_sell_price(105.0, upper_circuit=105.0)

    def test_limit_cancel_mis_places_and_cancels_sell_order(self) -> None:
        mod = _load_verify_sell_live()
        kite = _FakeKite()
        stdout_buf = io.StringIO()
        with (
            patch.dict(os.environ, {"CONFIRM_REAL_ORDER": "YES"}),
            patch.object(mod, "get_kite_client", return_value=kite),
            patch("builtins.input", return_value="MOTHERSON"),
            patch("time.sleep", return_value=None),
            patch("sys.stdout", stdout_buf),
        ):
            mod.main(["MOTHERSON", "--mode", "limit-cancel", "--product", "MIS"])

        self.assertEqual(len(kite.placed_orders), 1)
        order = kite.placed_orders[0]
        self.assertEqual(order["transaction_type"], "SELL")
        self.assertEqual(order["product"], "MIS")
        self.assertEqual(order["order_type"], "LIMIT")
        self.assertEqual(order["quantity"], 1)
        self.assertEqual(order["price"], 108.0)
        self.assertEqual(kite.cancelled_orders, [("regular", "ORD_1")])
        self.assertIn(
            "SUCCESS: Your setup can submit and cancel live Zerodha SELL orders",
            stdout_buf.getvalue(),
        )

    def test_market_cnc_round_trip_buys_then_sells(self) -> None:
        mod = _load_verify_sell_live()
        kite = _FakeKite()
        stdout_buf = io.StringIO()
        with (
            patch.dict(os.environ, {"CONFIRM_REAL_ORDER": "YES"}),
            patch.object(mod, "get_kite_client", return_value=kite),
            patch("builtins.input", return_value="TMPV"),
            patch("time.sleep", return_value=None),
            patch("sys.stdout", stdout_buf),
        ):
            mod.main(["TATAMOTORS", "--mode", "market", "--product", "CNC", "--round-trip"])

        self.assertEqual(len(kite.placed_orders), 2)
        self.assertEqual(kite.placed_orders[0]["tradingsymbol"], "TMPV")
        self.assertEqual(kite.placed_orders[0]["transaction_type"], "BUY")
        self.assertEqual(kite.placed_orders[1]["tradingsymbol"], "TMPV")
        self.assertEqual(kite.placed_orders[1]["transaction_type"], "SELL")
        self.assertEqual(kite.placed_orders[1]["product"], "CNC")
        self.assertIn("SUCCESS: Actual live SELL execution verified", stdout_buf.getvalue())

    def test_diagnose_sell_error_messages(self) -> None:
        mod = _load_verify_sell_live()
        self.assertIn(
            "Static IP",
            mod.diagnose_sell_error(
                RuntimeError(
                    "No IPs configured for this app. Add allowed IPs on the Kite developer console."
                )
            ),
        )
        self.assertIn("eDIS", mod.diagnose_sell_error(RuntimeError("CDSL eDIS TPIN required")))
        self.assertIn(
            "holding", mod.diagnose_sell_error(RuntimeError("Insufficient stock holdings"))
        )
        self.assertIn(
            "tick size",
            mod.diagnose_sell_error(
                RuntimeError(
                    "Tick size for this script is 0.10. Kindly enter price in the multiple of tick size"
                )
            ).lower(),
        )
        self.assertIn(
            "closed", mod.diagnose_sell_error(RuntimeError("Markets are closed right now"))
        )

    def test_limit_cancel_respects_instrument_tick_size_0_10(self) -> None:
        mod = _load_verify_sell_live()
        kite = _FakeKite(
            holdings=[
                {
                    "tradingsymbol": "SUNDRMFAST",
                    "quantity": 2,
                    "t1_quantity": 0,
                    "authorised_quantity": 2,
                    "last_price": 1070.70,
                }
            ]
        )
        stdout_buf = io.StringIO()
        with (
            patch.dict(os.environ, {"CONFIRM_REAL_ORDER": "YES"}),
            patch.object(mod, "get_kite_client", return_value=kite),
            patch("builtins.input", return_value="SUNDRMFAST"),
            patch("time.sleep", return_value=None),
            patch("sys.stdout", stdout_buf),
        ):
            mod.main(["SUNDRMFAST", "--mode", "limit-cancel", "--product", "CNC"])

        self.assertEqual(len(kite.placed_orders), 1)
        # 1070.70 * 1.08 = 1156.356 -> snapped to 0.10 tick = 1156.40 (NOT 1156.35)
        self.assertEqual(kite.placed_orders[0]["price"], 1156.4)

    def test_order_manager_resolves_and_snaps_to_0_10_tick_in_live_mode(self) -> None:
        from src.common.order_manager import OrderManager, snap_to_tick

        kite = _FakeKite()
        with patch("src.common.config.TRADING_MODE", "LIVE"):
            om = OrderManager(mode="LIVE", kite_client=kite)
        self.assertEqual(om.get_tick_size("SUNDRMFAST"), 0.10)
        self.assertEqual(om.get_tick_size("MOTHERSON"), 0.05)
        self.assertEqual(snap_to_tick(1156.356, tick_size=om.get_tick_size("SUNDRMFAST")), 1156.40)
