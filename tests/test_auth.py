"""
Unit tests for src/common/auth.py token verification, retry on network errors,
and re-authentication only on TokenException.
"""

import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from src.common import auth, config
from src.common.auth import get_kite_client as _real_get_kite_client
from tests._isolation import IsolatedTestCase


class _FakeTokenException(Exception):
    pass


class TestAuthTokenHandling(IsolatedTestCase):
    def _run_auth(self, mock_kite: MagicMock, token_content: str = "valid_tok"):
        fake_kite_mod = types.ModuleType("kiteconnect")
        fake_kite_mod.KiteConnect = MagicMock(return_value=mock_kite)  # type: ignore[attr-defined]
        fake_exc_mod = types.ModuleType("kiteconnect.exceptions")
        fake_exc_mod.TokenException = _FakeTokenException  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory() as td:
            tok_path = Path(td) / "access_token.txt"
            tok_path.write_text(token_content, encoding="utf-8")
            with (
                patch.dict(
                    sys.modules,
                    {"kiteconnect": fake_kite_mod, "kiteconnect.exceptions": fake_exc_mod},
                ),
                patch.object(config, "API_KEY", "dummy_key"),
                patch.object(config, "API_SECRET", "dummy_secret"),
                patch.object(config, "TOKEN_FILE_PATH", tok_path),
                patch("src.common.auth.get_kite_client", _real_get_kite_client),
                patch("src.common.auth._cached_kite_client", None),
                patch("src.common.auth.time.sleep") as mock_sleep,
                patch("src.common.auth.webbrowser.open") as mock_browser,
                patch("builtins.input", return_value="req_tok_123") as mock_input,
            ):
                try:
                    client = auth.get_kite_client()
                    return client, tok_path.read_text(encoding="utf-8"), mock_sleep, mock_browser, mock_input, None
                except Exception as exc:
                    return None, tok_path.read_text(encoding="utf-8"), mock_sleep, mock_browser, mock_input, exc

    def test_valid_token_reuses_without_reauth(self):
        mock_kite = MagicMock()
        mock_kite.profile.return_value = {"user_name": "Tester", "user_id": "AB1234"}

        client, tok_after, mock_sleep, mock_browser, mock_input, err = self._run_auth(
            mock_kite, "tok_existing"
        )
        self.assertIsNone(err)
        self.assertIs(client, mock_kite)
        self.assertEqual(tok_after, "tok_existing")
        mock_kite.profile.assert_called_once()
        mock_browser.assert_not_called()
        mock_input.assert_not_called()
        mock_sleep.assert_not_called()

    def test_token_exception_triggers_reauth_and_saves_new_token(self):
        mock_kite = MagicMock()
        mock_kite.profile.side_effect = _FakeTokenException("Invalid token")
        mock_kite.login_url.return_value = "https://kite.zerodha.com/connect/login?api_key=dummy"
        mock_kite.generate_session.return_value = {
            "access_token": "tok_new_456",
            "user_name": "Tester",
            "user_id": "AB1234",
        }

        client, tok_after, mock_sleep, mock_browser, mock_input, err = self._run_auth(
            mock_kite, "tok_expired"
        )
        self.assertIsNone(err)
        self.assertIs(client, mock_kite)
        self.assertEqual(tok_after, "tok_new_456")
        mock_kite.profile.assert_called_once()
        mock_browser.assert_called_once()
        mock_input.assert_called_once()
        mock_kite.generate_session.assert_called_once_with("req_tok_123", api_secret="dummy_secret")
        mock_sleep.assert_not_called()

    def test_network_error_retries_without_reauth_and_preserves_token(self):
        mock_kite = MagicMock()
        mock_kite.profile.side_effect = requests.exceptions.ConnectTimeout("503 / timeout")

        client, tok_after, mock_sleep, mock_browser, mock_input, err = self._run_auth(
            mock_kite, "tok_still_valid"
        )
        self.assertIsNone(client)
        self.assertIsInstance(err, ConnectionError)
        self.assertEqual(tok_after, "tok_still_valid")
        self.assertEqual(mock_kite.profile.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)
        mock_browser.assert_not_called()
        mock_input.assert_not_called()
        mock_kite.generate_session.assert_not_called()
