import hashlib
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import src.common.order_manager
import src.intraday.risk_manager
from src.common.order_manager import (
    IST,
    InputException,
    OrderException,
    OrderManager,
    PermissionException,
)


class MockIdempotentKite:
    """Mock Kite client designed for testing idempotency and recovery."""

    def __init__(self):
        self.orders_list: list[dict] = []
        self.placed_calls: list[dict] = []
        self.fail_place_with: Exception | None = None
        self.EXCHANGE_NSE = "NSE"
        self.TRANSACTION_TYPE_BUY = "BUY"
        self.TRANSACTION_TYPE_SELL = "SELL"
        self.PRODUCT_MIS = "MIS"
        self.PRODUCT_CNC = "CNC"
        self.ORDER_TYPE_MARKET = "MARKET"
        self.ORDER_TYPE_LIMIT = "LIMIT"
        self.ORDER_TYPE_SL = "SL"
        self.VARIETY_REGULAR = "regular"
        self.VALIDITY_DAY = "DAY"

    def quote(self, symbols):
        if isinstance(symbols, str):
            symbols = [symbols]
        return {
            s: {
                "last_price": 1000.0,
                "lower_circuit_limit": 900.0,
                "upper_circuit_limit": 1100.0,
            }
            for s in symbols
        }

    def margins(self, segment="equity"):
        return {"net": 100000.0, "available": {"live_balance": 100000.0}}

    def positions(self):
        return {"net": []}

    def orders(self):
        return list(self.orders_list)

    def order_history(self, order_id):
        return [{"status": "COMPLETE", "filled_quantity": 10, "average_price": 1000.0}]

    def place_order(self, **kwargs):
        self.placed_calls.append(kwargs)
        if self.fail_place_with:
            raise self.fail_place_with
        order_id = f"KITE_ORD_{len(self.placed_calls)}"
        self.orders_list.append(
            {"order_id": order_id, "tag": kwargs.get("tag"), "status": "COMPLETE"}
        )
        return order_id


