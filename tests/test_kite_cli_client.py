"""Unit tests for the Zerodha Kite CLI market data client and integrations."""

from __future__ import annotations

import json
import subprocess
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd

from src.common import kite_cli_client


class TestKiteCliClient(unittest.TestCase):
    def test_run_kite_cli_json_success(self) -> None:
        mock_proc = subprocess.CompletedProcess(
            args=["kite", "--json", "market", "quote", "NSE:INFY"],
            returncode=0,
            stdout=json.dumps({"NSE:INFY": {"last_price": 1088.7}}),
            stderr="",
        )
        with (
            patch.object(kite_cli_client, "resolve_kite_cli_binary", return_value="kite"),
            patch("src.common.kite_cli_client.subprocess.run", return_value=mock_proc),
        ):
            out = kite_cli_client.run_kite_cli_json(["market", "quote", "NSE:INFY"])
        self.assertEqual(out["NSE:INFY"]["last_price"], 1088.7)

    def test_run_kite_cli_json_session_expired_error(self) -> None:
        mock_proc = subprocess.CompletedProcess(
            args=["kite", "--json", "market", "quote", "NSE:INFY"],
            returncode=1,
            stdout=json.dumps(
                {
                    "ok": False,
                    "error": {
                        "type": "Error",
                        "message": "session expired; run `kite auth login`",
                    },
                }
            ),
            stderr="",
        )
        with (
            patch.object(kite_cli_client, "resolve_kite_cli_binary", return_value="kite"),
            patch("src.common.kite_cli_client.subprocess.run", return_value=mock_proc),
        ):
            with self.assertRaises(kite_cli_client.KiteCliError) as ctx:
                kite_cli_client.run_kite_cli_json(["market", "quote", "NSE:INFY"])
        self.assertTrue(ctx.exception.is_auth_error)
        self.assertFalse(ctx.exception.is_cloudflare_blocked)

    def test_run_kite_cli_json_retries_once_on_429(self) -> None:
        err_proc = subprocess.CompletedProcess(
            args=["kite"],
            returncode=1,
            stdout=json.dumps(
                {
                    "ok": False,
                    "error": {"type": "NetworkException", "message": "HTTP 429 Too Many Requests"},
                }
            ),
            stderr="",
        )
        ok_proc = subprocess.CompletedProcess(
            args=["kite"],
            returncode=0,
            stdout=json.dumps({"candles": []}),
            stderr="",
        )
        with (
            patch.object(kite_cli_client, "resolve_kite_cli_binary", return_value="kite"),
            patch(
                "src.common.kite_cli_client.subprocess.run", side_effect=[err_proc, ok_proc]
            ) as run_mock,
            patch("src.common.kite_cli_client.time.sleep") as sleep_mock,
        ):
            out = kite_cli_client.run_kite_cli_json(["historical", "candles"])
        self.assertEqual(out, {"candles": []})
        self.assertEqual(run_mock.call_count, 2)
        sleep_mock.assert_called_once()

    def test_fetch_quotes_augments_bare_symbols(self) -> None:
        raw = {"NSE:INFY": {"last_price": 1088.7, "volume": 1000}}
        with (
            patch.object(kite_cli_client, "_throttle_quote"),
            patch.object(kite_cli_client, "run_kite_cli_json", return_value=raw) as run_mock,
        ):
            quotes = kite_cli_client.fetch_quotes(["INFY", "NSE:INFY"])
        run_mock.assert_called_once_with(["market", "quote", "NSE:INFY"], timeout=20.0)
        self.assertEqual(quotes["NSE:INFY"]["last_price"], 1088.7)
        self.assertEqual(quotes["INFY"]["last_price"], 1088.7)

    def test_fetch_historical_candles_passes_token_and_interval(self) -> None:
        sample = {"candles": [["2026-12-28T00:00:00+0530", 1090, 1097.7, 1081.5, 1088.7, 3664495]]}
        with (
            patch.object(kite_cli_client, "_throttle_historical"),
            patch.object(kite_cli_client, "run_kite_cli_json", return_value=sample) as run_mock,
        ):
            candles = kite_cli_client.fetch_historical_candles(
                408065,
                "1d",
                datetime(2026, 12, 20, 9, 15, 0),
                datetime(2026, 12, 28, 15, 30, 0),
            )
        self.assertEqual(len(candles), 1)
        run_mock.assert_called_once_with(
            [
                "historical",
                "candles",
                "--instrument-token",
                "408065",
                "--interval",
                "day",
                "--from",
                "2026-12-20 09:15:00",
                "--to",
                "2026-12-28 15:30:00",
            ],
            timeout=20.0,
        )

    def test_data_loader_routes_kite_cli_candles(self) -> None:
        from src.common import data_loader

        fake_candles = [
            ["2026-12-21T00:00:00+0530", 1105.1, 1123.8, 1105.1, 1115.0, 4807164],
            ["2026-12-22T00:00:00+0530", 1123.0, 1132.9, 1099.4, 1118.1, 7179112],
            ["2026-12-23T00:00:00+0530", 1120.5, 1124.7, 1100.0, 1106.0, 4656985],
            ["2026-12-24T00:00:00+0530", 1105.8, 1109.5, 1079.0, 1083.5, 6044106],
            ["2026-12-28T00:00:00+0530", 1090.0, 1097.7, 1081.5, 1088.7, 3664495],
        ]
        with (
            patch.object(data_loader.config, "DATA_SOURCE", "kite_cli"),
            patch.object(data_loader, "get_instrument_token_map", return_value={"INFY": 408065}),
            patch.object(data_loader, "fetch_kite_cli_candles", return_value=fake_candles),
            patch.object(data_loader, "_atomic_write_csv"),
        ):
            df = data_loader.get_historical_candles(
                "INFY", period="1mo", interval="1d", include_partial_today=True
            )
        self.assertIsInstance(df, pd.DataFrame)
        self.assertEqual(len(df), 5)
        self.assertEqual(list(df.columns), ["Open", "High", "Low", "Close", "Volume"])
        self.assertAlmostEqual(float(df["Close"].iloc[-1]), 1088.7)

    def test_order_manager_routes_kite_cli_quotes(self) -> None:
        from src.common.order_manager import OrderManager

        om = OrderManager.__new__(OrderManager)
        om.kite = None
        expected = {"NSE:INFY": {"last_price": 1088.7}, "INFY": {"last_price": 1088.7}}
        with (
            patch("src.common.order_manager.config.DATA_SOURCE", "kite_cli"),
            patch("src.common.kite_cli_client.fetch_quotes", return_value=expected) as fq_mock,
        ):
            got = om.get_quotes(["INFY"])
        fq_mock.assert_called_once_with(["INFY"])
        self.assertEqual(got["INFY"]["last_price"], 1088.7)

    def test_is_kite_cli_session_valid_env_override(self) -> None:
        with patch.dict("os.environ", {"KITE_ACCESS_TOKEN": "tok123"}):
            self.assertTrue(kite_cli_client.is_kite_cli_session_valid())

    def test_is_kite_cli_session_valid_missing_file(self) -> None:
        with (
            patch.dict("os.environ", {"KITE_ACCESS_TOKEN": ""}, clear=False),
            patch.object(
                kite_cli_client,
                "get_kite_cli_config_path",
                return_value=Path("/nonexistent/kite.json"),
            ),
        ):
            self.assertFalse(kite_cli_client.is_kite_cli_session_valid())

    def test_data_loader_kite_cli_handles_missing_token_loudly(self) -> None:
        from src.common import data_loader

        with (
            patch.object(data_loader.config, "DATA_SOURCE", "kite_cli"),
            patch.object(data_loader, "get_instrument_token_map", return_value={}),
            patch.object(data_loader, "fetch_kite_cli_candles", MagicMock()),
        ):
            with self.assertRaises(ValueError):
                data_loader.get_historical_candles("NOSUCHSYMBOL", period="1mo", interval="1d")

    def test_parse_cli_login_commands(self) -> None:
        from src.common.alerts.telegram_notifier import TelegramNotifier

        self.assertEqual(TelegramNotifier.parse_cli_login_command("/logincli"), ("start", ""))
        self.assertEqual(TelegramNotifier.parse_cli_login_command("/login_cli"), ("start", ""))
        self.assertEqual(
            TelegramNotifier.parse_cli_login_command("/logincli@MyBot LA3208"), ("start", "LA3208")
        )
        self.assertEqual(
            TelegramNotifier.parse_cli_login_command("/cli_pass s3cr3t"), ("password", "s3cr3t")
        )
        self.assertEqual(
            TelegramNotifier.parse_cli_login_command("/cli_method totp"), ("method", "totp")
        )
        self.assertEqual(TelegramNotifier.parse_cli_login_command("/otp 123456"), ("otp", "123456"))
        self.assertEqual(
            TelegramNotifier.parse_cli_login_command("123456", active_cli_state="awaiting_otp"),
            ("otp", "123456"),
        )
        self.assertEqual(
            TelegramNotifier.parse_cli_login_command(
                "mypass", active_cli_state="awaiting_password"
            ),
            ("password", "mypass"),
        )
        self.assertEqual(TelegramNotifier.parse_cli_login_command("/clicancel"), ("cancel", ""))
        self.assertEqual(TelegramNotifier.parse_cli_login_command("/cli_cancel"), ("cancel", ""))
        self.assertEqual(TelegramNotifier.parse_cli_login_command("/status"), (None, ""))

    def test_pty_login_handle_chunk_auto_password_and_otp(self) -> None:
        login = kite_cli_client.KiteCliPtyLogin()
        login._auto_password = "stored_password"
        written: list[str] = []
        with patch.object(login, "_write_line", side_effect=lambda v: (written.append(v), True)[1]):
            login._handle_chunk("Password: ")
            self.assertEqual(written, ["stored_password"])
            login._handle_chunk("Sent an OTP by SMS and email.\nSMS / email OTP: ")
            self.assertEqual(login.state, "awaiting_otp")
            login._handle_chunk("✓ Logged in as Saurabh Kumar (LA3208)")
            self.assertEqual(login.state, "succeeded")
        msgs = login.pop_messages()
        self.assertTrue(any("6-digit code" in m for m in msgs))
        self.assertTrue(any("SUCCEEDED" in m for m in msgs))

    def test_premarket_reminder_sends_combined_api_and_cli_prompt(self) -> None:
        import pytz

        from src.common.auth import TelegramAuthController

        ist = pytz.timezone("Asia/Kolkata")
        now_805 = ist.localize(datetime(2026, 12, 28, 8, 5, 0))  # Monday 08:05 IST
        ctrl = TelegramAuthController(mode="PAPER")
        notifier = MagicMock()
        notifier.is_configured = True
        notifier.send_login_prompt.return_value = True
        notifier.send_cli_login_prompt.return_value = True

        with (
            patch("src.common.auth.config.PREMARKET_AUTH_REMINDER", True),
            patch("src.common.auth.config.TELEGRAM_LOGIN_ENABLED", True),
            patch("src.common.auth.config.PREMARKET_AUTH_REMINDER_TIME", "08:00"),
            patch("src.common.auth.config.DATA_SOURCE", "kite_cli"),
            patch("src.common.auth.is_token_valid", return_value=False),
            patch(
                "src.common.auth.get_login_url",
                return_value="https://kite.zerodha.com/connect/login",
            ),
            patch.object(ctrl, "_ensure_callback_listener"),
            patch("src.common.kite_cli_client.is_kite_cli_session_valid", return_value=False),
        ):
            sent = ctrl.check_premarket_reminder(notifier, now_ist=now_805)
        self.assertTrue(sent)
        notifier.send_login_prompt.assert_called_once()
        self.assertTrue(notifier.send_login_prompt.call_args.kwargs.get("include_cli_login"))
        notifier.send_cli_login_prompt.assert_not_called()

    def test_handle_cli_password_and_otp_deletes_telegram_message(self) -> None:
        from src.common.alerts.telegram_notifier import TelegramNotifier
        from src.common.auth import TelegramAuthController

        ctrl = TelegramAuthController(mode="PAPER")
        notifier = MagicMock()
        notifier.parse_cli_login_command.side_effect = TelegramNotifier.parse_cli_login_command
        ctrl._cli_login._state = "awaiting_otp"
        ctrl._cli_login._master_fd = 99
        ctrl._cli_login._proc = MagicMock()

        with (
            patch("src.common.auth.config.TELEGRAM_LOGIN_ENABLED", True),
            patch.object(ctrl._cli_login, "_write_line", return_value=True),
        ):
            handled = ctrl.handle_telegram_command("/otp 654321", notifier)
        self.assertTrue(handled)
        notifier.delete_message_for_command.assert_called_once_with("/otp 654321")

    def test_evaluate_quote_microstructure(self) -> None:
        # Healthy tight spread with UC headroom -> pass
        ok_quote = {
            "last_price": 1000.0,
            "upper_circuit_limit": 1100.0,
            "depth": {"buy": [{"price": 999.5}], "sell": [{"price": 1000.5}]},
        }
        ok, reason = kite_cli_client.evaluate_quote_microstructure(ok_quote)
        self.assertTrue(ok)
        self.assertEqual(reason, "ok")

        # Wide bid-ask spread (>0.5%) -> reject
        wide_quote = {
            "last_price": 1000.0,
            "upper_circuit_limit": 1100.0,
            "depth": {"buy": [{"price": 990.0}], "sell": [{"price": 1010.0}]},
        }
        ok, reason = kite_cli_client.evaluate_quote_microstructure(wide_quote)
        self.assertFalse(ok)
        self.assertIn("wide_spread", reason)

        # Near upper circuit -> reject
        uc_quote = {
            "last_price": 1096.0,
            "upper_circuit_limit": 1100.0,
            "depth": {"buy": [{"price": 1095.5}], "sell": [{"price": 1096.5}]},
        }
        ok, reason = kite_cli_client.evaluate_quote_microstructure(uc_quote)
        self.assertFalse(ok)
        self.assertIn("near_upper_circuit", reason)

        # Zero after-hours depth -> pass (no false veto)
        ah_quote = {
            "last_price": 1000.0,
            "upper_circuit_limit": 1100.0,
            "depth": {"buy": [{"price": 0.0}], "sell": [{"price": 0.0}]},
        }
        ok, _ = kite_cli_client.evaluate_quote_microstructure(ah_quote)
        self.assertTrue(ok)

    def test_fetch_order_charges_parses_response(self) -> None:
        sample = [
            {
                "charges": {
                    "total": 62.55,
                    "brokerage": 0.0,
                    "transaction_tax": 49.5,
                    "exchange_turnover_charge": 1.48,
                    "sebi_turnover_charge": 0.05,
                    "stamp_duty": 7.48,
                    "gst": {"total": 0.28},
                }
            }
        ]
        with patch.object(kite_cli_client, "run_kite_cli_json", return_value=sample):
            charges = kite_cli_client.fetch_order_charges("INFY", "BUY", 45, 1100.0)
        self.assertIsNotNone(charges)
        assert charges is not None
        self.assertAlmostEqual(charges["total"], 62.55)
        self.assertAlmostEqual(charges["stt"], 49.5)
        self.assertAlmostEqual(charges["stamp_duty"], 7.48)
        self.assertAlmostEqual(charges["gst"], 0.28)

    def test_fetch_options_chain_pcr_parses_live_schema(self) -> None:
        sample = {
            "underlying": "NIFTY",
            "expiry": "2027-01-05",
            "spot": 25256.35,
            "window_pcr": 0.88985376,
            "rows": [
                {"call": {"oi": 2083835.0}, "put": {"oi": 8526570.0}},
                {"call": {"oi": 675480.0}, "put": {"oi": 3998670.0}},
            ],
        }
        with patch.object(kite_cli_client, "run_kite_cli_json", return_value=sample) as run_mock:
            res = kite_cli_client.fetch_options_chain_pcr("NIFTY", strikes=10)
        run_mock.assert_called_once_with(
            ["options", "chain", "NIFTY", "--strikes", "10"], timeout=20.0
        )
        self.assertIsNotNone(res)
        assert res is not None
        self.assertAlmostEqual(res["window_pcr"], 0.89, places=3)
        self.assertEqual(res["expiry"], "2027-01-05")
        self.assertAlmostEqual(res["put_oi"], 12525240.0)


if __name__ == "__main__":
    unittest.main()
