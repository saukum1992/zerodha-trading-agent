import os
import requests
from src import config

class TelegramNotifier:
    """
    Lightweight Telegram notification service for trade alerts and RMS notifications.
    Uses Telegram Bot API over standard HTTPS.
    """
    def __init__(self):
        self.enabled = config.TELEGRAM_ENABLED
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self.is_configured = bool(self.enabled and self.bot_token and self.chat_id)

    def send_message(self, message: str) -> bool:
        if not self.is_configured:
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": message,
            "parse_mode": "Markdown"
        }
        try:
            resp = requests.post(url, json=payload, timeout=5)
            return resp.status_code == 200
        except Exception as e:
            print(f"[Telegram Alert Error] Failed to send notification: {e}")
            return False

    def alert_order_placed(self, mode: str, symbol: str, side: str, qty: int, price: float, sl: float, target: float):
        msg = (
            f"🔔 *[{mode.upper()} TRADE EXECUTED]*\n"
            f"• *Symbol*: `{symbol}`\n"
            f"• *Side*: `{side.upper()}`\n"
            f"• *Quantity*: `{qty}`\n"
            f"• *Price*: `₹{price:,.2f}`\n"
            f"• *Stop-Loss*: `₹{sl:,.2f}` (-3.0%)\n"
            f"• *Target*: `₹{target:,.2f}` (+6.0%)\n"
        )
        self.send_message(msg)

    def alert_trade_closed(self, mode: str, symbol: str, exit_reason: str, pnl: float, return_pct: float, exit_price: float):
        emoji = "🎯" if pnl >= 0 else "🛑"
        msg = (
            f"{emoji} *[{mode.upper()} POSITION CLOSED]*\n"
            f"• *Symbol*: `{symbol}`\n"
            f"• *Exit Price*: `₹{exit_price:,.2f}`\n"
            f"• *Reason*: {exit_reason}\n"
            f"• *P&L*: *INR {pnl:+,.2f}* ({return_pct:+,.2f}%)\n"
        )
        self.send_message(msg)

    def alert_trailing_sl(self, symbol: str, new_sl: float, peak_price: float):
        msg = (
            f"📈 *[TRAILING STOP-LOSS UPDATED]*\n"
            f"• *Symbol*: `{symbol}`\n"
            f"• *Peak Price*: `₹{peak_price:,.2f}`\n"
            f"• *New Trailed Stop-Loss*: `₹{new_sl:,.2f}`\n"
        )
        self.send_message(msg)

    def alert_kill_switch(self, loss_amount: float, limit: float):
        msg = (
            f"🚨 *[RMS KILL-SWITCH ACTIVATED]*\n"
            f"Daily loss cutoff hit: *INR {loss_amount:,.2f}* (Limit: ₹{limit:,.2f}).\n"
            f"All pending orders cancelled. Further buying blocked for the day."
        )
        self.send_message(msg)
