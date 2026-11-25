"""
Unit tests for Item 2: Durable GTT stop-loss orders for multi-day CNC holds and reconciliation.
Tests mock Zerodha KiteConnect APIs and verify:
1. Placing a CNC BUY creates a GTT with the right trigger, limit (0.3% buffer), and quantity.
2. Modifying the stop modifies the GTT, and exiting cancels it.
3. Reconciliation re-arms a missing GTT and cancels an orphan GTT.
4. If GTT placement fails, the position is immediately auto-flattened via MARKET order.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

from src.common.order_manager import OrderManager
from src.swing.swing_engine import SwingTradingEngine


class TestSwingGTT(unittest.TestCase):
    def setUp(self):
        self.mock_kite = MagicMock()
        # Setup constants on mock kite
        self.mock_kite.VARIETY_REGULAR = "regular"
        self.mock_kite.EXCHANGE_NSE = "NSE"
        self.mock_kite.TRANSACTION_TYPE_BUY = "BUY"
        self.mock_kite.TRANSACTION_TYPE_SELL = "SELL"
        self.mock_kite.PRODUCT_CNC = "CNC"
        self.mock_kite.PRODUCT_MIS = "MIS"
        self.mock_kite.ORDER_TYPE_MARKET = "MARKET"
        self.mock_kite.ORDER_TYPE_LIMIT = "LIMIT"
        self.mock_kite.ORDER_TYPE_SL = "SL"
        self.mock_kite.VALIDITY_DAY = "DAY"
        self.mock_kite.GTT_TYPE_SINGLE = "single"

        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)

        self.p_om = patch("src.common.order_manager.DATA_DIR", self.temp_path)
        self.p_pm = patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path)
        self.p_reg = patch("src.common.gtt_registry.DATA_DIR", self.temp_path)
        self.p_mode = patch("src.common.config.TRADING_MODE", "LIVE")
        self.p_om.start()
        self.p_pm.start()
        self.p_reg.start()
        self.p_mode.start()

    def tearDown(self):
        self.p_mode.stop()
        self.p_reg.stop()
        self.p_pm.stop()
        self.p_om.stop()
        self.temp_dir.cleanup()

    def test_constructor_has_no_broker_gtt_side_effects(self):
        """Constructing a LIVE SwingTradingEngine makes zero broker GTT calls."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            _ = SwingTradingEngine(mode="LIVE", order_manager=om)

            self.mock_kite.get_gtts.assert_not_called()
            self.mock_kite.place_gtt.assert_not_called()
            self.mock_kite.modify_gtt.assert_not_called()
            self.mock_kite.delete_gtt.assert_not_called()

    def test_cnc_buy_creates_gtt_with_trigger_limit_and_quantity(self):
        with patch("src.common.order_manager.DATA_DIR", self.temp_path):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            om.orders_today_count = 0
            om.pre_trade_validator.validate_intent = MagicMock(return_value=(True, "Approved"))

            # Mock order placement and completion
            self.mock_kite.place_order.return_value = "ORD_12345"
            self.mock_kite.order_history.return_value = [
                {"status": "COMPLETE", "filled_quantity": 25, "average_price": 1000.0}
            ]
            self.mock_kite.place_gtt.return_value = {"trigger_id": 99901}
            self.mock_kite.orders.return_value = []

            res = om.place_order(
                symbol="INFY",
                transaction_type="BUY",
                quantity=25,
                order_type="MARKET",
                price=1000.0,
                product="CNC",
                stop_loss_price=920.0,
            )

            self.assertEqual(res.get("status"), "success")
            self.assertEqual(res.get("gtt_id"), "99901")

            # Verify Kite place_gtt was called
            self.mock_kite.place_gtt.assert_called_once()
            gtt_call_kwargs = self.mock_kite.place_gtt.call_args[1]
            self.assertEqual(gtt_call_kwargs["trigger_type"], "single")
            self.assertEqual(gtt_call_kwargs["tradingsymbol"], "INFY")
            self.assertEqual(gtt_call_kwargs["trigger_values"], [920.0])
            # Limit price must be 4% below trigger (snap to tick 0.05) -> 920 * 0.96 = 883.20
            order_item = gtt_call_kwargs["orders"][0]
            self.assertEqual(order_item["quantity"], 25)
            self.assertEqual(order_item["transaction_type"], "SELL")
            self.assertEqual(order_item["product"], "CNC")
            self.assertEqual(order_item["price"], 883.20)

    @patch("src.swing.swing_engine.send_telegram_alert")
    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    @patch("src.swing.swing_engine.is_market_open")
    def test_modifying_stop_modifies_gtt_and_exit_cancels_gtt(
        self, mock_is_open, mock_reg, mock_tg
    ):
        mock_is_open.return_value = (True, "Open")
        mock_reg.return_value = {"status": "VALID", "has_critical_issue": False}

        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)
            engine.portfolio_mgr.capital_budget = 100000.0

            # Add position with GTT ID
            pos = engine.portfolio_mgr.add_position(
                symbol="TCS",
                entry_price=3000.0,
                quantity=10,
                stop_loss=2760.0,
                trail_ema=2900.0,
                target_1=3450.0,
                target_2=3750.0,
                conviction_score=80.0,
                gtt_id="555",
            )
            self.assertEqual(pos["gtt_id"], "555")

            # 1. Modify stop test directly on OrderManager
            engine.order_mgr.modify_gtt_stop_loss(
                gtt_id="555",
                symbol="TCS",
                quantity=10,
                new_trigger_price=3000.0,
                last_price=3460.0,
            )
            self.mock_kite.modify_gtt.assert_called_once()
            call_kwargs = self.mock_kite.modify_gtt.call_args[1]
            self.assertEqual(call_kwargs["trigger_id"], 555)
            self.assertEqual(call_kwargs["trigger_values"], [3000.0])
            # Limit price = 3000 * 0.96 = 2880.0
            self.assertEqual(call_kwargs["orders"][0]["price"], 2880.0)

            # 2. Exit test: price hits initial SL -> exits and cancels GTT
            sl_df = pd.DataFrame(
                {
                    "Open": [2700.0],
                    "High": [2720.0],
                    "Low": [2690.0],
                    "Close": [2700.0],
                    "Volume": [100000],
                }
            )
            engine.fetch_daily_candles = MagicMock(return_value=sl_df)  # type: ignore
            self.mock_kite.quote.return_value = {"NSE:TCS": {"last_price": 2700.0}}
            self.mock_kite.positions.return_value = {
                "net": [{"tradingsymbol": "TCS", "product": "CNC", "quantity": 10}]
            }
            self.mock_kite.place_order.return_value = "EXIT_ORD_99"
            self.mock_kite.order_history.return_value = [
                {"status": "COMPLETE", "filled_quantity": 10, "average_price": 2700.0}
            ]

            exit_actions = engine.manage_open_positions(ignore_hours=True)
            self.assertEqual(len(exit_actions), 1)
            # Verify Kite delete_gtt was called
            self.mock_kite.delete_gtt.assert_called_with(trigger_id=555)

    @patch("src.swing.swing_engine.send_telegram_alert")
    def test_reconciliation_rearms_missing_gtt_and_cancels_orphan_gtt(self, mock_tg):
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.gtt_registry.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)

            # Register orphan GTT in agent registry for INFY
            om.gtt_registry.add_gtt(
                gtt_id="88812",
                symbol="INFY",
                quantity=5,
                trigger_price=1400.0,
                limit_price=1395.0,
                status="active",
            )

            # Add held position with NO active GTT
            engine.portfolio_mgr.add_position(
                symbol="RELIANCE",
                entry_price=2500.0,
                quantity=10,
                stop_loss=2300.0,
                trail_ema=2400.0,
                target_1=2875.0,
                target_2=3125.0,
                conviction_score=85.0,
                gtt_id=None,
            )

            # Broker reports active GTT for INFY (registered orphan)
            self.mock_kite.get_gtts.return_value = [
                {
                    "id": 88812,
                    "status": "active",
                    "condition": {"tradingsymbol": "INFY", "trigger_values": [1400.0]},
                    "orders": [{"tradingsymbol": "INFY", "quantity": 5, "price": 1395.0}],
                }
            ]
            self.mock_kite.place_gtt.return_value = {"trigger_id": 99977}

            res = engine.reconcile_gtts()

            # Verify registered orphan INFY GTT was cancelled
            self.assertEqual(len(res["cancelled"]), 1)
            self.assertEqual(res["cancelled"][0]["id"], "88812")
            self.mock_kite.delete_gtt.assert_called_with(trigger_id=88812)

            # Verify missing RELIANCE GTT was re-armed
            self.assertEqual(len(res["rearmed"]), 1)
            self.assertEqual(res["rearmed"][0]["symbol"], "RELIANCE")
            self.assertEqual(res["rearmed"][0]["gtt_id"], "99977")

            # Check portfolio was updated with new GTT ID
            updated_port = engine.portfolio_mgr.load_portfolio()
            self.assertEqual(updated_port["RELIANCE"]["gtt_id"], "99977")
            # Verify new GTT was added to registry
            self.assertTrue(om.gtt_registry.is_registered("99977"))

    @patch("src.swing.swing_engine.send_telegram_alert")
    def test_foreign_gtt_is_never_deleted_and_alerts(self, mock_tg):
        """Active GTTs not created by this agent must be ignored and left untouched."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.gtt_registry.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)

            # Foreign manual GTT for TCS on user's Kite account
            self.mock_kite.get_gtts.return_value = [
                {
                    "id": 77777,
                    "status": "active",
                    "condition": {"tradingsymbol": "TCS", "trigger_values": [3200.0]},
                    "orders": [{"tradingsymbol": "TCS", "quantity": 50, "price": 3190.0}],
                }
            ]

            res = engine.reconcile_gtts()

            # Foreign GTT must NOT be cancelled
            self.assertEqual(len(res["cancelled"]), 0)
            self.mock_kite.delete_gtt.assert_not_called()
            # Telegram alert must be dispatched for foreign GTT
            mock_tg.assert_called()
            alert_text = mock_tg.call_args[0][0]
            self.assertIn("Foreign GTT Detected", alert_text)
            self.assertIn("77777", alert_text)

    def test_gtt_registry_persistence_survives_restart(self):
        """Registry entries written to disk survive agent restart."""
        with patch("src.common.gtt_registry.DATA_DIR", self.temp_path):
            from src.common.gtt_registry import GTTRegistry

            reg1 = GTTRegistry(mode="LIVE")
            reg1.add_gtt(
                gtt_id="12345",
                symbol="WIPRO",
                quantity=100,
                trigger_price=450.0,
                limit_price=448.65,
                status="active",
            )
            self.assertTrue(reg1.is_registered("12345"))

            # Simulate agent restart by constructing a new GTTRegistry instance
            reg2 = GTTRegistry(mode="LIVE")
            self.assertTrue(reg2.is_registered("12345"))
            entry = reg2.get_gtt("12345")
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertEqual(entry["symbol"], "WIPRO")
            self.assertEqual(entry["quantity"], 100)
            self.assertEqual(entry["trigger_price"], 450.0)

    @patch("src.swing.swing_engine.send_telegram_alert")
    def test_inactive_gtt_verifies_broker_holdings(self, mock_tg):
        """When an agent GTT is no longer active at broker, check broker holdings before acting."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.gtt_registry.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)

            # Holding INFY with active GTT 55555 in portfolio and registry
            engine.portfolio_mgr.add_position(
                symbol="INFY",
                entry_price=1000.0,
                quantity=10,
                stop_loss=920.0,
                trail_ema=950.0,
                target_1=1150.0,
                target_2=1250.0,
                gtt_id="55555",
            )
            om.gtt_registry.add_gtt(
                gtt_id="55555",
                symbol="INFY",
                quantity=10,
                trigger_price=920.0,
                limit_price=917.24,
                status="active",
            )

            # Broker reports 0 active GTTs (55555 triggered or cancelled)
            self.mock_kite.get_gtts.return_value = []
            # Broker reports 0 CNC shares held (position was filled at SL and closed)
            self.mock_kite.positions.return_value = {"net": []}
            self.mock_kite.holdings.return_value = []

            engine.reconcile_gtts()

            # Position should be cleanly removed from swing portfolio
            self.assertNotIn("INFY", engine.portfolio_mgr.load_portfolio())
            # Registry should remove the triggered GTT
            self.assertFalse(om.gtt_registry.is_registered("55555"))

    @patch("src.common.alerts.telegram_notifier.send_telegram_alert")
    def test_gtt_rejection_on_buy_retains_position_gtt_pending_and_retries_next_cycle(
        self, mock_tg
    ):
        """When GTT placement is rejected on CNC BUY, retain position with gtt_pending (no auto-flatten), and retry on next cycle."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.gtt_registry.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            om.orders_today_count = 0
            om.pre_trade_validator.validate_intent = MagicMock(return_value=(True, "Approved"))

            # BUY order succeeds, but GTT placement raises error on both attempts
            self.mock_kite.place_order.return_value = "BUY_ORD_11"
            self.mock_kite.order_history.return_value = [
                {"status": "COMPLETE", "filled_quantity": 20, "average_price": 500.0}
            ]
            self.mock_kite.orders.return_value = []
            self.mock_kite.place_gtt.side_effect = RuntimeError(
                "Broker GTT trigger rejected: Unsettled delivery holding"
            )

            res = om.place_order(
                symbol="SBIN",
                transaction_type="BUY",
                quantity=20,
                order_type="MARKET",
                price=500.0,
                product="CNC",
                stop_loss_price=460.0,
            )

            # BUY is successful and gtt_id is marked "gtt_pending"
            self.assertEqual(res.get("status"), "success")
            self.assertEqual(res.get("gtt_id"), "gtt_pending")

            # Crucial: place_order was called ONLY ONCE for the BUY (NO auto-flatten SELL order)
            self.assertEqual(self.mock_kite.place_order.call_count, 1)

            # Engine adds position to portfolio with gtt_pending
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)
            engine.portfolio_mgr.add_position(
                symbol="SBIN",
                entry_price=500.0,
                quantity=20,
                stop_loss=460.0,
                trail_ema=480.0,
                target_1=575.0,
                target_2=625.0,
                gtt_id="gtt_pending",
            )
            self.assertEqual(engine.portfolio_mgr.load_portfolio()["SBIN"]["gtt_id"], "gtt_pending")

            # On next cycle, GTT placement succeeds during reconcile_gtts
            self.mock_kite.place_gtt.side_effect = None
            self.mock_kite.place_gtt.return_value = {"trigger_id": 99988}
            self.mock_kite.get_gtts.return_value = []

            reconcile_res = engine.reconcile_gtts()
            self.assertEqual(len(reconcile_res["rearmed"]), 1)
            self.assertEqual(reconcile_res["rearmed"][0]["symbol"], "SBIN")
            self.assertEqual(reconcile_res["rearmed"][0]["gtt_id"], "99988")

            # Portfolio now updated with real GTT id
            self.assertEqual(engine.portfolio_mgr.load_portfolio()["SBIN"]["gtt_id"], "99988")
            self.assertTrue(om.gtt_registry.is_registered("99988"))

    def test_gtt_limit_buffer_pct_for_cnc_and_mis(self):
        """CNC GTT stop-loss uses 4% limit buffer (gtt_limit_buffer_pct), while MIS SL uses 0.3%."""
        with patch("src.common.order_manager.DATA_DIR", self.temp_path):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            om.orders_today_count = 0

            # 1. CNC GTT Stop-Loss with trigger=100.0
            self.mock_kite.place_gtt.return_value = {"trigger_id": 99911}
            gtt_id = om.place_gtt_stop_loss(
                symbol="TCS",
                quantity=10,
                trigger_price=100.0,
            )
            self.assertEqual(gtt_id, "99911")
            gtt_call = self.mock_kite.place_gtt.call_args[1]
            gtt_orders = gtt_call["orders"]
            self.assertEqual(len(gtt_orders), 1)
            # 100.0 * (1 - 0.04) = 96.0
            self.assertAlmostEqual(gtt_orders[0]["price"], 96.0, places=2)
            self.assertEqual(gtt_call["trigger_values"], [100.0])

            # 2. MIS Stop-Loss with trigger=100.0
            self.mock_kite.place_order.return_value = "SL_ORD_MIS_1"
            mis_sl_id = om.place_stop_loss_order(
                symbol="TCS",
                quantity=10,
                trigger_price=100.0,
                product="MIS",
            )
            self.assertEqual(mis_sl_id, "SL_ORD_MIS_1")
            mis_call = self.mock_kite.place_order.call_args[1]
            # 100.0 * 0.997 = 99.70
            self.assertAlmostEqual(mis_call["price"], 99.70, places=2)
            self.assertEqual(mis_call["trigger_price"], 100.0)

    @patch("src.swing.swing_engine.send_telegram_alert")
    def test_gap_down_triggers_software_market_sell_and_deletes_gtt(self, mock_tg):
        """A gap-down below stop causes software MARKET sell and GTT deletion when position is held."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.gtt_registry.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)

            # Position bought at 1000, initial SL 920. GTT 77777 registered.
            engine.portfolio_mgr.add_position(
                symbol="RELIANCE",
                entry_price=1000.0,
                quantity=5,
                stop_loss=920.0,
                trail_ema=950.0,
                target_1=1150.0,
                target_2=1250.0,
                gtt_id="77777",
            )
            om.gtt_registry.add_gtt(
                gtt_id="77777",
                symbol="RELIANCE",
                quantity=5,
                trigger_price=920.0,
                limit_price=883.20,
                status="active",
            )

            # Broker reports 5 shares held
            om.get_broker_cnc_quantity = MagicMock(return_value=5)

            # Stock gaps down to 880 (below 920 SL)
            df_gap = pd.DataFrame(
                {
                    "Close": [1000.0] * 50 + [880.0],
                    "Open": [1000.0] * 50 + [880.0],
                    "High": [1005.0] * 50 + [885.0],
                    "Low": [995.0] * 50 + [875.0],
                    "Volume": [100000] * 51,
                }
            )
            engine.fetch_daily_candles = MagicMock(return_value=df_gap)

            # Mock place_order for market sell
            om.place_order = MagicMock(
                return_value={"status": "success", "price": 880.0, "quantity": 5}
            )
            om.delete_gtt_order = MagicMock(return_value=True)

            exits = engine.manage_open_positions(ignore_hours=True)

            self.assertEqual(len(exits), 1)
            om.place_order.assert_called_once_with(
                symbol="RELIANCE",
                transaction_type="SELL",
                quantity=5,
                order_type="MARKET",
                price=880.0,
                product="CNC",
            )
            om.delete_gtt_order.assert_called_once_with("77777")
            self.assertEqual(len(engine.portfolio_mgr.load_portfolio()), 0)

    @patch("src.swing.swing_engine.send_telegram_alert")
    def test_stop_loss_hit_when_broker_qty_zero_places_no_sell_order(self, mock_tg):
        """If broker net quantity is 0 (GTT already fired), no second sell order is placed."""
        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.gtt_registry.DATA_DIR", self.temp_path),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)

            engine.portfolio_mgr.add_position(
                symbol="INFY",
                entry_price=1500.0,
                quantity=10,
                stop_loss=1380.0,
                trail_ema=1450.0,
                target_1=1725.0,
                target_2=1875.0,
                gtt_id="88888",
            )
            om.gtt_registry.add_gtt(
                gtt_id="88888",
                symbol="INFY",
                quantity=10,
                trigger_price=1380.0,
                limit_price=1324.80,
                status="active",
            )

            # Broker reports 0 shares held (already executed by GTT)
            om.get_broker_cnc_quantity = MagicMock(return_value=0)

            df_down = pd.DataFrame(
                {
                    "Close": [1500.0] * 50 + [1370.0],
                    "Open": [1500.0] * 50 + [1370.0],
                    "High": [1510.0] * 50 + [1375.0],
                    "Low": [1490.0] * 50 + [1365.0],
                    "Volume": [100000] * 51,
                }
            )
            engine.fetch_daily_candles = MagicMock(return_value=df_down)

            om.place_order = MagicMock()

            exits = engine.manage_open_positions(ignore_hours=True)

            self.assertEqual(len(exits), 1)
            # Crucial assertion: place_order was NEVER called to prevent double-sell
            om.place_order.assert_not_called()
            # Position removed from portfolio
            self.assertEqual(len(engine.portfolio_mgr.load_portfolio()), 0)
            # GTT removed from registry
            self.assertFalse(om.gtt_registry.is_registered("88888"))


if __name__ == "__main__":
    unittest.main()
