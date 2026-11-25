"""
Verifies that tests/_isolation.py blocks real network/API calls and redirects data paths
away from the repository's real data/ directory.
"""

import builtins
import webbrowser

import requests

from src.common import auth, config, data_loader
from tests._isolation import REAL_DATA_DIR, IsolatedTestCase


class TestIsolationGuards(IsolatedTestCase):
    def test_real_network_calls_are_blocked(self):
        with self.assertRaises(RuntimeError):
            requests.Session().get("https://www.nseindia.com")
        with self.assertRaises(RuntimeError):
            data_loader._get_kite()

    def test_auth_browser_and_input_are_blocked(self):
        with self.assertRaisesRegex(RuntimeError, "auth must be mocked in tests"):
            auth.get_kite_client()
        with self.assertRaisesRegex(RuntimeError, "auth must be mocked in tests"):
            webbrowser.open("https://kite.zerodha.com")
        with self.assertRaisesRegex(RuntimeError, "auth must be mocked in tests"):
            builtins.input("token:")

    def test_data_paths_redirected_to_temp_dir(self):
        self.assertNotEqual(data_loader.DATA_DIR.resolve(), REAL_DATA_DIR.resolve())
        self.assertNotEqual(data_loader.CACHE_DIR.resolve(), (REAL_DATA_DIR / "historical").resolve())
        self.assertNotEqual(
            config.TOKEN_FILE_PATH.resolve(),
            (REAL_DATA_DIR.parent / "access_token.txt").resolve(),
        )
