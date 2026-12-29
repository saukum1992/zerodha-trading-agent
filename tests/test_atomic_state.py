"""
Atomic / fail-closed JSON state persistence.

Covers:
1. atomic_write_json never leaves a partial target and leaves no temp files behind.
2. A failed write (unserializable payload, failing replace) keeps the previous file intact.
3. load_json_state separates missing (fresh start) from corrupt (fail closed).
4. RiskManager fails closed (kill-switch ON) when today's RMS state file is corrupt.
5. TradingAgent refuses to start from a corrupt positions file instead of assuming "flat".
6. A corrupt trade ledger is quarantined, never silently overwritten.
7. OrderManager refuses a corrupt order book.

All tests run inside tests/_isolation.py, so nothing touches the real data/ directory.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import src.common.order_manager
import src.intraday.agent
import src.intraday.risk_manager
import tests._isolation  # noqa: F401  (activates data/ isolation even when run alone)
from src.common.atomic_io import (
    StateFileCorruptError,
    atomic_write_json,
    load_json_state,
    quarantine_corrupt_file,
)


class TestAtomicWriteJson(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.target = self.dir / "state.json"

    def tearDown(self):
        self._td.cleanup()

    def test_roundtrip_and_no_temp_leftovers(self):
        atomic_write_json(self.target, {"a": 1, "b": [1, 2]})
        self.assertEqual(json.loads(self.target.read_text()), {"a": 1, "b": [1, 2]})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["state.json"])

    def test_creates_missing_parent_directory(self):
        nested = self.dir / "x" / "y" / "state.json"
        atomic_write_json(nested, [1])
        self.assertEqual(json.loads(nested.read_text()), [1])

    def test_default_serializer_handles_non_json_types(self):
        from datetime import datetime

        atomic_write_json(self.target, {"t": datetime(2026, 1, 2, 3, 4)})
        self.assertIn("2026-01-02", self.target.read_text())

    def test_unserializable_payload_keeps_previous_file(self):
        atomic_write_json(self.target, {"ok": True})
        with self.assertRaises(TypeError):
            atomic_write_json(self.target, {"bad": object()}, default=None)
        self.assertEqual(json.loads(self.target.read_text()), {"ok": True})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["state.json"])

    def test_failed_replace_keeps_previous_file_and_cleans_temp(self):
        atomic_write_json(self.target, {"ok": True})
        with patch("src.common.atomic_io.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                atomic_write_json(self.target, {"ok": False})
        self.assertEqual(json.loads(self.target.read_text()), {"ok": True})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["state.json"])

    def test_concurrent_writers_never_produce_torn_file(self):
        import threading

        def writer(n: int) -> None:
            for i in range(25):
                atomic_write_json(self.target, {"writer": n, "i": i, "pad": "x" * 2000})

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        data = json.loads(self.target.read_text())  # must parse
        self.assertEqual(len(data["pad"]), 2000)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["state.json"])


class TestLoadJsonState(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.target = Path(self._td.name) / "s.json"

    def tearDown(self):
        self._td.cleanup()

    def test_missing_file_returns_default(self):
        self.assertEqual(load_json_state(self.target, expected_type=dict, default_factory=dict), {})

    def test_valid_file_loaded(self):
        self.target.write_text('{"a": 1}')
        self.assertEqual(
            load_json_state(self.target, expected_type=dict, default_factory=dict), {"a": 1}
        )

    def test_truncated_file_raises(self):
        self.target.write_text('{"a": 1, "b"')
        with self.assertRaises(StateFileCorruptError):
            load_json_state(self.target, expected_type=dict, default_factory=dict)

    def test_empty_file_raises(self):
        self.target.write_text("")
        with self.assertRaises(StateFileCorruptError):
            load_json_state(self.target, expected_type=dict, default_factory=dict)

    def test_wrong_type_raises(self):
        self.target.write_text("[1, 2]")
        with self.assertRaises(StateFileCorruptError):
            load_json_state(self.target, expected_type=dict, default_factory=dict)

    def test_quarantine_preserves_corrupt_bytes(self):
        self.target.write_text("{broken")
        moved = quarantine_corrupt_file(self.target)
        self.assertIsNotNone(moved)
        assert moved is not None
        self.assertFalse(self.target.exists())
        self.assertEqual(moved.read_text(), "{broken")
        self.assertIn(".corrupt-", moved.name)

    def test_quarantine_missing_file_is_noop(self):
        self.assertIsNone(quarantine_corrupt_file(self.target))


class TestRiskManagerFailsClosed(unittest.TestCase):
    def test_corrupt_state_today_activates_kill_switch(self):
        rm = src.intraday.risk_manager.RiskManager(mode="TEST")
        rm.state_file.write_text('{"date": "2026-01-01", "kill_sw')  # torn write
        rm._load_daily_state()
        self.assertTrue(rm.kill_switch_triggered)
        self.assertIn("unreadable", rm.kill_reason)
        # The kill state is persisted over the corrupt file, so a restart stays halted.
        persisted = json.loads(rm.state_file.read_text())
        self.assertTrue(persisted["kill_switch_triggered"])
        rm2 = src.intraday.risk_manager.RiskManager(mode="TEST")
        self.assertTrue(rm2.kill_switch_triggered)

    def test_active_kill_switch_survives_restart(self):
        rm = src.intraday.risk_manager.RiskManager(mode="TEST")
        rm.kill_switch_triggered = True
        rm.kill_reason = "manual"
        rm._save_daily_state()
        rm2 = src.intraday.risk_manager.RiskManager(mode="TEST")
        self.assertTrue(rm2.kill_switch_triggered)

    def test_stale_state_from_previous_day_still_resets(self):
        rm = src.intraday.risk_manager.RiskManager(mode="TEST")
        rm.state_file.write_text(
            json.dumps({"date": "2000-01-01", "kill_switch_triggered": True, "kill_reason": "old"})
        )
        rm._load_daily_state()
        self.assertFalse(rm.kill_switch_triggered)


class TestAgentStateFiles(unittest.TestCase):
    def test_corrupt_positions_file_refuses_start(self):
        data_dir = src.intraday.agent.DATA_DIR
        pos_file = data_dir / "active_positions_test.json"
        pos_file.write_text('{"RELIANCE": {"qty": 1')  # truncated
        with self.assertRaises(StateFileCorruptError):
            src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        # The evidence is left in place for the operator.
        self.assertEqual(pos_file.read_text(), '{"RELIANCE": {"qty": 1')

    def test_missing_positions_file_is_fresh_start(self):
        agent = src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        self.assertEqual(agent.active_positions, {})

    def test_save_positions_is_atomic_and_roundtrips(self):
        agent = src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        agent.active_positions = {"INFY": {"quantity": 5, "entry_price": 1500.0}}
        agent._save_active_positions()
        self.assertEqual(agent._load_active_positions(), agent.active_positions)
        leftovers = [p.name for p in agent.positions_log_file.parent.glob(".*.tmp")]
        self.assertEqual(leftovers, [])

    def test_corrupt_trade_ledger_is_quarantined_not_overwritten(self):
        agent = src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        agent.trades_log_file.write_text('[{"symbol": "OLD"')  # torn
        agent._record_closed_trade({"symbol": "NEW", "pnl": 1.0, "return_pct": 0.1})
        self.assertEqual(json.loads(agent.trades_log_file.read_text())[0]["symbol"], "NEW")
        quarantined = list(
            agent.trades_log_file.parent.glob(f"{agent.trades_log_file.name}.corrupt-*")
        )
        self.assertEqual(len(quarantined), 1)
        self.assertIn("OLD", quarantined[0].read_text())

    def test_trade_ledger_appends(self):
        agent = src.intraday.agent.TradingAgent(mode="TEST", strategy_name="Consensus")
        agent._record_closed_trade({"symbol": "A", "pnl": 1.0, "return_pct": 0.1})
        agent._record_closed_trade({"symbol": "B", "pnl": -1.0, "return_pct": -0.1})
        rows = json.loads(agent.trades_log_file.read_text())
        self.assertEqual([r["symbol"] for r in rows], ["A", "B"])


class TestOrderBookState(unittest.TestCase):
    def test_corrupt_order_book_refused(self):
        data_dir = src.common.order_manager.DATA_DIR
        om = src.common.order_manager.OrderManager(mode="TEST", kite_client=object())
        om.orders_log_file.write_text('[{"order_id": "1"')
        with self.assertRaises(StateFileCorruptError):
            src.common.order_manager.OrderManager(mode="TEST", kite_client=object())
        self.assertTrue(str(om.orders_log_file).startswith(str(data_dir)))

    def test_order_book_roundtrip(self):
        om = src.common.order_manager.OrderManager(mode="TEST", kite_client=object())
        om.orders = [{"order_id": "1", "symbol": "TCS"}]
        om._save_orders()
        om2 = src.common.order_manager.OrderManager(mode="TEST", kite_client=object())
        self.assertEqual(om2.orders, [{"order_id": "1", "symbol": "TCS"}])
        self.assertTrue(os.path.exists(om.orders_log_file))


if __name__ == "__main__":
    unittest.main()
