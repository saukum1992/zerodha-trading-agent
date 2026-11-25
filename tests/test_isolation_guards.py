"""
Verifies that tests/_isolation.py blocks real network/API calls and redirects data paths
away from the repository's real data/ directory.
"""

import requests

from src.common import data_loader
from tests._isolation import REAL_DATA_DIR, IsolatedTestCase


class TestIsolationGuards(IsolatedTestCase):
    def test_real_network_calls_are_blocked(self):
        with self.assertRaises(RuntimeError):
            requests.Session().get("https://www.nseindia.com")
        with self.assertRaises(RuntimeError):
            data_loader._get_kite()

    def test_data_paths_redirected_to_temp_dir(self):
        self.assertNotEqual(data_loader.DATA_DIR.resolve(), REAL_DATA_DIR.resolve())
        self.assertNotEqual(data_loader.CACHE_DIR.resolve(), (REAL_DATA_DIR / "historical").resolve())
