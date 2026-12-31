import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import src.common.order_manager
import src.intraday.risk_manager
import src.swing.portfolio_manager
import src.swing.swing_engine
from src.common.pre_trade import OrderIntent, PreTradeValidator
from src.swing.portfolio_manager import SwingPortfolioManager
from src.swing.swing_engine import SwingTradingEngine


class MockSwingKite:
    def __init__(self):
        self.orders_list: list[dict] = []
        self.placed_calls: list[dict] = []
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
        self.GTT_TYPE_SINGLE = "single"
        self.gtts_list: list[dict] = []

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

    def place_order(self, **kwargs):
        self.placed_calls.append(kwargs)
        order_id = f"KITE_SWING_{len(self.placed_calls)}"
        self.orders_list.append(
            {
                "order_id": order_id,
                "tag": kwargs.get("tag"),
                "status": "COMPLETE",
                "quantity": kwargs.get("quantity") or 10,
                "price": kwargs.get("price") or 2500.0,
            }
        )
        return order_id

    def order_history(self, order_id):
        matching = [o for o in self.orders_list if o.get("order_id") == order_id]
        if matching:
            qty = matching[-1].get("quantity", 10)
            p = matching[-1].get("price", 1000.0)
            return [{"status": "COMPLETE", "filled_quantity": qty, "average_price": p}]
        return [{"status": "COMPLETE", "filled_quantity": 10, "average_price": 1000.0}]

    def place_gtt(self, trigger_type, tradingsymbol, exchange, trigger_values, last_price, orders):
        gtt_id = len(self.gtts_list) + 1
        record = {
            "id": gtt_id,
            "status": "active",
            "condition": {"tradingsymbol": tradingsymbol, "trigger_values": trigger_values},
            "orders": orders,
        }
        self.gtts_list.append(record)
        return {"trigger_id": gtt_id}

    def modify_gtt(
        self, trigger_id, trigger_type, tradingsymbol, exchange, trigger_values, last_price, orders
    ):
        return {"trigger_id": trigger_id}

    def delete_gtt(self, trigger_id):
        return {"trigger_id": trigger_id}

    def get_gtts(self):
        return list(self.gtts_list)


