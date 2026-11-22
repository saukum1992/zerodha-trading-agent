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
        dates = pd.date_range("2026-01-01", periods=100, freq="B")
        df = pd.DataFrame(
            {
                "Open": [100.0] * 100,
                "High": [105.0] * 100,
                "Low": [95.0] * 100,
                "Close": [100.0] * 100,
                "Volume": [100000.0] * 100,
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


if __name__ == "__main__":
    unittest.main()