class TestIdempotentOrders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.TemporaryDirectory()
        cls.temp_path = Path(cls.test_dir.name)
        cls.orig_om_data = src.common.order_manager.DATA_DIR
        cls.orig_rm_data = src.intraday.risk_manager.DATA_DIR
        src.common.order_manager.DATA_DIR = cls.temp_path
        src.intraday.risk_manager.DATA_DIR = cls.temp_path

    @classmethod
    def tearDownClass(cls):
        src.common.order_manager.DATA_DIR = cls.orig_om_data
        src.intraday.risk_manager.DATA_DIR = cls.orig_rm_data
        cls.test_dir.cleanup()

    def setUp(self):
        self.p_mode = patch("src.common.config.TRADING_MODE", "LIVE")
        self.p_mode.start()
        self.addCleanup(self.p_mode.stop)
        self.mock_kite = MockIdempotentKite()
        self.om = OrderManager(mode="LIVE", kite_client=self.mock_kite)
        self.om.orders_today_count = 0
        if self.om.risk_manager:
            self.om.risk_manager.orders_today_count = 0
        # Mock pre-trade validator so test focuses purely on order idempotency
        self.om.pre_trade_validator.validate_intent = MagicMock(return_value=(True, "Approved"))

    @patch("time.sleep", return_value=None)
    def test_timeout_reached_exchange_adopts_existing_order(self, _mock_sleep):
        """
        If kite.place_order times out but the order actually reached the exchange,
        OrderManager recovers the order by client tag and adopts it without creating a duplicate.
        """
        symbol = "INFY"
        idempotency_key = "2026-11-22 10:00:00"
        ist_today = datetime.now(IST).strftime("%Y-%m-%d")
        expected_tag = f"AGY{hashlib.sha1(f'{ist_today}|{symbol}|BUY|MIS|{idempotency_key}'.encode()).hexdigest()[:14].upper()}"

        # Simulate exchange having the order recorded even though caller saw a timeout
        self.mock_kite.orders_list = [
            {"order_id": "ORD_EXCHANGE_999", "tag": expected_tag, "status": "COMPLETE"}
        ]
        self.mock_kite.fail_place_with = TimeoutError("Connection to Zerodha timed out")

        res = self.om.place_order(
            symbol=symbol,
            transaction_type="BUY",
            quantity=10,
            price=1000.0,
            product="MIS",
            idempotency_key=idempotency_key,
        )

        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("order_id"), "ORD_EXCHANGE_999")
        # Ensure place_order was never called on broker since tag was already present in orders()
        self.assertEqual(len(self.mock_kite.placed_calls), 0)

    @patch("time.sleep", return_value=None)
    def test_timeout_recovers_when_order_appears_after_exception(self, _mock_sleep):
        """
        If place_order raises an unexpected exception (e.g. socket timeout), but after waiting ~1s
        the order is present on exchange, it adopts the order.
        """
        symbol = "TCS"
        idempotency_key = "2026-11-22 10:15:00"
        ist_today = datetime.now(IST).strftime("%Y-%m-%d")
        expected_tag = f"AGY{hashlib.sha1(f'{ist_today}|{symbol}|BUY|MIS|{idempotency_key}'.encode()).hexdigest()[:14].upper()}"

        def side_effect(**kwargs):
            # Simulate order landing on exchange right as exception happens
            self.mock_kite.orders_list.append(
                {"order_id": "ORD_RECOVERED_111", "tag": expected_tag, "status": "COMPLETE"}
            )
            raise RuntimeError("Read timeout")

        self.mock_kite.place_order = MagicMock(side_effect=side_effect)

        res = self.om.place_order(
            symbol=symbol,
            transaction_type="BUY",
            quantity=5,
            price=3000.0,
            product="MIS",
            idempotency_key=idempotency_key,
        )

        self.assertEqual(res.get("status"), "success")
        self.assertEqual(res.get("order_id"), "ORD_RECOVERED_111")

    @patch("time.sleep", return_value=None)
    def test_timeout_not_reached_exchange_returns_unknown(self, _mock_sleep):
        """
        If place_order raises timeout and order is NOT found in orders(), returns 'unknown'
        and sets pending_reconcile flag for the symbol.
        """
        symbol = "RELIANCE"
        idempotency_key = "2026-11-22 10:30:00"
        self.mock_kite.orders_list = []
        self.mock_kite.fail_place_with = TimeoutError("Connection reset by peer")

        res = self.om.place_order(
            symbol=symbol,
            transaction_type="BUY",
            quantity=2,
            price=2500.0,
            product="MIS",
            idempotency_key=idempotency_key,
        )

        self.assertEqual(res.get("status"), "unknown")
        self.assertIn("tag", res)
        self.assertTrue(self.om.is_pending_reconcile(symbol))

    def test_definite_rejection_returns_rejected(self):
        """
        Definite broker exceptions (OrderException, InputException, PermissionException)
        immediately return 'rejected' without attempting recovery.
        """
        for exc_cls in (OrderException, InputException, PermissionException):
            self.mock_kite.fail_place_with = exc_cls("Margin insufficient")
            res = self.om.place_order(
                symbol="WIPRO",
                transaction_type="BUY",
                quantity=10,
                price=500.0,
                product="MIS",
                idempotency_key="2026-11-22 11:00:00",
            )
            self.assertEqual(res.get("status"), "rejected")
            self.assertIn("Margin insufficient", str(res.get("reason")))

    def test_reconcile_with_broker_resolves_pending_marker(self):
        """
        reconcile_with_broker clears the pending_reconcile flag once broker state is checked.
        """
        self.om.pending_reconcile_symbols.add("INFY")
        self.assertTrue(self.om.is_pending_reconcile("INFY"))

        self.mock_kite.positions = MagicMock(return_value={"net": []})
        self.mock_kite.orders = MagicMock(return_value=[])

        self.om.reconcile_with_broker({})
        self.assertFalse(self.om.is_pending_reconcile("INFY"))


if __name__ == "__main__":
    unittest.main()