class TestSwingGuardrails(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.TemporaryDirectory()
        cls.temp_path = Path(cls.test_dir.name)

        cls.orig_spm_data = src.swing.portfolio_manager.DATA_DIR
        cls.orig_om_data = src.common.order_manager.DATA_DIR
        cls.orig_rm_data = src.intraday.risk_manager.DATA_DIR

        src.swing.portfolio_manager.DATA_DIR = cls.temp_path
        src.common.order_manager.DATA_DIR = cls.temp_path
        src.intraday.risk_manager.DATA_DIR = cls.temp_path

        cls.tg_patcher = patch("src.swing.swing_engine.send_telegram_alert", return_value=None)
        cls.tg_patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls.tg_patcher.stop()
        src.swing.portfolio_manager.DATA_DIR = cls.orig_spm_data
        src.common.order_manager.DATA_DIR = cls.orig_om_data
        src.intraday.risk_manager.DATA_DIR = cls.orig_rm_data
        cls.test_dir.cleanup()

    def setUp(self):
        src.swing.portfolio_manager.DATA_DIR = self.temp_path
        src.common.order_manager.DATA_DIR = self.temp_path
        src.intraday.risk_manager.DATA_DIR = self.temp_path
        # Clean temp directory files before each test
        for p in self.temp_path.glob("*.json"):
            try:
                p.unlink()
            except OSError:
                pass

    @patch("src.swing.swing_engine.is_market_open")
    def test_sunday_entry_and_exit_blocked(self, mock_is_open):
        mock_is_open.return_value = (False, "Market is closed on weekends (Sunday)")
        engine = SwingTradingEngine(mode="PAPER")

        # Entries blocked
        cand = {
            "symbol": "INFY",
            "current_price": 1500.0,
            "ema_50": 1450.0,
            "adx": 30.0,
            "rvol": 1.5,
            "rs_alpha": 5.0,
            "conviction_score": 85.0,
        }
        entries = engine.execute_new_entries([cand])
        self.assertEqual(entries, [])

        # Exits blocked
        exits = engine.manage_open_positions()
        self.assertEqual(exits, [])

        # Full cycle blocked
        cycle_res = engine.run_cycle()
        self.assertEqual(cycle_res.get("status"), "blocked")
        self.assertIn("Market closed", cycle_res.get("reason", ""))

    @patch("src.common.pre_trade.is_corporate_action_blackout")
    @patch("src.swing.swing_engine.MarketRegimeDetector")
    @patch("src.swing.swing_engine.is_market_open")
    def test_third_bank_blocked_by_sector_cap(self, mock_is_open, mock_regime_cls, mock_corp):
        mock_is_open.return_value = (True, "Market is OPEN")
        mock_corp.return_value = (False, "VALID", "No upcoming corporate actions")

        mock_regime = MagicMock()
        mock_regime.detect_regime.return_value = {
            "allow_longs": True,
            "regime": "BULLISH",
            "description": "Nifty uptrend",
        }
        mock_regime_cls.return_value = mock_regime

        for mode in ["PAPER", "LIVE"]:
            with self.subTest(mode=mode):
                # Clean temp directory for clean test state
                for p in self.temp_path.glob("*.json"):
                    try:
                        p.unlink()
                    except OSError:
                        pass

                spm = SwingPortfolioManager(mode=mode)
                # Seed 2 banking stocks (Cap is 2) with small open risk so aggregate risk cap does not trip
                spm.add_position(
                    symbol="HDFCBANK",
                    entry_price=1600.0,
                    quantity=2,
                    stop_loss=1580.0,
                    trail_ema=1550.0,
                    target_1=1840.0,
                    target_2=2000.0,
                    conviction_score=80.0,
                )
                spm.add_position(
                    symbol="ICICIBANK",
                    entry_price=1200.0,
                    quantity=2,
                    stop_loss=1180.0,
                    trail_ema=1150.0,
                    target_1=1380.0,
                    target_2=1500.0,
                    conviction_score=80.0,
                )

                if mode == "LIVE":
                    mock_kite = MockSwingKite()
                    engine = SwingTradingEngine(mode="TEST")
                    engine.mode = "LIVE"
                    engine.order_mgr.mode = "LIVE"
                    engine.order_mgr.kite = mock_kite
                    engine.order_mgr.pre_trade_validator.mode = "LIVE"
                    engine.order_mgr.pre_trade_validator.kite = mock_kite
                    engine.portfolio_mgr.mode = "LIVE"
                    engine.portfolio_mgr.portfolio_file = (
                        self.temp_path / "swing_portfolio_live.json"
                    )
                    engine.portfolio_mgr.trades_file = self.temp_path / "swing_trades_live.json"
                    engine.portfolio_mgr.portfolio = engine.portfolio_mgr.load_portfolio()
                else:
                    engine = SwingTradingEngine(mode="PAPER")

                # 3rd bank: SBIN (sector: Banking & Financial Services)
                sbin_cand = {
                    "symbol": "SBIN",
                    "current_price": 800.0,
                    "ema_50": 780.0,
                    "adx": 30.0,
                    "rvol": 1.5,
                    "rs_alpha": 4.0,
                    "conviction_score": 85.0,
                }
                entries = engine.execute_new_entries([sbin_cand])
                self.assertEqual(
                    entries,
                    [],
                    f"Expected 3rd bank to be blocked in {mode} mode by sector concentration cap",
                )

    @patch("src.common.pre_trade.is_corporate_action_blackout")
    @patch("src.swing.swing_engine.MarketRegimeDetector")
    @patch("src.swing.swing_engine.is_market_open")
    def test_aggregate_risk_cap_blocks_entry(self, mock_is_open, mock_regime_cls, mock_corp):
        mock_is_open.return_value = (True, "Market is OPEN")
        mock_corp.return_value = (False, "VALID", "No upcoming corporate actions")

        mock_regime = MagicMock()
        mock_regime.detect_regime.return_value = {
            "allow_longs": True,
            "regime": "BULLISH",
            "description": "Nifty uptrend",
        }
        mock_regime_cls.return_value = mock_regime

        spm = SwingPortfolioManager(mode="PAPER")
        # Capital budget = 100,000. Cap = 3% = ₹3,000 risk.
        # Add a position with risk = (1000 - 750) * 10 = ₹2,500
        spm.add_position(
            symbol="INFY",
            entry_price=1000.0,
            quantity=10,
            stop_loss=750.0,
            trail_ema=950.0,
            target_1=1150.0,
            target_2=1250.0,
            conviction_score=80.0,
        )

        engine = SwingTradingEngine(mode="PAPER")
        engine.capital_budget = 100000.0
        engine.max_portfolio_risk_pct = 0.03
        engine.max_allocation_per_stock = 0.20
        # Candidate TCS: price 2000. Slot budget = min(20000, 90000) = 20000 -> qty = 10.
        # Initial SL = 2000 * 0.92 = 1840.
        # Cand risk = (2000 - 1840) * 10 = ₹1,600.
        # Total risk = 2,500 + 1,600 = 4,100 > 3,000 cap!
        tcs_cand = {
            "symbol": "TCS",
            "current_price": 2000.0,
            "ema_50": 1950.0,
            "adx": 30.0,
            "rvol": 1.5,
            "rs_alpha": 4.0,
            "conviction_score": 85.0,
        }
        entries = engine.execute_new_entries([tcs_cand])
        self.assertEqual(
            entries, [], "Expected entry to be blocked by aggregate portfolio risk cap"
        )

    @patch("src.common.pre_trade.is_corporate_action_blackout")
    @patch("src.swing.swing_engine.MarketRegimeDetector")
    @patch("src.swing.swing_engine.is_market_open")
    def test_paper_and_live_swing_entry_parity(self, mock_is_open, mock_regime_cls, mock_corp):
        mock_is_open.return_value = (True, "Market is OPEN")
        mock_corp.return_value = (False, "VALID", "No upcoming corporate actions")

        mock_regime = MagicMock()
        mock_regime.detect_regime.return_value = {
            "allow_longs": True,
            "regime": "BULLISH",
            "description": "Nifty uptrend",
        }
        mock_regime_cls.return_value = mock_regime

        cand = {
            "symbol": "RELIANCE",
            "current_price": 2500.0,
            "ema_50": 2400.0,
            "adx": 32.0,
            "rvol": 1.8,
            "rs_alpha": 6.0,
            "conviction_score": 88.0,
        }

        # 1. PAPER execution
        engine_paper = SwingTradingEngine(mode="PAPER")
        entries_paper = engine_paper.execute_new_entries([cand])
        self.assertEqual(len(entries_paper), 1)
        self.assertEqual(entries_paper[0]["symbol"], "RELIANCE")

        # 2. LIVE execution
        mock_kite = MockSwingKite()
        mock_kite.quote = lambda syms: {
            "NSE:RELIANCE": {
                "last_price": 2500.0,
                "lower_circuit_limit": 2200.0,
                "upper_circuit_limit": 2800.0,
            }
        }
        engine_live = SwingTradingEngine(mode="TEST")
        engine_live.mode = "LIVE"
        engine_live.order_mgr.mode = "LIVE"
        engine_live.order_mgr.kite = mock_kite
        engine_live.order_mgr.pre_trade_validator.mode = "LIVE"
        engine_live.order_mgr.pre_trade_validator.kite = mock_kite
        engine_live.portfolio_mgr.mode = "LIVE"
        engine_live.portfolio_mgr.portfolio_file = self.temp_path / "swing_portfolio_live.json"
        engine_live.portfolio_mgr.trades_file = self.temp_path / "swing_trades_live.json"

        entries_live = engine_live.execute_new_entries([cand])
        self.assertEqual(len(entries_live), 1)
        self.assertEqual(entries_live[0]["symbol"], "RELIANCE")
        # Parity check: both allowed the exact same symbol and quantity
        self.assertEqual(entries_paper[0]["quantity"], entries_live[0]["quantity"])

    def test_missing_sector_counts_fails_closed(self):
        validator = PreTradeValidator(mode="TEST")
        intent = OrderIntent(
            symbol="INFY",
            transaction_type="BUY",
            quantity=10,
            price=1500.0,
            order_type="MARKET",
            product="CNC",
            stop_loss_price=1380.0,
            target_price=1725.0,
            sector="Information Technology",
        )
        approved, reason = validator.validate_intent(intent, sector_counts=None)
        self.assertFalse(approved)
        self.assertIn("Missing sector counts context", reason)

    @patch("src.swing.swing_engine.calculate_adx")
    @patch("src.swing.swing_engine.calculate_relative_strength")
    def test_relative_strength_floor(self, mock_rs, mock_adx):
        import pandas as pd

        mock_adx.return_value = pd.Series([30.0] * 100)
        engine = SwingTradingEngine(mode="TEST")
        dates = pd.date_range("2025-01-01", periods=250, freq="B")
        df = pd.DataFrame(
            {
                "Open": [100.0] * 250,
                "High": [105.0] * 250,
                "Low": [95.0] * 250,
                "Close": [100.0] * 250,
                "Volume": [100000.0] * 250,
            },
            index=dates,
        )
        # Stage 2 setup: current close above 20d high, above 50 ema and 200 sma
        df.loc[df.index[-1], "Close"] = 110.0
        df.loc[df.index[-1], "High"] = 110.0
        df.loc[df.index[-1], "Volume"] = 300000.0

        benchmark_df = df.copy()

        # 1. Negative RS alpha -> rs_pass must be False and qualifies must be False
        mock_rs.return_value = -1.5
        metrics_neg = engine.compute_swing_metrics(df, benchmark_df)
        self.assertIsNotNone(metrics_neg)
        assert metrics_neg is not None
        self.assertFalse(metrics_neg["rs_pass"])
        self.assertFalse(metrics_neg["qualifies"])

        # 2. Positive RS alpha -> rs_pass must be True
        mock_rs.return_value = 2.5
        metrics_pos = engine.compute_swing_metrics(df, benchmark_df)
        self.assertIsNotNone(metrics_pos)
        assert metrics_pos is not None
        self.assertTrue(metrics_pos["rs_pass"])
        self.assertTrue(metrics_pos["qualifies"])

    def test_daily_trade_limit_scoped_to_mis_not_blocking_swing_cnc(self):
        """
        Verifies that max_daily_trades (1 trade/day) strictly limits MIS intraday entries,
        while allowing Swing CNC delivery orders to fill up to SWING_MAX_POSITIONS (2 concurrent slots).
        """
        from src.common.order_manager import OrderManager

        with tempfile.TemporaryDirectory() as tmp_dir:
            temp_path = Path(tmp_dir)
            with (
                patch.object(src.common.order_manager, "DATA_DIR", temp_path),
                patch.object(src.intraday.risk_manager, "DATA_DIR", temp_path),
                patch.object(src.swing.portfolio_manager, "DATA_DIR", temp_path),
            ):
                mock_kite = MockSwingKite()
                om = OrderManager(mode="TEST", kite_client=mock_kite)
                om.orders_today_count = 0
                om.trades_today_count = 0
                om.cnc_trades_today_count = 0

                # 1. First MIS BUY succeeds and increments trades_today_count
                res_mis_1 = om.place_order(
                    symbol="INFY",
                    transaction_type="BUY",
                    quantity=5,
                    price=1000.0,
                    product="MIS",
                    stop_loss_price=985.0,
                    sector="Information Technology",
                )
                self.assertEqual(res_mis_1["status"], "success")
                self.assertEqual(om.trades_today_count, 1)
                self.assertEqual(om.cnc_trades_today_count, 0)

                # 2. Second MIS BUY on same day must be rejected by daily trade limit
                res_mis_2 = om.place_order(
                    symbol="TCS",
                    transaction_type="BUY",
                    quantity=3,
                    price=3000.0,
                    product="MIS",
                    stop_loss_price=2950.0,
                    sector="Information Technology",
                )
                self.assertEqual(res_mis_2["status"], "rejected")
                self.assertIn("Daily BUY trade limit reached", res_mis_2["reason"])

                # 3. PreTradeValidator directly verifies MIS is vetoed but CNC is approved
                validator = PreTradeValidator(mode="TEST")
                intent_mis = OrderIntent(
                    symbol="TCS",
                    transaction_type="BUY",
                    quantity=3,
                    price=3000.0,
                    product="MIS",
                    stop_loss_price=2950.0,
                    sector="Information Technology",
                )
                ok_mis, reason_mis = validator.validate_intent(
                    intent_mis, trades_today_count=1, sector_counts={"Information Technology": 0}
                )
                self.assertFalse(ok_mis)
                self.assertIn("Daily Trade Cap Veto", reason_mis)

                intent_cnc = OrderIntent(
                    symbol="AXISBANK",
                    transaction_type="BUY",
                    quantity=6,
                    price=1400.0,
                    product="CNC",
                    stop_loss_price=1300.0,
                    sector="Private Banks",
                )
                ok_cnc, _ = validator.validate_intent(
                    intent_cnc, trades_today_count=1, sector_counts={"Private Banks": 0}
                )
                self.assertTrue(ok_cnc)

                # 4. Swing CNC BUY 1 succeeds even though MIS trades_today_count == 1
                res_cnc_1 = om.place_order(
                    symbol="AXISBANK",
                    transaction_type="BUY",
                    quantity=6,
                    price=1400.0,
                    product="CNC",
                    stop_loss_price=1300.0,
                    sector="Private Banks",
                )
                self.assertEqual(res_cnc_1["status"], "success")
                self.assertEqual(om.cnc_trades_today_count, 1)
                self.assertEqual(om.trades_today_count, 1)  # MIS count remains 1

                # 5. Swing CNC BUY 2 also succeeds (filling 2nd swing position)
                res_cnc_2 = om.place_order(
                    symbol="ICICIBANK",
                    transaction_type="BUY",
                    quantity=6,
                    price=1600.0,
                    product="CNC",
                    stop_loss_price=1500.0,
                    sector="Private Banks",
                )
                self.assertEqual(res_cnc_2["status"], "success")
                self.assertEqual(om.cnc_trades_today_count, 2)
                self.assertEqual(om.trades_today_count, 1)

    @patch("src.common.pre_trade.is_corporate_action_blackout")
    @patch("src.swing.swing_engine.MarketRegimeDetector")
    @patch("src.swing.swing_engine.is_market_open")
    def test_live_sizing_fills_50pct_slot_and_respects_regime_multiplier(
        self, mock_is_open, mock_regime_cls, mock_corp
    ):
        """Verifies SwingTradingEngine fills 50% slot at A+ conviction and scales by regime_size_mult."""
        mock_is_open.return_value = (True, "Market is OPEN")
        mock_corp.return_value = (False, "VALID", "No upcoming corporate actions")

        cand = {
            "symbol": "TCS",
            "current_price": 2500.0,
            "ema_50": 2400.0,
            "adx": 30.0,
            "rvol": 1.6,
            "rs_alpha": 5.0,
            "conviction_score": 90.0,
        }

        # 1. Full Bull Regime (regime_size_mult=1.0) -> 50% of 100,000 = 50,000 -> 20 shares
        mock_regime = MagicMock()
        mock_regime.detect_regime.return_value = {
            "allow_longs": True,
            "regime": "BULLISH",
            "regime_size_mult": 1.0,
            "description": "Bullish",
        }
        mock_regime_cls.return_value = mock_regime

        engine_full = SwingTradingEngine(mode="PAPER", capital_budget=100000.0)
        engine_full.portfolio_mgr.max_positions = 2
        engine_full.portfolio_mgr.max_allocation_per_stock = 0.50
        engine_full.max_allocation_per_stock = 0.50
        engine_full.stop_loss_pct = 0.06
        entries_full = engine_full.execute_new_entries([cand])
        self.assertEqual(len(entries_full), 1)
        self.assertEqual(entries_full[0]["quantity"], 20)

        # Clean up active position for second check
        engine_full.portfolio_mgr.remove_position("TCS")

        # 2. Hybrid Recovery Regime (regime_size_mult=0.50) -> 25,000 -> 10 shares
        mock_regime.detect_regime.return_value = {
            "allow_longs": True,
            "regime": "HYBRID_RECOVERY",
            "regime_size_mult": 0.50,
            "description": "Hybrid calm recovery",
        }
        entries_half = engine_full.execute_new_entries([cand])
        self.assertEqual(len(entries_half), 1)
        self.assertEqual(entries_half[0]["quantity"], 10)


if __name__ == "__main__":
    unittest.main()
