"""
Unit tests for src/common/auth.py token verification, retry on network errors,
and re-authentication only on TokenException.
"""

import io
import socket
import sys
import tempfile
import threading
import types
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytz
import requests

from src.common import auth, config
from src.common.auth import TelegramAuthController
from src.common.auth import get_kite_client as _real_get_kite_client
from tests._isolation import IsolatedTestCase

IST = pytz.timezone("Asia/Kolkata")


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
                    return (
                        client,
                        tok_path.read_text(encoding="utf-8"),
                        mock_sleep,
                        mock_browser,
                        mock_input,
                        None,
                    )
                except Exception as exc:
                    return (
                        None,
                        tok_path.read_text(encoding="utf-8"),
                        mock_sleep,
                        mock_browser,
                        mock_input,
                        exc,
                    )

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

    def test_headless_telegram_login_when_stdin_eof(self):
        """Verifies get_kite_client falls back cleanly to Telegram /login when stdin hits EOFError."""
        mock_kite = MagicMock()
        mock_kite.login_url.return_value = "https://kite.zerodha.com/connect/login?api_key=dummy"
        mock_kite.generate_session.return_value = {
            "access_token": "tok_tg_789",
            "user_name": "Remote Trader",
            "user_id": "RT9999",
        }
        fake_kite_mod = types.ModuleType("kiteconnect")
        fake_kite_mod.KiteConnect = MagicMock(return_value=mock_kite)  # type: ignore[attr-defined]
        fake_exc_mod = types.ModuleType("kiteconnect.exceptions")
        fake_exc_mod.TokenException = _FakeTokenException  # type: ignore[attr-defined]

        mock_notifier = MagicMock()
        mock_notifier.is_configured = True
        mock_notifier.send_login_prompt.return_value = True
        mock_notifier.wait_for_login_token.return_value = (
            "http://127.0.0.1/?action=login&status=success&request_token=tg_req_789"
        )

        with tempfile.TemporaryDirectory() as td:
            tok_path = Path(td) / "access_token.txt"
            with (
                patch.dict(
                    sys.modules,
                    {"kiteconnect": fake_kite_mod, "kiteconnect.exceptions": fake_exc_mod},
                ),
                patch.object(config, "API_KEY", "dummy_key"),
                patch.object(config, "API_SECRET", "dummy_secret"),
                patch.object(config, "TOKEN_FILE_PATH", tok_path),
                patch.object(config, "TELEGRAM_LOGIN_ENABLED", True),
                patch("src.common.auth.get_kite_client", _real_get_kite_client),
                patch("src.common.auth._cached_kite_client", None),
                patch("src.common.auth.get_telegram_notifier", return_value=mock_notifier),
                patch("src.common.auth.webbrowser.open"),
                patch("builtins.input", side_effect=EOFError),
            ):
                client = auth.get_kite_client()
                self.assertIs(client, mock_kite)
                self.assertEqual(tok_path.read_text(encoding="utf-8"), "tok_tg_789")
                mock_kite.generate_session.assert_called_once_with(
                    "tg_req_789", api_secret="dummy_secret"
                )
                mock_notifier.send_login_prompt.assert_called_once()
                mock_notifier.send_login_success.assert_called_once_with("Remote Trader", "RT9999")

    def test_telegram_auth_controller_premarket_reminder_and_login_command(self):
        """Verifies once-per-day pre-market reminder and /login command token refresh."""
        mock_kite = MagicMock()
        mock_kite.login_url.return_value = "https://kite.zerodha.com/connect/login?api_key=dummy"
        mock_kite.generate_session.return_value = {
            "access_token": "tok_cmd_321",
            "user_name": "Cmd User",
            "user_id": "CU0001",
        }
        fake_kite_mod = types.ModuleType("kiteconnect")
        fake_kite_mod.KiteConnect = MagicMock(return_value=mock_kite)  # type: ignore[attr-defined]
        fake_exc_mod = types.ModuleType("kiteconnect.exceptions")
        fake_exc_mod.TokenException = _FakeTokenException  # type: ignore[attr-defined]

        mock_notifier = MagicMock()
        mock_notifier.is_configured = True
        mock_notifier.send_login_prompt.return_value = True
        from src.common.alerts.telegram_notifier import TelegramNotifier

        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        received_clients: list[object] = []
        ctrl = TelegramAuthController(
            mode="LIVE",
            on_authenticated=lambda c: received_clients.append(c),
        )

        with tempfile.TemporaryDirectory() as td:
            tok_path = Path(td) / "access_token.txt"
            with (
                patch.dict(
                    sys.modules,
                    {"kiteconnect": fake_kite_mod, "kiteconnect.exceptions": fake_exc_mod},
                ),
                patch.object(config, "API_KEY", "dummy_key"),
                patch.object(config, "API_SECRET", "dummy_secret"),
                patch.object(config, "TOKEN_FILE_PATH", tok_path),
                patch.object(config, "TELEGRAM_LOGIN_ENABLED", True),
                patch.object(config, "PREMARKET_AUTH_REMINDER", True),
                patch.object(config, "PREMARKET_AUTH_REMINDER_TIME", "08:00"),
                patch("src.common.auth._cached_kite_client", None),
            ):
                # Early Monday 06:30 IST TokenException -> pauses loop but defers Telegram prompt until 08:00
                mon_early = IST.localize(datetime(2026, 12, 7, 6, 30))
                ctrl.handle_token_exception(mock_notifier, detail="Token reset", now_ist=mon_early)
                self.assertTrue(ctrl.awaiting_auth)
                mock_notifier.send_login_prompt.assert_not_called()

                # Monday 08:05 IST -> should send pre-market reminder once
                mon_premarket = IST.localize(datetime(2026, 12, 7, 8, 5))
                self.assertTrue(ctrl.check_premarket_reminder(mock_notifier, now_ist=mon_premarket))
                # Second call same morning -> suppressed
                self.assertFalse(
                    ctrl.check_premarket_reminder(mock_notifier, now_ist=mon_premarket)
                )
                mock_notifier.send_login_prompt.assert_called_once()

                # TokenException pauses loop into awaiting_auth
                ctrl.handle_token_exception(
                    mock_notifier, detail="Invalid token", now_ist=mon_premarket
                )
                self.assertTrue(ctrl.awaiting_auth)

                # Non-login command returns False
                self.assertFalse(ctrl.handle_telegram_command("/status", mock_notifier))

                # Bare /login sends link without error
                self.assertTrue(ctrl.handle_telegram_command("/login", mock_notifier))

                # /login <url> activates new session and clears awaiting_auth
                handled = ctrl.handle_telegram_command(
                    "/login http://127.0.0.1/?action=login&status=success&request_token=cmd_req_321",
                    mock_notifier,
                )
                self.assertTrue(handled)
                self.assertFalse(ctrl.awaiting_auth)
                self.assertEqual(tok_path.read_text(encoding="utf-8"), "tok_cmd_321")
                self.assertEqual(received_clients, [mock_kite])
                mock_notifier.send_login_success.assert_called_once_with("Cmd User", "CU0001")
            ctrl.stop_callback_listener()

    def test_swing_loop_pauses_on_token_exception_and_resumes_after_telegram_login(self):
        """Verifies SwingTradingEngine pauses on TokenException and resumes after /login."""
        from src.swing.swing_engine import SwingTradingEngine

        mock_kite = MagicMock()
        mock_kite.login_url.return_value = "https://kite.zerodha.com/connect/login?api_key=dummy"
        mock_kite.generate_session.return_value = {
            "access_token": "tok_resumed_999",
            "user_name": "Loop User",
            "user_id": "LU0009",
        }
        fake_kite_mod = types.ModuleType("kiteconnect")
        fake_kite_mod.KiteConnect = MagicMock(return_value=mock_kite)  # type: ignore[attr-defined]
        fake_exc_mod = types.ModuleType("kiteconnect.exceptions")
        fake_exc_mod.TokenException = _FakeTokenException  # type: ignore[attr-defined]

        mock_notifier = MagicMock()
        mock_notifier.is_configured = True
        mock_notifier.send_login_prompt.return_value = True
        from src.common.alerts.telegram_notifier import TelegramNotifier

        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command
        # Cycle 1 fails with TokenException -> Cycle 2 skipped while awaiting_auth -> sleep poll delivers /login -> Cycle 3 succeeds!
        mock_notifier.poll_commands.side_effect = [
            [],
            ["/login http://127.0.0.1/?request_token=resume_tok_999"],
            [],
        ]

        with tempfile.TemporaryDirectory() as td:
            tok_path = Path(td) / "access_token.txt"
            with (
                patch.dict(
                    sys.modules,
                    {"kiteconnect": fake_kite_mod, "kiteconnect.exceptions": fake_exc_mod},
                ),
                patch.object(config, "API_KEY", "dummy_key"),
                patch.object(config, "API_SECRET", "dummy_secret"),
                patch.object(config, "TOKEN_FILE_PATH", tok_path),
                patch.object(config, "TELEGRAM_LOGIN_ENABLED", True),
                patch("src.swing.swing_engine.get_telegram_notifier", return_value=mock_notifier),
                patch("src.swing.swing_engine.send_telegram_alert"),
                patch("src.swing.swing_engine.install_crash_and_signal_handlers"),
                patch("src.swing.swing_engine.log_event"),
                patch("src.swing.swing_engine.time.sleep", return_value=None),
            ):
                engine = SwingTradingEngine(mode="TEST", kite_client=mock_kite)
                engine.run_cycle = MagicMock(
                    side_effect=[_FakeTokenException("Token expired"), {"status": "ok"}]
                )
                engine.run_continuous_loop(poll_interval_seconds=2, ignore_hours=True, max_cycles=3)

                # Cycle 1 raised TokenException, Cycle 2 skipped (awaiting_auth until sleep poll), Cycle 3 succeeded
                self.assertEqual(engine.run_cycle.call_count, 2)
                self.assertFalse(engine.auth_controller.awaiting_auth)
                self.assertIs(engine.order_mgr.kite, mock_kite)
                mock_notifier.send_login_success.assert_called_once_with("Loop User", "LU0009")

    def test_engines_reject_unidentified_telegram_commands_with_error(self):
        """Verifies SwingTradingEngine and TradingAgent reject /logon typos and send an error reply."""
        from src.common.alerts.telegram_notifier import TelegramNotifier
        from src.intraday.agent import TradingAgent
        from src.swing.swing_engine import SwingTradingEngine

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        swing_engine = SwingTradingEngine(mode="TEST", kite_client=MagicMock())
        self.assertFalse(
            swing_engine._handle_telegram_command(
                "/logon http://127.0.0.1/?request_token=typo123", mock_notifier
            )
        )
        mock_notifier.send_unrecognized_command_error.assert_called_once_with(
            "/logon http://127.0.0.1/?request_token=typo123"
        )

        intraday_agent = TradingAgent(mode="TEST", strategy_name="Consensus")
        intraday_agent.notifier = mock_notifier
        mock_notifier.reset_mock()
        self.assertFalse(intraday_agent._handle_telegram_command("random unknown text"))
        mock_notifier.send_unrecognized_command_error.assert_called_once_with("random unknown text")

    def test_local_http_callback_captures_redirect_automatically(self):
        """Verifies get_kite_client captures request_token automatically from local browser redirect."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            free_port = sock.getsockname()[1]

        mock_kite = MagicMock()
        mock_kite.login_url.return_value = "https://kite.zerodha.com/connect/login?api_key=dummy"
        mock_kite.generate_session.return_value = {
            "access_token": "tok_cb_555",
            "user_name": "Browser User",
            "user_id": "BU5555",
        }
        fake_kite_mod = types.ModuleType("kiteconnect")
        fake_kite_mod.KiteConnect = MagicMock(return_value=mock_kite)  # type: ignore[attr-defined]
        fake_exc_mod = types.ModuleType("kiteconnect.exceptions")
        fake_exc_mod.TokenException = _FakeTokenException  # type: ignore[attr-defined]

        mock_notifier = MagicMock()
        mock_notifier.is_configured = False
        captured_responses: list[bytes] = []

        class _FakeSocket:
            def __init__(self, raw_request: bytes) -> None:
                self._r = io.BytesIO(raw_request)
                self._w = io.BytesIO()

            def makefile(self, mode: str, *_args, **_kwargs):
                return self._r if "r" in mode else self._w

            def sendall(self, data: bytes) -> None:
                self._w.write(data)

            def close(self) -> None:
                captured_responses.append(self._w.getvalue())

        orig_start = auth._start_local_callback_server
        started_servers: list[object] = []

        def _capture_start(result_box, stop_event):
            pair = orig_start(result_box, stop_event)
            if pair is not None:
                started_servers.append(pair[0])
            return pair

        def _fake_browser_open(_url: str) -> bool:
            srv = started_servers[0]
            fake_req = _FakeSocket(
                b"GET /?action=login&type=login&status=success&request_token=cb_tok_555 HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n\r\n"
            )
            srv.RequestHandlerClass(fake_req, ("127.0.0.1", 54321), srv)  # type: ignore[attr-defined]
            fake_req.close()
            return True

        with tempfile.TemporaryDirectory() as td:
            tok_path = Path(td) / "access_token.txt"
            with (
                patch.dict(
                    sys.modules,
                    {"kiteconnect": fake_kite_mod, "kiteconnect.exceptions": fake_exc_mod},
                ),
                patch.object(config, "API_KEY", "dummy_key"),
                patch.object(config, "API_SECRET", "dummy_secret"),
                patch.object(config, "REDIRECT_URL", f"http://127.0.0.1:{free_port}"),
                patch.object(config, "TOKEN_FILE_PATH", tok_path),
                patch.object(config, "TELEGRAM_LOGIN_TIMEOUT_SEC", 5),
                patch("src.common.auth.get_kite_client", _real_get_kite_client),
                patch("src.common.auth._cached_kite_client", None),
                patch("src.common.auth._start_local_callback_server", side_effect=_capture_start),
                patch("src.common.auth.get_telegram_notifier", return_value=mock_notifier),
                patch("src.common.auth.webbrowser.open", side_effect=_fake_browser_open),
                patch("builtins.input", side_effect=EOFError),
            ):
                client = auth.get_kite_client()
                self.assertIs(client, mock_kite)
                self.assertEqual(tok_path.read_text(encoding="utf-8"), "tok_cb_555")
                mock_kite.generate_session.assert_called_once_with(
                    "cb_tok_555", api_secret="dummy_secret"
                )
                self.assertTrue(captured_responses)
                self.assertIn(b"Zerodha Login Successful", captured_responses[0])

    def test_local_http_callback_falls_back_gracefully_when_port_in_use(self):
        """Verifies port bind conflict falls back to terminal/Telegram without raising."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied_port = occupied.getsockname()[1]

            with patch.object(config, "REDIRECT_URL", f"http://127.0.0.1:{occupied_port}"):
                stop_ev = threading.Event()
                result_box: dict[str, object] = {}
                cb = auth._start_local_callback_server(result_box, stop_ev)
                self.assertIsNone(cb)

    def test_callback_bind_port_supports_https_redirect_url_and_controller_poll(self):
        """Verifies CALLBACK_BIND_PORT binds 127.0.0.1 even for https:// REDIRECT_URL and completes via poll_callback."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            free_port = sock.getsockname()[1]

        mock_kite = MagicMock()
        mock_kite.login_url.return_value = "https://kite.zerodha.com/connect/login?api_key=dummy"
        mock_kite.generate_session.return_value = {
            "access_token": "tok_ts_serve_8765",
            "user_name": "Tailscale User",
            "user_id": "TS8765",
        }
        fake_kite_mod = types.ModuleType("kiteconnect")
        fake_kite_mod.KiteConnect = MagicMock(return_value=mock_kite)  # type: ignore[attr-defined]
        fake_exc_mod = types.ModuleType("kiteconnect.exceptions")
        fake_exc_mod.TokenException = _FakeTokenException  # type: ignore[attr-defined]

        from src.common.alerts.telegram_notifier import TelegramNotifier

        mock_notifier = MagicMock()
        mock_notifier.is_configured = True
        mock_notifier.send_login_prompt.return_value = True
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        received_clients: list[object] = []
        ctrl = TelegramAuthController(
            mode="LIVE",
            on_authenticated=lambda c: received_clients.append(c),
        )

        class _FakeSocket:
            def __init__(self, raw_request: bytes) -> None:
                self._r = io.BytesIO(raw_request)
                self._w = io.BytesIO()

            def makefile(self, mode: str, *_args, **_kwargs):
                return self._r if "r" in mode else self._w

            def sendall(self, data: bytes) -> None:
                self._w.write(data)

            def close(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as td:
            tok_path = Path(td) / "access_token.txt"
            with (
                patch.dict(
                    sys.modules,
                    {"kiteconnect": fake_kite_mod, "kiteconnect.exceptions": fake_exc_mod},
                ),
                patch.object(config, "API_KEY", "dummy_key"),
                patch.object(config, "API_SECRET", "dummy_secret"),
                patch.object(config, "REDIRECT_URL", "https://zerodha-agent.tailnet.ts.net"),
                patch.object(config, "CALLBACK_BIND_HOST", "127.0.0.1"),
                patch.object(config, "CALLBACK_BIND_PORT", free_port),
                patch.object(config, "TOKEN_FILE_PATH", tok_path),
                patch.object(config, "TELEGRAM_LOGIN_ENABLED", True),
                patch("src.common.auth._cached_kite_client", None),
            ):
                self.assertEqual(auth._resolve_callback_bind_target(), ("127.0.0.1", free_port))
                ctrl.handle_token_exception(
                    mock_notifier,
                    detail="Expired",
                    now_ist=datetime(2026, 12, 30, 10, 0, tzinfo=auth.IST),
                )
                self.assertTrue(ctrl.awaiting_auth)
                self.assertIsNotNone(ctrl._cb_pair)
                srv = ctrl._cb_pair[0]  # type: ignore[index]
                fake_req = _FakeSocket(
                    b"GET /?action=login&status=success&request_token=ts_tok_8765 HTTP/1.1\r\n"
                    b"Host: zerodha-agent.tailnet.ts.net\r\n\r\n"
                )
                srv.RequestHandlerClass(fake_req, ("127.0.0.1", 55555), srv)  # type: ignore[attr-defined]
                self.assertTrue(ctrl.poll_callback(mock_notifier))
                self.assertFalse(ctrl.awaiting_auth)
                self.assertIsNone(ctrl._cb_pair)
                self.assertEqual(tok_path.read_text(encoding="utf-8"), "tok_ts_serve_8765")
                self.assertEqual(received_clients, [mock_kite])
                mock_notifier.send_login_success.assert_called_once_with("Tailscale User", "TS8765")
