"""
Unit tests for persistent /kill & /resume halt, live /portfolio, and /log [n]
Telegram remote commands across SwingTradingEngine and TradingAgent.
"""

from datetime import datetime
from unittest.mock import MagicMock, patch

import pytz

from src.common import agent_logger, config
from src.common.alerts import remote_commands
from src.common.alerts.telegram_notifier import TelegramNotifier
from tests._isolation import IsolatedTestCase

IST = pytz.timezone("Asia/Kolkata")


class _FakeTokenError(Exception):
    pass


class TestRemoteCommands(IsolatedTestCase):
    """Verify persistent /kill, live /portfolio, and /log commands."""

    def test_swing_kill_persists_across_restarts_and_resume_restores(self) -> None:
        from src.swing.swing_engine import SwingTradingEngine

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        engine1 = SwingTradingEngine(mode="PAPER", kite_client=MagicMock())
        # Trigger /kill on first instance
        should_exit = engine1._handle_telegram_command("/kill", mock_notifier)
        self.assertFalse(should_exit)
        self.assertTrue(engine1.kill_switch_triggered)

        halted, _ = remote_commands.is_trading_halted("PAPER")
        self.assertTrue(halted)

        # Simulate systemd restart by instantiating a brand new SwingTradingEngine
        engine2 = SwingTradingEngine(mode="PAPER", kite_client=MagicMock())
        self.assertTrue(engine2.kill_switch_triggered)
        res = engine2.run_cycle(ignore_hours=True)
        self.assertEqual(res.get("status"), "halted")

        # Simulate /resume
        engine2._handle_telegram_command("/resume", mock_notifier)
        self.assertFalse(engine2.kill_switch_triggered)
        halted_after, _ = remote_commands.is_trading_halted("PAPER")
        self.assertFalse(halted_after)

    def test_swing_loop_stays_paused_after_kill_without_exiting(self) -> None:
        from src.swing.swing_engine import SwingTradingEngine

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command
        # Cycle 1 sends /kill during inter-cycle poll; Cycle 2+ stays paused without running run_cycle
        mock_notifier.poll_commands.side_effect = [["/kill"], ["/log 0"], []]

        with (
            patch("src.swing.swing_engine.get_telegram_notifier", return_value=mock_notifier),
            patch("src.swing.swing_engine.send_telegram_alert"),
            patch("src.swing.swing_engine.install_crash_and_signal_handlers"),
            patch("src.swing.swing_engine.log_event"),
            patch("src.swing.swing_engine.time.sleep", return_value=None),
        ):
            engine = SwingTradingEngine(mode="TEST", kite_client=MagicMock())
            engine.run_cycle = MagicMock(return_value={"status": "ok"})
            engine.run_continuous_loop(poll_interval_seconds=2, ignore_hours=True, max_cycles=3)

        # Only cycle 1 ran before /kill halted subsequent cycles cleanly
        self.assertEqual(engine.run_cycle.call_count, 1)
        self.assertTrue(engine.kill_switch_triggered)
        sent_texts = [c.args[0] for c in mock_notifier.send_message.call_args_list if c.args]
        self.assertTrue(any("TRADING HALTED" in t for t in sent_texts))
        self.assertTrue(any("AGENT LOG" in t for t in sent_texts))

    def test_intraday_kill_persists_across_restart_and_blocks_resume_on_daily_loss(self) -> None:
        from src.intraday.agent import TradingAgent

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        agent1 = TradingAgent(mode="TEST", strategy_name="Consensus")
        agent1.notifier = mock_notifier
        self.assertTrue(agent1._handle_telegram_command("/kill"))

        # Restarted instance picks up persistent halt lock
        agent2 = TradingAgent(mode="TEST", strategy_name="Consensus")
        agent2.notifier = mock_notifier
        self.assertTrue(agent2.order_manager.risk_manager.kill_switch_triggered)

        # /resume clears /kill halt
        agent2._handle_telegram_command("/resume")
        self.assertFalse(agent2.order_manager.risk_manager.kill_switch_triggered)
        self.assertFalse(remote_commands.is_trading_halted("TEST")[0])

        # Daily loss lock should NOT be cleared by /resume
        agent2.order_manager.risk_manager.kill_switch_triggered = True
        agent2.order_manager.risk_manager.kill_reason = "Daily MTM Loss Limit Breached"
        agent2._handle_telegram_command("/resume")
        self.assertTrue(agent2.order_manager.risk_manager.kill_switch_triggered)

    def test_portfolio_command_sends_live_zerodha_feed_even_in_paper_mode(self) -> None:
        from src.swing.swing_engine import SwingTradingEngine

        mock_kite = MagicMock()
        mock_kite.profile.return_value = {"user_name": "Saurabh Kumar", "user_id": "LA3208"}
        mock_kite.margins.return_value = {
            "available": {"live_balance": 25000.5},
            "net": 26500.0,
        }
        mock_kite.holdings.return_value = [
            {
                "tradingsymbol": "INFY",
                "quantity": 10,
                "t1_quantity": 2,
                "average_price": 1500.0,
                "last_price": 1600.0,
                "pnl": 1200.0,
                "day_change_percentage": 1.25,
            }
        ]
        mock_kite.positions.return_value = {
            "net": [
                {
                    "tradingsymbol": "TCS",
                    "product": "MIS",
                    "quantity": 3,
                    "last_price": 4100.0,
                    "pnl": 450.0,
                }
            ]
        }

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        # Mode is PAPER, yet /portfolio queries live Zerodha Kite account
        engine = SwingTradingEngine(mode="PAPER", kite_client=mock_kite)
        engine._handle_telegram_command("/portfolio", mock_notifier)

        mock_kite.profile.assert_called_once()
        mock_kite.margins.assert_called_once_with(segment="equity")
        mock_kite.holdings.assert_called_once()
        mock_kite.positions.assert_called_once()

        sent_html = mock_notifier.send_message.call_args.args[0]
        self.assertIn("LIVE ZERODHA ACCOUNT PORTFOLIO", sent_html)
        self.assertIn("Saurabh Kumar (LA3208)", sent_html)
        self.assertIn("INFY", sent_html)
        self.assertIn("TCS", sent_html)
        self.assertIn("25,000.50", sent_html)

    def test_portfolio_handles_missing_session_and_token_exception(self) -> None:
        from src.swing.swing_engine import SwingTradingEngine

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        with (
            patch("src.common.auth._cached_kite_client", None),
            patch.object(config, "TOKEN_FILE_PATH", agent_logger.LOGS_DIR / "missing_tok.txt"),
        ):
            engine = SwingTradingEngine(mode="PAPER", kite_client=None)
            engine.order_mgr.kite = None
            engine._handle_telegram_command("/portfolio", mock_notifier)

        sent_html = mock_notifier.send_message.call_args.args[0]
        self.assertIn("/login", sent_html)

        # TokenException routes to auth_controller.handle_token_exception
        expired_kite = MagicMock()
        expired_kite.profile.side_effect = _FakeTokenError("Token expired")
        engine.order_mgr.kite = expired_kite
        with (
            patch(
                "src.common.alerts.remote_commands.is_token_exception",
                side_effect=lambda e: isinstance(e, _FakeTokenError),
            ),
            patch.object(engine.auth_controller, "handle_token_exception") as tok_handler,
        ):
            engine._handle_telegram_command("/portfolio", mock_notifier)
        tok_handler.assert_called_once()

    def test_log_command_zero_and_count_and_redaction(self) -> None:
        from src.swing.swing_engine import SwingTradingEngine

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command
        engine = SwingTradingEngine(mode="TEST", kite_client=MagicMock())

        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        log_path = agent_logger.LOGS_DIR / f"agent_{today_str}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"2026-12-08T10:{i:02d}:00+05:30 INFO LINE_{i}" for i in range(1, 16)]
        lines[-1] += " request_token=secret123 <tag>"
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # `/log 0` returns last 10 lines (LINE_6 .. LINE_15), with secrets redacted & HTML escaped
        engine._handle_telegram_command("/log 0", mock_notifier)
        msg_zero = mock_notifier.send_message.call_args.args[0]
        self.assertIn("Last 10 lines", msg_zero)
        self.assertNotIn("LINE_5\n", msg_zero)
        self.assertIn("LINE_6", msg_zero)
        self.assertIn("LINE_15", msg_zero)
        self.assertNotIn("secret123", msg_zero)
        self.assertIn("request_token=[REDACTED]", msg_zero)
        self.assertIn("&lt;tag&gt;", msg_zero)

        # `/log 3` returns last 3 lines
        mock_notifier.reset_mock()
        engine._handle_telegram_command("/log 3", mock_notifier)
        msg_three = mock_notifier.send_message.call_args.args[0]
        self.assertIn("Last 3 lines", msg_three)
        self.assertNotIn("LINE_12", msg_three)
        self.assertIn("LINE_13", msg_three)

        # `/log invalid` triggers unrecognized command error
        mock_notifier.reset_mock()
        engine._handle_telegram_command("/log invalid", mock_notifier)
        mock_notifier.send_unrecognized_command_error.assert_called_once_with("/log invalid")

    def test_help_command_and_tailscale_login_prompt(self) -> None:
        from src.swing.swing_engine import SwingTradingEngine

        notifier = TelegramNotifier()
        notifier.enabled = True
        notifier.bot_token = "tok123"
        notifier.chat_id = "999"

        sent: list[str] = []
        with patch.object(notifier, "send_message", side_effect=lambda m: sent.append(m) or True):
            engine = SwingTradingEngine(mode="TEST", kite_client=MagicMock())
            self.assertFalse(engine._handle_telegram_command("/help@MyBot", notifier))
            with patch.object(config, "REDIRECT_URL", "https://zerodha-agent.tail3a57d0.ts.net"):
                notifier.send_login_prompt("https://kite.zerodha.com/connect/login?api_key=abc")

        self.assertEqual(len(sent), 2)
        help_msg, login_msg = sent
        for cmd in (
            "/status",
            "/portfolio",
            "/log",
            "/login",
            "/logincli",
            "/clicancel",
            "/kill",
            "/resume",
            "/help",
        ):
            self.assertIn(cmd, help_msg)
        self.assertIn("Tailscale VPN is On", login_msg)
        self.assertIn("https://zerodha-agent.tail3a57d0.ts.net", login_msg)
        self.assertIn("/login &lt;paste_redirect_url_or_token&gt;", login_msg)

    def test_capacity_command_queries_live_oci_and_formats_reply(self) -> None:
        from types import SimpleNamespace

        from src.intraday.agent import TradingAgent
        from src.swing.swing_engine import SwingTradingEngine

        mock_monitor = MagicMock()
        mock_monitor.run_capacity_check.return_value = SimpleNamespace(
            region="ap-mumbai-1",
            results=[
                SimpleNamespace(
                    availability_domain="GnqI:AP-MUMBAI-1-AD-1",
                    shape="VM.Standard.A1.Flex",
                    ocpus=2.0,
                    memory_gb=12.0,
                    availability_status="OUT_OF_HOST_CAPACITY",
                    available_count=None,
                    is_available=False,
                    error=None,
                ),
                SimpleNamespace(
                    availability_domain="GnqI:AP-MUMBAI-1-AD-1",
                    shape="VM.Standard.A1.Flex",
                    ocpus=1.0,
                    memory_gb=6.0,
                    availability_status="AVAILABLE",
                    available_count=2,
                    is_available=True,
                    error=None,
                ),
                SimpleNamespace(
                    availability_domain="GnqI:AP-MUMBAI-1-AD-1",
                    shape="VM.Standard.E2.1.Micro",
                    ocpus=1.0,
                    memory_gb=1.0,
                    availability_status="AVAILABLE",
                    available_count=None,
                    is_available=True,
                    error=None,
                ),
            ],
        )

        mock_notifier = MagicMock()
        mock_notifier.parse_login_command.side_effect = TelegramNotifier.parse_login_command

        with patch(
            "src.common.alerts.remote_commands._load_capacity_monitor_module",
            return_value=mock_monitor,
        ):
            engine = SwingTradingEngine(mode="TEST", kite_client=MagicMock())
            self.assertFalse(engine._handle_telegram_command("/capacity", mock_notifier))
            msg_default = mock_notifier.send_message.call_args.args[0]
            self.assertIn("OCI LIVE CAPACITY CHECK", msg_default)
            self.assertIn("2c / 12 GB", msg_default)
            self.assertIn("1c / 6 GB", msg_default)
            self.assertIn("E2.1.Micro", msg_default)
            self.assertIn("AVAILABLE", msg_default)
            self.assertIn("terraform apply", msg_default)
            mock_monitor.run_capacity_check.assert_called_with(
                auth_mode="auto",
                availability_domains=None,
                shape="VM.Standard.A1.Flex",
                ocpus=None,
                memory_gb=None,
                dry_run=True,
            )

            mock_notifier.reset_mock()
            agent = TradingAgent(mode="TEST", strategy_name="Consensus")
            agent.notifier = mock_notifier
            self.assertFalse(agent._handle_telegram_command("/flex 4 24"))
            mock_monitor.run_capacity_check.assert_called_with(
                auth_mode="auto",
                availability_domains=None,
                shape="VM.Standard.A1.Flex",
                ocpus=4.0,
                memory_gb=24.0,
                dry_run=True,
            )

            # Invalid syntax delegates to unrecognized command error
            mock_notifier.reset_mock()
            self.assertFalse(engine._handle_telegram_command("/capacity invalid", mock_notifier))
            mock_notifier.send_unrecognized_command_error.assert_called_once_with(
                "/capacity invalid"
            )

    def test_swing_status_includes_open_position_pnl(self) -> None:
        from src.swing.swing_engine import SwingTradingEngine

        mock_kite = MagicMock()
        mock_kite.quote.return_value = {"NSE:TECHM": {"last_price": 947.80}}
        engine = SwingTradingEngine(mode="PAPER", kite_client=mock_kite)
        engine.portfolio_mgr.save_portfolio(
            {
                "TECHM": {
                    "quantity": 52,
                    "entry_price": 958.95,
                    "current_stop_loss": 881.28,
                    "initial_stop_loss": 901.40,
                }
            }
        )

        with (
            patch.object(config, "DATA_SOURCE", "zerodha"),
            patch("src.swing.swing_engine.send_telegram_alert") as alert_mock,
        ):
            engine.send_status_reply()

        alert_mock.assert_called_once()
        msg = alert_mock.call_args.args[0]
        self.assertIn("TECHM", msg)
        self.assertIn("CMP: ₹947.80", msg)
        self.assertIn("₹-579.80", msg)
        self.assertIn("Open Unrealized P&amp;L", msg)

    def test_intraday_status_includes_open_position_pnl_and_unavailable_fallback(self) -> None:
        from src.intraday.agent import TradingAgent

        mock_notifier = MagicMock()
        agent = TradingAgent(mode="TEST", strategy_name="Consensus")
        agent.notifier = mock_notifier
        agent.active_positions = {
            "INFY": {
                "quantity": 10,
                "entry_price": 1500.0,
                "stop_loss": 1475.0,
            }
        }
        agent.order_manager.get_quotes = MagicMock(
            return_value={"NSE:INFY": {"last_price": 1530.0}}
        )
        agent.send_status_reply()

        msg_live = mock_notifier.send_message.call_args.args[0]
        self.assertIn("INFY", msg_live)
        self.assertIn("CMP: ₹1,530.00", msg_live)
        self.assertIn("₹+300.00 (+2.00%)", msg_live)
        self.assertIn("Open Unrealized P&amp;L", msg_live)

        # Fallback when quote feed is unavailable
        mock_notifier.reset_mock()
        agent.order_manager.get_quotes = MagicMock(return_value={})
        agent.send_status_reply()
        msg_fallback = mock_notifier.send_message.call_args.args[0]
        self.assertIn("CMP unavailable", msg_fallback)
