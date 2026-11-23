import html
import os
import re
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
                                commands.append(text)
        except Exception:
            pass

        return commands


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
