"""
Zerodha Trading Agent — Account & Holdings Fetcher Utility.

Queries Zerodha Kite Connect to display user profile, available cash/margin balances,
equity demat holdings, and active intraday positions.
"""

from typing import Any

import pandas as pd

from src.common.auth import get_kite_client


def fetch_account_and_holdings():
    print("Connecting to Zerodha...")
    kite = get_kite_client()

    # 1. Profile
    profile: Any = kite.profile()
    print("\n" + "=" * 50)
    print(f"👤 USER: {profile.get('user_name')} ({profile.get('user_id')})")
    print(f"📧 Email: {profile.get('email')}")
    print("=" * 50)

    # 2. Margins
    margins: Any = kite.margins(segment="equity")
    available_cash = margins.get("available", {}).get("live_balance", 0.0)
    net_margin = margins.get("net", 0.0)
    print(f"💰 Available Cash : INR {available_cash:,.2f}")
    print(f"💼 Net Margin     : INR {net_margin:,.2f}")
    print("=" * 50)

    # 3. Stock Holdings (Portfolio)
    print("\n📦 FETCHING STOCK HOLDINGS...")
    holdings: Any = kite.holdings()

    if not holdings:
        print("No stock holdings found in your Demat account (holdings list is empty).")
    else:
        df_holdings = pd.DataFrame(holdings)
        # Select key columns to display
        display_cols = [
            "tradingsymbol",
            "exchange",
            "quantity",
            "average_price",
            "last_price",
            "pnl",
            "day_change_percentage",
        ]
        available_cols = [c for c in display_cols if c in df_holdings.columns]
        df_display = df_holdings[available_cols].copy()

        # Rename for clean output
        rename_map = {
            "tradingsymbol": "Symbol",
            "exchange": "Exchange",
            "quantity": "Qty",
            "average_price": "Avg Buy Price",
            "last_price": "LTP",
            "pnl": "Total P&L",
            "day_change_percentage": "Day Change %",
        }
        df_display.rename(columns=rename_map, inplace=True)

        # Calculate total portfolio value and P&L
        total_investment = (df_holdings["quantity"] * df_holdings["average_price"]).sum()
        current_value = (df_holdings["quantity"] * df_holdings["last_price"]).sum()
        total_pnl = df_holdings["pnl"].sum()

        print("\n" + df_display.to_string(index=False))
        print("-" * 50)
        print(f"Total Portfolio Cost   : INR {total_investment:,.2f}")
        print(f"Current Portfolio Value: INR {current_value:,.2f}")
        ret_pct = (
            ((float(total_pnl) / float(total_investment)) * 100)
            if float(total_investment) > 0
            else 0.0
        )
        print(f"Total Unrealized P&L   : INR {total_pnl:,.2f} ({ret_pct:.2f}%)")
        print("=" * 50)

    # 4. Intraday / Open Positions
    positions = kite.positions().get("net", [])
    if positions:
        print(f"\n📊 OPEN POSITIONS ({len(positions)}):")
        for pos in positions:
            print(f"- {pos['tradingsymbol']}: Qty {pos['quantity']}, PnL INR {pos['pnl']:,.2f}")
    else:
        print("\n📊 No active intraday/F&O positions today.")


if __name__ == "__main__":
    fetch_account_and_holdings()
