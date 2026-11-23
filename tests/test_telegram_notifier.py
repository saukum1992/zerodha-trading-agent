"""
Unit tests for TelegramNotifier command polling & stale message replay protection:
1. Historical messages sent before session start are ignored.
2. Messages sent during the active session are processed.
3. flush_updates advances last_update_id to avoid re-reading past messages.
"""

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


if __name__ == "__main__":
    unittest.main()
