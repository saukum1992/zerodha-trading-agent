"""
Unit tests for TelegramNotifier command polling & stale message replay protection:
1. Historical messages sent before session start are ignored.
2. Messages sent during the active session are processed.
3. flush_updates advances last_update_id to avoid re-reading past messages.
"""

import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from src.common.alerts.telegram_notifier import TelegramNotifier


class TestTelegramNotifier(unittest.TestCase):
    def setUp(self):
        self.mock_patcher = patch.dict(
            "os.environ",
            {"TELEGRAM_BOT_TOKEN": "mock_token", "TELEGRAM_CHAT_ID": "12345678"},
        )
        self.mock_patcher.start()

    def tearDown(self):
        self.mock_patcher.stop()

    def test_stale_messages_ignored_by_timestamp(self):
        """Verifies that an old /kill message from before bot startup is discarded."""
        with patch.object(TelegramNotifier, "flush_updates"):
            notifier = TelegramNotifier()
            notifier.enabled = True
            notifier.is_configured = True
            notifier.start_timestamp = 1000.0  # Bot started at t=1000

            # Telegram returns a /kill message sent at t=900 (100 seconds before start)
            stale_response = {
                "ok": True,
                "result": [
                    {
                        "update_id": 42,
                        "message": {
                            "chat": {"id": 12345678},
                            "text": "/kill",
                            "date": 900,  # Stale
                        },
                    }
                ],
            }

            mock_resp = MagicMock()
            mock_resp.json.return_value = stale_response

            with patch("requests.get", return_value=mock_resp):
                cmds = notifier.poll_commands()
                # Stale message must be rejected!
                self.assertEqual(cmds, [])
                # But update_id must be updated so it's acknowledged
                self.assertEqual(notifier.last_update_id, 42)

    def test_fresh_messages_processed(self):
        """Verifies that a /status or /kill message sent during the session is accepted."""
        with patch.object(TelegramNotifier, "flush_updates"):
            notifier = TelegramNotifier()
            notifier.enabled = True
            notifier.is_configured = True
            notifier.start_timestamp = 1000.0

            fresh_response = {
                "ok": True,
                "result": [
                    {
                        "update_id": 43,
                        "message": {
                            "chat": {"id": 12345678},
                            "text": "/status",
                            "date": 1005,  # Fresh
                        },
                    }
                ],
            }

            mock_resp = MagicMock()
            mock_resp.json.return_value = fresh_response

            with patch("requests.get", return_value=mock_resp):
                cmds = notifier.poll_commands()
                self.assertEqual(cmds, ["/status"])
                self.assertEqual(notifier.last_update_id, 43)

    def test_flush_updates_clears_queue(self):
        """Verifies flush_updates fetches offset -1 and advances last_update_id."""
        notifier = TelegramNotifier.__new__(TelegramNotifier)
        notifier.enabled = True
        notifier.bot_token = "mock_token"
        notifier.chat_id = "12345678"
        notifier.is_configured = True
        notifier.last_update_id = 0
        notifier.start_timestamp = time.time()

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "ok": True,
            "result": [{"update_id": 99, "message": {"text": "/kill", "date": 500}}],
        }

        with patch("requests.get", return_value=mock_resp) as mock_get:
            notifier.flush_updates()
            self.assertEqual(notifier.last_update_id, 99)
            # Should have called getUpdates with offset=-1 and then offset=100
            self.assertEqual(mock_get.call_count, 2)

    def test_parse_login_command_variants(self):
        """Verifies strict /login, /reauth, standalone redirect URL, and rejection of typos like /logon."""
        self.assertEqual(TelegramNotifier.parse_login_command("/login"), (True, ""))
        self.assertEqual(
            TelegramNotifier.parse_login_command(
                "/login http://127.0.0.1/?action=login&status=success&request_token=tokABC123"
            ),
            (True, "http://127.0.0.1/?action=login&status=success&request_token=tokABC123"),
        )
        self.assertEqual(
            TelegramNotifier.parse_login_command("/login@ZeroTradeBot reqXYZ99"),
            (True, "reqXYZ99"),
        )
        self.assertEqual(
            TelegramNotifier.parse_login_command("/reauth tok456"),
            (True, "tok456"),
        )
        self.assertEqual(
            TelegramNotifier.parse_login_command("http://127.0.0.1/?request_token=direct99"),
            (True, "http://127.0.0.1/?request_token=direct99"),
        )
        # Strict rejections: typo slash commands or prose containing request_token=
        self.assertEqual(
            TelegramNotifier.parse_login_command("/logon http://127.0.0.1/?request_token=typo99"),
            (False, ""),
        )
        self.assertEqual(
            TelegramNotifier.parse_login_command("oops request_token=typo99"),
            (False, ""),
        )
        self.assertEqual(TelegramNotifier.parse_login_command("abctoken12", False), (False, ""))
        self.assertEqual(
            TelegramNotifier.parse_login_command("abctoken12", True), (True, "abctoken12")
        )
        self.assertEqual(TelegramNotifier.parse_login_command("/status"), (False, ""))
        self.assertEqual(TelegramNotifier.parse_login_command("/kill"), (False, ""))

    def test_wait_for_login_token_accepts_reply_and_errors_on_unidentified(self):
        """Verifies wait_for_login_token replies with error on /logon or /status and exits on stop_event."""
        notifier = TelegramNotifier.__new__(TelegramNotifier)
        notifier.enabled = True
        notifier.bot_token = "mock_token"
        notifier.chat_id = "12345678"
        notifier.is_configured = True
        notifier.last_update_id = 0
        notifier.start_timestamp = time.time()

        with (
            patch.object(
                notifier,
                "poll_commands",
                side_effect=[
                    [],
                    ["/logon http://127.0.0.1/?request_token=secret_leak_check"],
                    ["/login"],
                    ["/login http://127.0.0.1/?request_token=tg_tok_1"],
                ],
            ),
            patch.object(notifier, "send_message", return_value=True) as mock_send,
            patch("time.sleep", return_value=None),
        ):
            tok = notifier.wait_for_login_token(timeout_sec=10, poll_interval_sec=0.01)
            self.assertEqual(tok, "http://127.0.0.1/?request_token=tg_tok_1")
            # 1st error for /logon (with token redacted), 2nd error for bare /login
            self.assertEqual(mock_send.call_count, 2)
            first_err = mock_send.call_args_list[0].args[0]
            self.assertIn("UNRECOGNIZED COMMAND", first_err)
            self.assertNotIn("secret_leak_check", first_err)
            self.assertIn("request_token=[REDACTED]", first_err)

        stop_ev = threading.Event()
        stop_ev.set()
        with patch.object(notifier, "poll_commands") as mock_poll:
            tok_stopped = notifier.wait_for_login_token(timeout_sec=10, stop_event=stop_ev)
            self.assertIsNone(tok_stopped)
            mock_poll.assert_not_called()

    def test_send_login_prompt_and_success_format(self):
        """Verifies login prompt and confirmation dispatch formatted HTML."""
        notifier = TelegramNotifier.__new__(TelegramNotifier)
        notifier.enabled = True
        notifier.bot_token = "mock_token"
        notifier.chat_id = "12345678"
        notifier.is_configured = True

        with patch.object(notifier, "send_message", return_value=True) as mock_send:
            ok1 = notifier.send_login_prompt(
                "https://kite.zerodha.com/connect/login?api_key=k&v=3",
                reason="Pre-market <check>",
            )
            ok2 = notifier.send_login_success("Jane Doe", "JD0001")
            self.assertTrue(ok1)
            self.assertTrue(ok2)
            self.assertIn("Pre-market &lt;check&gt;", mock_send.call_args_list[0].args[0])
            self.assertIn("/login", mock_send.call_args_list[0].args[0])
            self.assertIn("Jane Doe (JD0001)", mock_send.call_args_list[1].args[0])


if __name__ == "__main__":
    unittest.main()
