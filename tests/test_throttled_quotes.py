import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import src.common.order_manager
from src.common.order_manager import OrderManager


class TestThrottledQuotes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = tempfile.TemporaryDirectory()
        cls.orig_om_data = src.common.order_manager.DATA_DIR
        src.common.order_manager.DATA_DIR = Path(cls.test_dir.name)

    @classmethod
    def tearDownClass(cls):
        src.common.order_manager.DATA_DIR = cls.orig_om_data
        cls.test_dir.cleanup()

    def setUp(self):
        # Reset global quote timer and force zerodha quote path
        src.common.order_manager._LAST_QUOTE_TIME = 0.0
        ds_patch = patch.object(src.common.order_manager.config, "DATA_SOURCE", "zerodha")
        ds_patch.start()
        self.addCleanup(ds_patch.stop)
        self.mock_kite = MagicMock()
        self.mock_kite.quote.return_value = {
            "NSE:INFY": {"last_price": 1000.0, "lower_circuit_limit": 900.0},
            "NSE:TCS": {"last_price": 3500.0, "lower_circuit_limit": 3150.0},
            "NSE:RELIANCE": {"last_price": 2800.0, "lower_circuit_limit": 2520.0},
        }
        self.om = OrderManager(mode="TEST")
        self.om.kite = self.mock_kite

    def test_n_symbols_produce_single_batched_broker_call(self):
        """
        Verify that querying N symbols results in exactly 1 call to kite.quote with all symbols.
        """
        symbols = ["INFY", "TCS", "RELIANCE"]
        quotes = self.om.get_quotes(symbols)

        self.mock_kite.quote.assert_called_once_with(["NSE:INFY", "NSE:TCS", "NSE:RELIANCE"])
        self.assertIn("NSE:INFY", quotes)
        self.assertIn("INFY", quotes)
        self.assertEqual(quotes["INFY"]["last_price"], 1000.0)
        self.assertEqual(quotes["TCS"]["last_price"], 3500.0)
        self.assertEqual(quotes["RELIANCE"]["last_price"], 2800.0)

    @patch("time.sleep")
    def test_back_to_back_calls_enforce_throttling(self, mock_sleep):
        """
        Verify that back-to-back calls enforce >= 1.05s spacing via time.sleep.
        """
        t0 = 100.0
        with patch("time.time", side_effect=[t0, t0, t0 + 0.2, t0 + 0.2, t0 + 1.05]):
            # First call at t0
            self.om.get_quotes(["INFY"])
            self.assertEqual(mock_sleep.call_count, 0)

            # Second call at t0 + 0.2 (elapsed = 0.2 < 1.05)
            self.om.get_quotes(["TCS"])
            mock_sleep.assert_called_once()
            slept_duration = mock_sleep.call_args[0][0]
            self.assertAlmostEqual(slept_duration, 0.85, places=2)

    def test_quote_failure_returns_empty_dict_fail_safe(self):
        """
        Verify that broker exceptions or network timeouts return an empty dict cleanly.
        """
        self.mock_kite.quote.side_effect = RuntimeError("503 Service Unavailable")
        quotes = self.om.get_quotes(["INFY"])
        self.assertEqual(quotes, {})

    def test_empty_symbols_or_missing_kite_returns_empty_dict(self):
        """
        Verify that empty symbol lists or None kite client immediately return empty dict without broker calls.
        """
        self.assertEqual(self.om.get_quotes([]), {})
        self.om.kite = None
        self.assertEqual(self.om.get_quotes(["INFY"]), {})
        self.mock_kite.quote.assert_not_called()

    def test_thread_safe_concurrent_access(self):
        """
        Verify thread safety when multiple threads request quotes concurrently.
        """
        results = []

        def worker(sym):
            q = self.om.get_quotes([sym])
            results.append(q)

        threads = [threading.Thread(target=worker, args=(sym,)) for sym in ["INFY", "TCS"]]
        with patch("time.sleep"):
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(len(results), 2)
        self.assertEqual(self.mock_kite.quote.call_count, 2)


if __name__ == "__main__":
    unittest.main()
