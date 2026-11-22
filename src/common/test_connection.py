"""
Zerodha Trading Agent — Connection Test Utility.

Validates API authentication, connection health, and account profile retrieval.
"""

from typing import Any

from src.common import config
from src.common.auth import get_kite_client


def test_zerodha_connection():
    print(f"Connecting to Zerodha in mode: [{config.TRADING_MODE}]...")

    try:
        kite = get_kite_client()

        # Fetch profile
        profile: Any = kite.profile()
        print("\n" + "=" * 40)
        print("ACCOUNT CONNECTED SUCCESSFULLY")
        print("=" * 40)
        print(f"User Name  : {profile.get('user_name')}")
        print(f"User ID    : {profile.get('user_id')}")
        print(f"Email      : {profile.get('email')}")
        print(f"Broker     : {profile.get('broker')}")

        # Fetch margins/funds
        margins: Any = kite.margins()
        equity_margin = margins.get("equity", {})
        available_cash = equity_margin.get("available", {}).get("live_balance", 0.0)
        net_cash = equity_margin.get("net", 0.0)

        print("\n" + "=" * 40)
        print("MARGINS / FUNDS SUMMARY")
        print("=" * 40)
        print(f"Available Cash : INR {available_cash:,.2f}")
        print(f"Net Margin     : INR {net_cash:,.2f}")
        print("=" * 40 + "\n")

        print("[Status] API connection is healthy and ready for agent development!")
        return True

    except Exception as e:
        print(f"\n[Error] Failed to connect: {e}")
        return False


if __name__ == "__main__":
    test_zerodha_connection()
