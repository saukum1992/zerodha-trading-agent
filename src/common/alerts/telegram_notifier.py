import html
import os
import re
import threading
import time
from datetime import datetime

import pytz
import requests

from src.common import config

IST = pytz.timezone("Asia/Kolkata")


class TelegramNotifier:
    """
    Lightweight Telegram notification service for trade alerts and RMS notifications.
    Uses Telegram Bot API with HTML formatting for guaranteed parsing stability.
    """

    def __init__(self):
        self.enabled = config.TELEGRAM_ENABLED
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self.is_configured = bool(
            self.enabled and self.bot_token and self.chat_id and self.chat_id != "ZeroTradeStockBot"
        )
        self.last_update_id = 0
        self.start_timestamp = time.time()
        if self.is_configured:
            self.flush_updates()

    def send_message(self, message: str) -> bool:
        """
        Sends an HTML-formatted message to the configured Telegram chat.
        Includes automatic plain-text retry fallback if HTML entities fail to parse.
        """
        if not self.is_configured:
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": message, "parse_mode": "HTML"}
        try:
            resp = requests.post(url, json=payload, timeout=8)
            if resp.status_code == 200:
                return True
            else:
                err_desc = resp.json().get("description", "Unknown error")
                # Auto-fallback: If HTML entity parsing fails, strip tags and send as plain text
                if "can't parse entities" in err_desc.lower():
                    plain_text = re.sub(r"<[^>]*>", "", message)
                    fallback_resp = requests.post(
                        url,
                        json={"chat_id": self.chat_id, "text": plain_text},
                        timeout=8,
                    )
                    if fallback_resp.status_code == 200:
                        return True

                print(f"[Telegram Alert Warning] API error ({resp.status_code}): {err_desc}")
                return False
        except Exception as e:
            print(f"[Telegram Alert Error] Failed to send notification: {e}")
            return False

    def alert_order_placed(
        self,
        mode: str,
        symbol: str,
        side: str,
        qty: int,
        price: float,
        sl: float,
        target: float,
        remaining_budget: float | None = None,
        available_balance: float | None = None,
    ):
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        order_cost = round(price * qty, 2)
        lines = [
            f"🔔 <b>[{mode.upper()} TRADE EXECUTED]</b>",
            f"• <b>Time</b>: <code>{now_str}</code>",
            f"• <b>Symbol</b>: <code>{symbol}</code>",
            f"• <b>Side</b>: <code>{side.upper()}</code>",
            f"• <b>Quantity</b>: <code>{qty}</code>",
            f"• <b>Price</b>: <code>₹{price:,.2f}</code>",
            f"• <b>Order Value</b>: <code>₹{order_cost:,.2f}</code>",
            f"• <b>Stop-Loss</b>: <code>₹{sl:,.2f}</code>",
            f"• <b>Target</b>: <code>₹{target:,.2f}</code>",
        ]
        if remaining_budget is not None:
            lines.append(f"• <b>Pending Daily Budget</b>: <code>₹{remaining_budget:,.2f}</code>")
        if available_balance is not None and mode.upper() == "LIVE":
            lines.append(
                f"• <b>Zerodha Account Balance</b>: <code>₹{available_balance:,.2f}</code>"
            )

        msg = "\n".join(lines)
        self.send_message(msg)

    def alert_trade_closed(
        self,
        mode: str,
        symbol: str,
        exit_reason: str,
        pnl: float,
        return_pct: float,
        exit_price: float,
        net_pnl: float | None = None,
        charges: float | None = None,
        remaining_budget: float | None = None,
    ):
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        display_pnl = net_pnl if net_pnl is not None else pnl
        emoji = "🎯" if display_pnl >= 0 else "🛑"
        safe_reason = html.escape(str(exit_reason))
        lines = [
            f"{emoji} <b>[{mode.upper()} POSITION CLOSED]</b>",
            f"• <b>Time</b>: <code>{now_str}</code>",
            f"• <b>Symbol</b>: <code>{symbol}</code>",
            f"• <b>Exit Price</b>: <code>₹{exit_price:,.2f}</code>",
            f"• <b>Reason</b>: {safe_reason}",
        ]
        if net_pnl is not None and charges is not None:
            lines.append(f"• <b>Gross P&L</b>: <code>INR {pnl:+,.2f}</code> ({return_pct:+,.2f}%)")
            lines.append(f"• <b>Taxes & Brokerage</b>: <code>-₹{charges:,.2f}</code>")
            lines.append(f"• <b>Net Realized P&L</b>: <b>INR {net_pnl:+,.2f}</b>")
        else:
            lines.append(f"• <b>P&L</b>: <b>INR {pnl:+,.2f}</b> ({return_pct:+,.2f}%)")

        if remaining_budget is not None:
            lines.append(f"• <b>Pending Daily Budget</b>: <code>₹{remaining_budget:,.2f}</code>")

        msg = "\n".join(lines)
        self.send_message(msg)

    def alert_trailing_sl(self, symbol: str, new_sl: float, peak_price: float):
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        msg = (
            f"📈 <b>[TRAILING STOP-LOSS UPDATED]</b>\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n"
            f"• <b>Symbol</b>: <code>{symbol}</code>\n"
            f"• <b>Peak Price</b>: <code>₹{peak_price:,.2f}</code>\n"
            f"• <b>New Trailed Stop-Loss</b>: <code>₹{new_sl:,.2f}</code>\n"
        )
        self.send_message(msg)

    def alert_kill_switch(self, loss_amount: float, limit: float):
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        msg = (
            f"🚨 <b>[RMS KILL-SWITCH ACTIVATED]</b>\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n"
            f"Daily loss cutoff hit: <b>INR {loss_amount:,.2f}</b> (Limit: ₹{limit:,.2f}).\n"
            f"All pending orders cancelled. Further buying blocked for the day."
        )
        self.send_message(msg)

    def check_diagnostics(self) -> dict:
        """
        Runs diagnostic check on Telegram Bot token and chat ID.
        """
        results = {
            "token_valid": False,
            "bot_username": None,
            "chat_valid": False,
            "detected_chats": [],
            "error": None,
        }
        if not self.bot_token:
            results["error"] = "TELEGRAM_BOT_TOKEN is not set in .env"
            return results

        try:
            # Check bot token
            me_resp = requests.get(
                f"https://api.telegram.org/bot{self.bot_token}/getMe", timeout=8
            ).json()
            if not me_resp.get("ok"):
                results["error"] = f"Invalid Bot Token: {me_resp.get('description')}"
                return results

            results["token_valid"] = True
            results["bot_username"] = me_resp.get("result", {}).get("username")

            # Check recent updates to find user chat IDs
            upd_resp = requests.get(
                f"https://api.telegram.org/bot{self.bot_token}/getUpdates", timeout=8
            ).json()
            if upd_resp.get("ok"):
                chats = []
                for upd in upd_resp.get("result", []):
                    msg = upd.get("message") or upd.get("channel_post")
                    if msg and "chat" in msg:
                        chat = msg["chat"]
                        c_id = chat.get("id")
                        c_user = chat.get("username") or chat.get("first_name", "User")
                        if c_id and (c_id, c_user) not in chats:
                            chats.append((c_id, c_user))
                results["detected_chats"] = chats

            # Check if current chat_id is valid by sending a probe (or checking format)
            if self.chat_id and self.chat_id != "ZeroTradeStockBot":
                probe_resp = requests.get(
                    f"https://api.telegram.org/bot{self.bot_token}/sendChatAction",
                    params={"chat_id": self.chat_id, "action": "typing"},
                    timeout=5,
                ).json()
                results["chat_valid"] = probe_resp.get("ok", False)

        except Exception as e:
            results["error"] = str(e)

        return results

    def flush_updates(self) -> None:
        """
        Acknowledges and clears stale pending updates from before this session started.
        Prevents old commands (e.g. /kill sent in a previous session) from triggering immediately.
        """
        if not self.is_configured:
            return
        try:
            url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
            resp = requests.get(url, params={"offset": -1, "timeout": 0}, timeout=5).json()
            if resp.get("ok"):
                results = resp.get("result", [])
                if results:
                    latest_id = results[-1].get("update_id", 0)
                    if latest_id:
                        self.last_update_id = latest_id
                        # Confirm acknowledgment to Telegram server
                        requests.get(
                            url,
                            params={"offset": latest_id + 1, "timeout": 0},
                            timeout=5,
                        )
        except Exception:
            pass

    def poll_commands(self) -> list:
        """
        Polls Telegram getUpdates for new incoming commands sent by the authorized user.
        STRICT SECURITY:
          1. Only messages from self.chat_id are accepted.
          2. Only messages sent AFTER this session started (start_timestamp) are accepted.
        """
        if not self.is_configured:
            return []

        commands = []
        try:
            params = {"timeout": 0}
            if self.last_update_id:
                params["offset"] = self.last_update_id + 1

            url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
            resp = requests.get(url, params=params, timeout=5).json()

            if resp.get("ok"):
                for upd in resp.get("result", []):
                    upd_id = upd.get("update_id", self.last_update_id)
                    self.last_update_id = max(self.last_update_id, upd_id)
                    msg = upd.get("message")
                    if msg:
                        sender_id = str(msg.get("chat", {}).get("id", ""))
                        msg_date = msg.get("date", 0)
                        # Authenticate sender and verify message was sent during the active session
                        if sender_id == str(self.chat_id) and msg_date >= (
                            self.start_timestamp - 5
                        ):
                            text = msg.get("text", "").strip()
                            if text:
                                msg_id = msg.get("message_id")
                                if isinstance(msg_id, int):
                                    if not hasattr(self, "_cmd_message_ids"):
                                        self._cmd_message_ids: dict[str, list[int]] = {}
                                    self._cmd_message_ids.setdefault(text, []).append(msg_id)
                                commands.append(text)
        except Exception:
            pass

        return commands

    def delete_message_for_command(self, cmd_text: str) -> bool:
        """
        Deletes the most recent Telegram message matching ``cmd_text`` so sensitive
        inputs (like ``/cli_pass`` or ``/otp``) do not linger in chat history.
        """
        id_map = getattr(self, "_cmd_message_ids", None)
        if not id_map or not self.is_configured:
            return False
        ids = id_map.get(cmd_text)
        if not ids:
            return False
        msg_id = ids.pop(0)
        if not ids:
            id_map.pop(cmd_text, None)
        return self.delete_message(msg_id)

    def delete_message(self, message_id: int) -> bool:
        """Calls Telegram Bot API ``deleteMessage`` for the configured chat."""
        if not self.is_configured or not message_id:
            return False
        try:
            url = f"https://api.telegram.org/bot{self.bot_token}/deleteMessage"
            resp = requests.post(
                url,
                json={"chat_id": self.chat_id, "message_id": int(message_id)},
                timeout=5,
            )
            return bool(resp.ok)
        except Exception:
            return False

    @staticmethod
    def parse_cli_login_command(
        text: str, active_cli_state: str = "idle"
    ) -> tuple[str | None, str]:
        """
        Parses Telegram commands (and bare follow-up replies when a ``kite-cli``
        login session is active) for interactive ``kite-cli`` login:
          - ``/logincli [user_id]`` (also accepts ``/login_cli``)
          - ``/cli_pass <password>`` (or bare password reply while ``awaiting_password``)
          - ``/cli_method <sms|totp|app_code|pin>`` (or bare method while ``awaiting_method``)
          - ``/otp <code>`` (or bare OTP code while ``awaiting_otp``)
          - ``/cli_cancel``

        Returns:
            ``(action, payload)`` where ``action`` is one of
            ``'start'``, ``'password'``, ``'method'``, ``'otp'``, ``'cancel'``, or ``None``.
        """
        clean = (text or "").strip()
        if not clean:
            return None, ""
        parts = clean.split(maxsplit=1)
        head = parts[0].lower()
        if "@" in head and head.startswith("/"):
            head = head.split("@", 1)[0]
        payload = parts[1].strip() if len(parts) > 1 else ""

        if head in ("/logincli", "/login_cli"):
            return "start", payload
        if head == "/cli_pass":
            return "password", payload
        if head == "/cli_method":
            return "method", payload
        if head == "/otp":
            return "otp", payload
        if head in ("/clicancel", "/cli_cancel"):
            return "cancel", ""

        # Accept bare non-command replies when kite-cli is actively waiting for input
        if not clean.startswith("/"):
            if active_cli_state == "awaiting_otp":
                return "otp", clean
            if active_cli_state == "awaiting_password":
                return "password", clean
            if active_cli_state == "awaiting_method":
                return "method", clean
            if active_cli_state == "awaiting_user_id":
                return "start", clean

        return None, ""

    def send_cli_login_prompt(self, reason: str = "Daily Kite CLI session expired") -> bool:
        """Sends a Telegram reminder prompting the user to refresh the ``kite-cli`` session."""
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        safe_reason = html.escape(reason)
        msg = (
            "📡 <b>[KITE CLI LOGIN REQUIRED]</b>\n"
            f"• <b>Reason</b>: {safe_reason}\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n\n"
            "Send <code>/logincli</code> to start login right here on Telegram, "
            "then just reply with the OTP code (no <code>/otp</code> prefix needed; auto-deleted)."
        )
        return self.send_message(msg)

    @staticmethod
    def parse_login_command(text: str, allow_bare_token: bool = False) -> tuple[bool, str]:
        """
        Strictly parses an incoming Telegram message to check if it is a Zerodha login
        command (/login, /reauth) or a standalone redirected OAuth URL.

        Unrecognized slash commands (e.g. /logon ...) always return (False, ""), even if
        they contain a URL or request_token= parameter.

        Returns:
            (is_login_cmd, payload) where payload is empty if user sent bare '/login'.
        """
        clean = (text or "").strip()
        if not clean:
            return False, ""

        parts = clean.split(maxsplit=1)
        head = parts[0].lower()
        # Strip optional Telegram group bot suffix e.g. /login@MyBot
        if "@" in head and head.startswith("/"):
            head = head.split("@", 1)[0]

        if head in ("/login", "/reauth", "login", "reauth"):
            payload = parts[1].strip() if len(parts) > 1 else ""
            return True, payload

        # Reject any other slash commands strictly (e.g. /logon <url>)
        if clean.startswith("/"):
            return False, ""

        # Accept standalone pasted redirect URLs (no surrounding prose/typos)
        if not any(ch.isspace() for ch in clean) and "request_token=" in clean:
            if clean.startswith(("http://", "https://", "request_token=")):
                return True, clean

        if (
            allow_bare_token
            and not any(ch.isspace() for ch in clean)
            and len(clean) >= 8
            and clean.replace("_", "").replace("-", "").isalnum()
        ):
            return True, clean

        return False, ""

    SUPPORTED_COMMANDS_HTML = (
        "<b>Supported Commands:</b>\n"
        "• <code>/status</code> — Strategy status, budget &amp; halt state\n"
        "• <code>/portfolio</code> — Live Zerodha holdings, margins &amp; positions\n"
        "• <code>/capacity [ocpus gb]</code> — Live OCI Flex VM host capacity check\n"
        "• <code>/log [n]</code> — Last <i>n</i> lines of running log (default/0 = 10, max 50)\n"
        "• <code>/login [url_or_token]</code> — Start/complete Zerodha Kite API login\n"
        "• <code>/logincli [user_id]</code> — Start <code>kite-cli</code> login (then just reply with OTP)\n"
        "• <code>/clicancel</code> — Cancel an active <code>kite-cli</code> login prompt\n"
        "• <code>/kill</code> (or <code>/stop</code>) — Halt all trading activities persistently\n"
        "• <code>/resume</code> — Resume trading after <code>/kill</code>\n"
        "• <code>/help</code> — Show this command reference"
    )

    def send_help_reply(self) -> bool:
        """Sends the full Telegram remote command reference to the user."""
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        msg = (
            f"🤖 <b>[ZERODHA AGENT COMMANDS]</b>\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n\n"
            f"{self.SUPPORTED_COMMANDS_HTML}"
        )
        return self.send_message(msg)

    def send_unrecognized_command_error(self, raw_command: str) -> bool:
        """
        Replies to Telegram when an unidentified command or message is received.
        Redacts any query token values before echoing the received text.
        """
        cleaned = re.sub(
            r"(?i)(request_token|access_token|api_key|api_secret|token|secret)=([^\s&\"']+)",
            r"\1=[REDACTED]",
            (raw_command or "").strip(),
        )
        preview = cleaned[:80] + ("..." if len(cleaned) > 80 else "")
        safe_preview = html.escape(preview)
        msg = (
            f"⚠️ <b>[UNRECOGNIZED COMMAND]</b>\n"
            f"• <b>Received</b>: <code>{safe_preview}</code>\n\n"
            f"{self.SUPPORTED_COMMANDS_HTML}"
        )
        return self.send_message(msg)

    def send_login_prompt(
        self,
        login_url: str,
        reason: str = "Zerodha authentication required",
        include_cli_login: bool = False,
        cli_reason: str = "Pre-market reminder: today's kite-cli market-data session is expired",
    ) -> bool:
        """
        Sends the Zerodha Kite OAuth login URL and current auto-capture/fallback steps.
        When ``include_cli_login=True``, appends the ``kite-cli`` login instructions in
        the same Telegram message so both morning reminders arrive as a single alert.
        """
        safe_reason = html.escape(str(reason))
        safe_url = html.escape(str(login_url), quote=True)
        redirect_url = str(getattr(config, "REDIRECT_URL", "http://127.0.0.1") or "").strip()
        safe_redirect = html.escape(redirect_url)
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        if ".ts.net" in redirect_url.lower() or redirect_url.lower().startswith("https://"):
            auto_hint = (
                f"1. Ensure <b>Tailscale VPN is On</b> on your phone/laptop.\n"
                f"2. Tap the login link above &amp; complete Zerodha 2FA.\n"
                f"3. Your browser will redirect to <code>{safe_redirect}</code> and "
                f"complete login automatically (zero copy-pasting)."
            )
        else:
            auto_hint = (
                f"1. Tap the login link above &amp; complete Zerodha 2FA.\n"
                f"2. If running locally, redirecting to <code>{safe_redirect}</code> "
                f"captures the session automatically."
            )
        msg = (
            f"🔐 <b>[ZERODHA LOGIN REQUIRED]</b>\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n"
            f"• <b>Reason</b>: {safe_reason}\n"
            f'• <b>Login Link</b>: <a href="{safe_url}">Tap here to open Zerodha Kite login</a>\n'
            f"• <b>URL</b>: <code>{safe_url}</code>\n\n"
            f"<b>Automatic Login (API):</b>\n"
            f"{auto_hint}\n\n"
            f"<b>Fallback (if auto-redirect didn't reach the VM):</b>\n"
            f"Copy the redirected URL containing <code>request_token=...</code> and reply:\n"
            f"<code>/login &lt;paste_redirect_url_or_token&gt;</code>\n"
            f"<i>(Or paste the redirected URL directly.)</i>"
        )
        if include_cli_login:
            safe_cli_reason = html.escape(str(cli_reason))
            msg += (
                "\n\n━━━━━━━━━━━━━━━━━━━━\n"
                "📡 <b>[KITE CLI LOGIN REQUIRED]</b>\n"
                f"• <b>Reason</b>: {safe_cli_reason}\n"
                "Send <code>/logincli</code> to start login right here on Telegram, "
                "then just reply with the OTP code (no <code>/otp</code> prefix needed; auto-deleted)."
            )
        return self.send_message(msg)

    def send_login_success(self, user_name: str, user_id: str) -> bool:
        """Sends confirmation to Telegram once a new Kite access token is activated."""
        now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        safe_name = html.escape(str(user_name or "User"))
        safe_id = html.escape(str(user_id or ""))
        account_label = f"{safe_name} ({safe_id})" if safe_id else safe_name
        msg = (
            f"✅ <b>[ZERODHA SESSION ACTIVE]</b>\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n"
            f"• <b>Account</b>: <code>{account_label}</code>\n"
            f"• <b>Status</b>: Access token generated and saved for today."
        )
        return self.send_message(msg)

    def send_login_error(self, error_msg: str) -> bool:
        """Sends an error notice to Telegram if a /login token exchange fails."""
        safe_err = html.escape(str(error_msg))
        msg = (
            f"❌ <b>[ZERODHA LOGIN FAILED]</b>\n"
            f"• <b>Detail</b>: <code>{safe_err}</code>\n"
            f"Please retry with a fresh login link using <code>/login</code>."
        )
        return self.send_message(msg)

    def wait_for_login_token(
        self,
        timeout_sec: int = 300,
        poll_interval_sec: float = 2.0,
        stop_event: threading.Event | None = None,
    ) -> str | None:
        """
        Polls Telegram for an incoming /login <url_or_token> or standalone redirected URL
        containing request_token= until timeout or stop_event is signaled.
        Replies with an error message if an unrecognized message/command is received.
        """
        if not self.is_configured:
            return None

        deadline = time.monotonic() + max(1, int(timeout_sec))
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                return None

            for cmd in self.poll_commands():
                clean_cmd = cmd.strip().lower()
                if clean_cmd in ("/cancel", "/abort", "cancel"):
                    return None
                is_login, payload = self.parse_login_command(cmd, allow_bare_token=True)
                if is_login and payload:
                    return payload
                if is_login and not payload:
                    self.send_login_error("Missing redirected URL or request_token after /login.")
                else:
                    self.send_unrecognized_command_error(cmd)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sleep_for = min(poll_interval_sec, remaining)
            if stop_event is not None:
                if stop_event.wait(sleep_for):
                    return None
            else:
                time.sleep(sleep_for)

        return None


_global_notifier: TelegramNotifier | None = None


def get_telegram_notifier() -> TelegramNotifier:
    """Returns singleton TelegramNotifier instance."""
    global _global_notifier
    if _global_notifier is None:
        _global_notifier = TelegramNotifier()
    return _global_notifier


def send_telegram_alert(message: str) -> bool:
    """Convenience function to dispatch a Telegram message."""
    return get_telegram_notifier().send_message(message)
