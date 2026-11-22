"""
Comprehensive Institutional Safety Guardrail & Verification Test Suite.
Validates:
1. Isolated temporary test environment (never touches production data/ledgers)
2. run_cycle() market hours control-flow halting (verifies unpacked tuple semantics)
3. run_cycle() daily loss limit breach triggering square-off
4. Strategy Exit Signal (Bearish, signal == -1) execution in monitor
5. Liquidity veto using 'Volume' column (fails closed on zero/missing turnover)
6. Kill-switch flattening open positions before halting
7. orders_today_count date reset and reduce-only exit exemption
8. Fail-closed macro regime detection on exceptions
9. Broker reconciliation detecting positions closed by exchange SL
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytz

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


import src.agent
import src.common.order_manager
import src.execution.order_manager
import src.execution.risk_manager
import src.intraday.agent
import src.intraday.events
import src.intraday.risk_manager
import src.strategy.events
from src.common.market_regime import MarketRegimeDetector

IST = pytz.timezone("Asia/Kolkata")


class MockKiteClient:
    """Deterministic Mock Kite Client for tests."""

    def __init__(self, should_fail_quote=False):
        self.should_fail_quote = should_fail_quote
        self.orders_placed = []

    def quote(self, symbols):
        if self.should_fail_quote:
            raise RuntimeError("Zerodha 503 Service Unavailable / Timeout")
        if isinstance(symbols, str):
            symbols = [symbols]
        res = {}
        for s in symbols:
            res[s] = {
                "last_price": 1000.0,
                "lower_circuit_limit": 900.0,
                "upper_circuit_limit": 1100.0,
                "depth": {
                    "buy": [{"price": 999.80, "quantity": 100}],
                    "sell": [{"price": 1000.10, "quantity": 100}],
                },
            }
        return res

    def positions(self):
        return {"net": []}

    def margins(self, segment="equity"):
        return {
            "net": 50000.0,
            "available": {"live_balance": 50000.0, "collateral": 0.0},
        }

    def place_order(self, **kwargs):
        self.orders_placed.append(kwargs)
        return "MOCK_ORD_123"

    def cancel_order(self, **kwargs):
        return True

    def order_history(self, order_id):
        return [{"status": "COMPLETE", "filled_quantity": 10, "average_price": 1000.0}]


class TestSafetyGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create an isolated temporary directory for all test state and ledgers
        cls.test_dir = tempfile.TemporaryDirectory()
        cls.temp_data_path = Path(cls.test_dir.name)

        # Monkeypatch DATA_DIR across modules
        cls.orig_agent_data = src.intraday.agent.DATA_DIR
        cls.orig_om_data = src.common.order_manager.DATA_DIR
        cls.orig_rm_data = src.intraday.risk_manager.DATA_DIR
        cls.orig_ev_data = src.intraday.events.DATA_DIR

        src.intraday.agent.DATA_DIR = cls.temp_data_path
        src.agent.DATA_DIR = cls.temp_data_path
        src.common.order_manager.DATA_DIR = cls.temp_data_path
        src.execution.order_manager.DATA_DIR = cls.temp_data_path
        src.intraday.risk_manager.DATA_DIR = cls.temp_data_path
        src.execution.risk_manager.DATA_DIR = cls.temp_data_path
        src.intraday.events.DATA_DIR = cls.temp_data_path
        src.strategy.events.DATA_DIR = cls.temp_data_path

    @classmethod
    def tearDownClass(cls):
        src.intraday.agent.DATA_DIR = cls.orig_agent_data
        src.agent.DATA_DIR = cls.orig_agent_data
        src.common.order_manager.DATA_DIR = cls.orig_om_data
        src.execution.order_manager.DATA_DIR = cls.orig_om_data
        src.intraday.risk_manager.DATA_DIR = cls.orig_rm_data
        src.execution.risk_manager.DATA_DIR = cls.orig_rm_data
        src.intraday.events.DATA_DIR = cls.orig_ev_data
        src.strategy.events.DATA_DIR = cls.orig_ev_data
        cls.test_dir.cleanup()

    def setUp(self):
        self.agent = src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        self.agent.order_manager.kite = MockKiteClient()
        self.agent.active_positions.clear()
        self.agent._save_active_positions()

    def test_run_cycle_halts_when_market_closed(self):
        """
        Verify run_cycle() unpacks is_market_open() tuple and halts immediately
        without scanning or trading when market is closed.
        """
        self.agent.is_market_open = MagicMock(return_value=(False, "Market is closed on weekends"))
        self.agent.scan_watchlist = MagicMock()
        self.agent.evaluate_and_trade = MagicMock()

        self.agent.run_cycle(ignore_hours=False)

        # Must have evaluated the tuple, printed closure reason, and returned immediately
        self.agent.scan_watchlist.assert_not_called()
        self.agent.evaluate_and_trade.assert_not_called()

    def test_run_cycle_triggers_square_off_on_daily_loss_breach(self):
        """
        Verify run_cycle() unpacks check_daily_loss() and triggers square_off_all_positions().
        """
        self.agent.is_market_open = MagicMock(return_value=(True, "Market is Open"))
        self.agent.should_square_off = MagicMock(return_value=False)
        self.agent.square_off_all_positions = MagicMock()
        self.agent.order_manager.risk_manager.check_daily_loss = MagicMock(
            return_value=(False, "Daily MTM loss limit breached (-₹2,500 > -₹2,000)")
        )

        self.agent.run_cycle(ignore_hours=False)

        self.agent.square_off_all_positions.assert_called_once_with(
            reason="Daily Loss Limit Breached"
        )

    def test_strategy_exit_signal_bearish_triggers(self):
        """
        Verify that a Bearish strategy exit signal (signal == -1) closes the position.
        """
        self.agent.active_positions["INFY"] = {
            "symbol": "INFY",
            "entry_time": "2026-11-20 10:00:00",
            "entry_price": 1000.0,
            "quantity": 10,
            "stop_loss": 900.0,
            "target": 1200.0,
            "peak_price": 1000.0,
            "atr": 10.0,
            "is_runner": False,
            "sl_order_id": None,
        }
        self.agent._save_active_positions()

        # Bearish consensus signal (-1)
        bearish_signal = {"symbol": "INFY", "price": 1005.0, "signal": -1}

        # Monitor active positions with the bearish signal
        remaining = self.agent.monitor_active_positions([bearish_signal])

        self.assertEqual(remaining, 0, "Position must be exited on bearish signal")
        self.assertNotIn("INFY", self.agent.active_positions)

        # Check recorded trade in isolated test ledger
        with open(self.agent.trades_log_file) as f:
            trades = json.load(f)
        self.assertEqual(len(trades), 1)
        self.assertIn("Strategy Exit Signal (Bearish)", trades[0]["exit_reason"])

    def test_liquidity_veto_with_volume_column_fails_closed(self):
        """
        Verify that liquidity check reads 'Volume' (capitalized) and fails closed on zero or low turnover.
        """
        # Low turnover: 10 shares @ ₹100 = ₹1,000 < ₹500,000 threshold
        low_volume_item = {
            "symbol": "INFY",
            "price": 100.0,
            "signal": 1,
            "Volume": 10.0,
            "turnover_15m": 1000.0,
            "news_sentiment": "BULLISH",
            "sector": "IT",
        }

        self.agent.active_positions.clear()
        self.agent.execute_new_entries([low_volume_item], ignore_hours=True)
        self.assertEqual(len(self.agent.active_positions), 0, "Low turnover setup must be vetoed")

        # Zero turnover: missing or 0 volume
        zero_volume_item = {
            "symbol": "TCS",
            "price": 3000.0,
            "signal": 1,
            "Volume": 0.0,
            "turnover_15m": 0.0,
            "news_sentiment": "BULLISH",
            "sector": "IT",
        }
        self.agent.execute_new_entries([zero_volume_item], ignore_hours=True)
        self.assertEqual(
            len(self.agent.active_positions), 0, "Zero turnover setup must fail closed"
        )

    def test_kill_switch_flattens_open_positions_before_halting(self):
        """
        Verify that if kill_switch_triggered is on, run_cycle flattens any open positions
        before returning so no positions are orphaned.
        """
        self.agent.active_positions["TCS"] = {
            "symbol": "TCS",
            "entry_price": 3500.0,
            "quantity": 5,
            "stop_loss": 3400.0,
            "target": 3700.0,
        }
        self.agent.order_manager.risk_manager.kill_switch_triggered = True
        self.agent.square_off_all_positions = MagicMock()

        self.agent.run_cycle(ignore_hours=True)

        self.agent.square_off_all_positions.assert_called_once_with(
            reason="Kill-Switch Active - Flattening Orphaned Positions"
        )

    def test_orders_today_count_date_reset_and_reduce_only_exemption(self):
        """
        Verify max_daily_orders resets on new date and strictly exempts SELL exits.
        """
        om = self.agent.order_manager
        om.orders_today_count = 30
        om.orders_today_date = datetime.now(IST).date()

        # 1. New BUY order must be rejected when limit hit
        buy_res = om.place_order(
            symbol="INFY",
            transaction_type="BUY",
            quantity=5,
            price=1000.0,
            stop_loss_price=950.0,
        )
        self.assertEqual(buy_res["status"], "rejected")
        self.assertIn("Daily BUY order limit reached", buy_res["reason"])

        # 2. SELL / exit order must pass through even when limit hit
        sell_res = om.place_order(symbol="INFY", transaction_type="SELL", quantity=5, price=1000.0)
        self.assertEqual(
            sell_res["status"],
            "success",
            "SELL order must be exempt from max_daily_orders",
        )

        # 3. Simulate date rollover: count must reset
        om.orders_today_date = datetime.now(IST).date() - timedelta(days=1)
        buy_res_next_day = om.place_order(
            symbol="INFY",
            transaction_type="BUY",
            quantity=5,
            price=1000.0,
            stop_loss_price=950.0,
        )
        self.assertEqual(
            buy_res_next_day["status"], "success", "Order count must reset on new date"
        )
        self.assertEqual(om.orders_today_count, 1)

    def test_macro_regime_fails_closed_on_error(self):
        """
        Verify MarketRegimeDetector returns allow_longs=False on unhandled errors.
        """
        detector = MarketRegimeDetector(benchmark_symbol="NON_EXISTENT_INDEX")
        regime = detector.detect_regime()
        self.assertFalse(regime["allow_longs"], "Regime must fail closed when index data fails")
        self.assertIn("UNKNOWN", regime["regime"])

    def test_broker_reconciliation_detects_closed_positions(self):
        """
        Verify reconcile_with_broker detects when a position was closed on broker (e.g. by exchange SL)
        and returns it in closed_detected rather than silently deleting it.
        """
        om = self.agent.order_manager
        om.mode = "LIVE"
        om.kite = MockKiteClient()
        # Broker net positions is empty
        om.kite.positions = MagicMock(return_value={"net": []})

        active_positions = {
            "INFY": {
                "symbol": "INFY",
                "entry_price": 1000.0,
                "quantity": 10,
                "stop_loss": 980.0,
                "sl_order_id": "MOCK_SL_123",
            }
        }

        reconciled, closed_detected = om.reconcile_with_broker(active_positions)
        self.assertEqual(len(reconciled), 0, "Reconciled active positions must be empty")
        self.assertEqual(len(closed_detected), 1, "Must detect closed position")
        self.assertEqual(closed_detected[0]["symbol"], "INFY")
        self.assertEqual(closed_detected[0]["exit_price"], 1000.0)


if __name__ == "__main__":
    unittest.main()
