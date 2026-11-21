import os
import requests
from src import config

class TelegramNotifier:
    """
    Lightweight Telegram notification service for trade alerts and RMS notifications.
    Uses Telegram Bot API with HTML formatting for guaranteed parsing stability.
    """
    def __init__(self):
        self.enabled = config.TELEGRAM_ENABLED
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self.is_configured = bool(self.enabled and self.bot_token and self.chat_id and self.chat_id != "ZeroTradeStockBot")

    def send_message(self, message: str) -> bool:
        """
        Sends an HTML-formatted message to the configured Telegram chat.
        """
        if not self.is_configured:
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": message,
            "parse_mode": "HTML"
        }
        try:
            resp = requests.post(url, json=payload, timeout=8)
            if resp.status_code == 200:
                return True
            else:
                err_desc = resp.json().get("description", "Unknown error")
                print(f"[Telegram Alert Warning] API error ({resp.status_code}): {err_desc}")
                return False
        except Exception as e:
            print(f"[Telegram Alert Error] Failed to send notification: {e}")
            return False

    def alert_order_placed(self, mode: str, symbol: str, side: str, qty: int, price: float, sl: float, target: float):
        msg = (
            f"🔔 <b>[{mode.upper()} TRADE EXECUTED]</b>\n"
            f"• <b>Symbol</b>: <code>{symbol}</code>\n"
            f"• <b>Side</b>: <code>{side.upper()}</code>\n"
            f"• <b>Quantity</b>: <code>{qty}</code>\n"
            f"• <b>Price</b>: <code>₹{price:,.2f}</code>\n"
            f"• <b>Stop-Loss</b>: <code>₹{sl:,.2f}</code> (-3.0%)\n"
            f"• <b>Target</b>: <code>₹{target:,.2f}</code> (+6.0%)\n"
        )
        self.send_message(msg)

    def alert_trade_closed(self, mode: str, symbol: str, exit_reason: str, pnl: float, return_pct: float, exit_price: float):
        emoji = "🎯" if pnl >= 0 else "🛑"
        msg = (
            f"{emoji} <b>[{mode.upper()} POSITION CLOSED]</b>\n"
            f"• <b>Symbol</b>: <code>{symbol}</code>\n"
            f"• <b>Exit Price</b>: <code>₹{exit_price:,.2f}</code>\n"
            f"• <b>Reason</b>: {exit_reason}\n"
            f"• <b>P&L</b>: <b>INR {pnl:+,.2f}</b> ({return_pct:+,.2f}%)\n"
        )
        self.send_message(msg)

    def alert_trailing_sl(self, symbol: str, new_sl: float, peak_price: float):
        msg = (
            f"📈 <b>[TRAILING STOP-LOSS UPDATED]</b>\n"
            f"• <b>Symbol</b>: <code>{symbol}</code>\n"
            f"• <b>Peak Price</b>: <code>₹{peak_price:,.2f}</code>\n"
            f"• <b>New Trailed Stop-Loss</b>: <code>₹{new_sl:,.2f}</code>\n"
        )
        self.send_message(msg)

    def alert_kill_switch(self, loss_amount: float, limit: float):
        msg = (
            f"🚨 <b>[RMS KILL-SWITCH ACTIVATED]</b>\n"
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
            "error": None
        }
        if not self.bot_token:
            results["error"] = "TELEGRAM_BOT_TOKEN is not set in .env"
            return results

        try:
            # Check bot token
            me_resp = requests.get(f"https://api.telegram.org/bot{self.bot_token}/getMe", timeout=8).json()
            if not me_resp.get("ok"):
                results["error"] = f"Invalid Bot Token: {me_resp.get('description')}"
                return results

            results["token_valid"] = True
            results["bot_username"] = me_resp.get("result", {}).get("username")

            # Check recent updates to find user chat IDs
            upd_resp = requests.get(f"https://api.telegram.org/bot{self.bot_token}/getUpdates", timeout=8).json()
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
                    timeout=5
                ).json()
                results["chat_valid"] = probe_resp.get("ok", False)

        except Exception as e:
            results["error"] = str(e)

        return results

