"""
Unit tests for Item 3: Recording real fills and applying realistic slippage in swing engine.
Covers:
1. A partial LIVE fill records the fill quantity and price, not the intended ones, and recomputes stops/targets.
2. Paper entry and exit prices differ from candle close by configured slippage, and net P&L reflects it.
3. A partial exit keeps the remainder in the portfolio and records a partial trade.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

from src.common import config
from src.common.order_manager import OrderManager
from src.swing.swing_engine import SwingTradingEngine


class TestSwingFillsAndSlippage(unittest.TestCase):
    def setUp(self):
        self.mock_kite = MagicMock()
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

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch("src.swing.swing_engine.send_telegram_alert")
    @patch("src.swing.swing_engine.is_market_open")
    @patch("src.swing.swing_engine.MarketRegimeDetector")
    def test_partial_live_fill_records_fill_quantity_and_price(
        self, mock_regime_cls, mock_is_open, mock_tg
    ):
        mock_is_open.return_value = (True, "Open")
        mock_regime = MagicMock()
        mock_regime.detect_regime.return_value = {
            "allow_longs": True,
            "regime": "BULLISH",
            "description": "OK",
        }
        mock_regime_cls.return_value = mock_regime

        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.config.TRADING_MODE", "LIVE"),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            om.orders_today_count = 0
            om.pre_trade_validator.validate_intent = MagicMock(return_value=(True, "Approved"))

            engine = SwingTradingEngine(mode="LIVE", order_manager=om)
            engine.portfolio_mgr.capital_budget = 100000.0

            # Mock partial fill on Kite: requested 20, but only 8 filled @ slipped price 1005.0
            self.mock_kite.place_order.return_value = "ORD_PART_1"
            self.mock_kite.order_history.return_value = [
                {"status": "COMPLETE", "filled_quantity": 8, "average_price": 1005.0}
            ]
            self.mock_kite.orders.return_value = []
            self.mock_kite.place_gtt.return_value = {"trigger_id": 77712}

            candidate = {
                "symbol": "INFY",
                "close": 1000.0,
                "current_price": 1000.0,
                "conviction_score": 85.0,
                "adx": 28.0,
                "rvol": 1.8,
                "rs_alpha": 5.2,
                "sector": "Information Technology",
                "stop_loss": 920.0,
                "target_1": 1150.0,
                "target_2": 1250.0,
                "trail_ema": 950.0,
                "ema_50": 950.0,
                "candle_timestamp": "2026-11-20",
            }

            entries = engine.execute_new_entries([candidate], ignore_hours=True)

            self.assertEqual(len(entries), 1)
            pos = entries[0]

            # Verify actual fill quantity and price were recorded, not intended ones
            self.assertEqual(pos["quantity"], 8)
            self.assertEqual(pos["entry_price"], 1005.0)
            self.assertEqual(pos["invested_capital"], 8040.0)

            # Verify stops and targets were recomputed from the fill price (1005.0) and configured engine percentages
            expected_sl = round(1005.0 * (1.0 - engine.stop_loss_pct), 2)
            expected_tp1 = round(1005.0 * (1.0 + engine.target_1_pct), 2)
            expected_tp2 = round(1005.0 * (1.0 + engine.target_2_pct), 2)
            self.assertAlmostEqual(pos["initial_stop_loss"], expected_sl, places=1)
            self.assertAlmostEqual(pos["target_1"], expected_tp1, places=1)
            self.assertAlmostEqual(pos["target_2"], expected_tp2, places=1)

    @patch("src.swing.swing_engine.send_telegram_alert")
    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    @patch("src.swing.swing_engine.is_market_open")
    @patch("src.swing.swing_engine.MarketRegimeDetector")
    def test_paper_entry_and_exit_slippage_and_net_pnl(
        self, mock_regime_cls, mock_is_open, mock_reg, mock_tg
    ):
        mock_is_open.return_value = (True, "Open")
        mock_reg.return_value = {"status": "VALID", "has_critical_issue": False}
        mock_regime = MagicMock()
        mock_regime.detect_regime.return_value = {
            "allow_longs": True,
            "regime": "BULLISH",
            "description": "OK",
        }
        mock_regime_cls.return_value = mock_regime

        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch.object(config, "PAPER_SLIPPAGE_PCT", 0.001),
        ):  # 0.1% slippage
            engine = SwingTradingEngine(mode="PAPER")
            engine.order_mgr.orders_today_count = 0
            engine.order_mgr.pre_trade_validator.max_risk_per_trade = 5000.0

            candle_close = 1000.0
            candidate = {
                "symbol": "TCS",
                "close": candle_close,
                "current_price": candle_close,
                "conviction_score": 80.0,
                "adx": 25.0,
                "rvol": 1.5,
                "rs_alpha": 3.0,
                "sector": "Information Technology",
                "stop_loss": 920.0,
                "target_1": 1150.0,
                "target_2": 1250.0,
                "trail_ema": 950.0,
                "ema_50": 950.0,
                "candle_timestamp": "2026-11-20",
            }

            entries = engine.execute_new_entries([candidate], ignore_hours=True)
            self.assertEqual(len(entries), 1)
            pos = entries[0]

            # In PAPER mode, BUY slips UP: 1000.0 * (1 + 0.001) = 1001.0
            self.assertEqual(pos["entry_price"], 1001.0)
            self.assertGreater(pos["entry_price"], candle_close)

            # Simulate exit on Target 2: candle close is 1260.0
            exit_candle_close = 1260.0
            exit_df = pd.DataFrame(
                {
                    "Open": [1250.0],
                    "High": [1270.0],
                    "Low": [1245.0],
                    "Close": [exit_candle_close],
                    "Volume": [200000],
                }
            )
            engine.fetch_daily_candles = MagicMock(return_value=exit_df)  # type: ignore

            closed_trades = engine.manage_open_positions(ignore_hours=True)
            self.assertEqual(len(closed_trades), 1)
            trade = closed_trades[0]

            # In PAPER mode, SELL slips DOWN: 1260.0 * (1 - 0.001) = 1258.74 -> snapped 1258.75
            self.assertEqual(trade["exit_price"], 1258.75)
            self.assertLess(trade["exit_price"], exit_candle_close)

            # Net P&L reflects slipped prices minus delivery charges
            expected_gross = (1258.75 - 1001.0) * trade["quantity"]
            self.assertEqual(trade["gross_pnl"], round(expected_gross, 2))
            self.assertLess(trade["net_pnl"], trade["gross_pnl"])
            self.assertGreater(trade["charges"]["total_charges"], 0.0)

    @patch("src.swing.swing_engine.send_telegram_alert")
    @patch("src.swing.swing_engine.check_symbol_regulatory_flags")
    @patch("src.swing.swing_engine.is_market_open")
    def test_partial_exit_keeps_remainder_in_portfolio(self, mock_is_open, mock_reg, mock_tg):
        mock_is_open.return_value = (True, "Open")
        mock_reg.return_value = {"status": "VALID", "has_critical_issue": False}

        with (
            patch("src.swing.portfolio_manager.DATA_DIR", self.temp_path),
            patch("src.common.order_manager.DATA_DIR", self.temp_path),
            patch("src.common.config.TRADING_MODE", "LIVE"),
        ):
            om = OrderManager(kite_client=self.mock_kite, mode="LIVE")
            self.mock_kite.positions.return_value = {
                "net": [{"tradingsymbol": "SBIN", "product": "CNC", "quantity": 20}]
            }
            engine = SwingTradingEngine(mode="LIVE", order_manager=om)
            engine.portfolio_mgr.capital_budget = 100000.0

            # Position of 20 shares @ ₹1000
            engine.portfolio_mgr.add_position(
                symbol="SBIN",
                entry_price=1000.0,
                quantity=20,
                stop_loss=920.0,
                trail_ema=950.0,
                target_1=1150.0,
                target_2=1250.0,
                conviction_score=80.0,
                gtt_id="999",
            )

            # Trigger exit signal (Initial SL hit at 910.0)
            sl_df = pd.DataFrame(
                {
                    "Open": [910.0],
                    "High": [915.0],
                    "Low": [905.0],
                    "Close": [910.0],
                    "Volume": [500000],
                }
            )
            engine.fetch_daily_candles = MagicMock(return_value=sl_df)  # type: ignore

            # Mock place_order returning partial fill of 6 shares @ 910.0
            om.place_order = MagicMock(
                return_value={  # type: ignore
                    "status": "partial",
                    "quantity": 6,
                    "remaining_quantity": 14,
                    "price": 910.0,
                    "order_id": "PART_SELL_1",
                    "mode": "LIVE",
                }
            )

            closed_trades = engine.manage_open_positions(ignore_hours=True)

            self.assertEqual(len(closed_trades), 1)
            trade = closed_trades[0]
            self.assertEqual(trade["quantity"], 6)
            self.assertEqual(trade["invested_capital"], 6000.0)

            # Verify remaining 14 shares stay in the active portfolio
            active_port = engine.portfolio_mgr.load_portfolio()
            self.assertIn("SBIN", active_port)
            self.assertEqual(active_port["SBIN"]["quantity"], 14)
            self.assertEqual(active_port["SBIN"]["invested_capital"], 14000.0)


if __name__ == "__main__":
    unittest.main()
