import json
from pathlib import Path
import pandas as pd
from datetime import datetime

TRADES_FILE = Path(__file__).resolve().parent / "data" / "paper_trades.json"
POSITIONS_FILE = Path(__file__).resolve().parent / "data" / "active_positions_paper.json"
LEGACY_POSITIONS_FILE = Path(__file__).resolve().parent / "data" / "active_positions.json"

def generate_report():
    print("\n" + "=" * 70)
    print("📊 7-DAY PAPER TRADING PERFORMANCE REPORT")
    print("=" * 70)

    # 1. Active Open Positions
    active_positions = {}
    target_pos_file = POSITIONS_FILE if POSITIONS_FILE.exists() else LEGACY_POSITIONS_FILE
    if target_pos_file.exists():
        try:
            with open(target_pos_file, "r") as f:
                active_positions = json.load(f)
        except Exception:
            active_positions = {}

    # 2. Closed Trades
    trades = []
    if TRADES_FILE.exists():
        try:
            with open(TRADES_FILE, "r") as f:
                trades = json.load(f)
        except Exception:
            trades = []

    if not trades and not active_positions:
        print("\nNo paper trades recorded yet.")
        print("To start running the paper trading agent:")
        print("  python main.py --loop --interval-sec 60\n")
        print("=" * 70)
        return

    # Metrics computation
    total_trades = len(trades)
    winning_trades = [t for t in trades if t["pnl"] > 0]
    losing_trades = [t for t in trades if t["pnl"] <= 0]

    win_rate = (len(winning_trades) / total_trades * 100) if total_trades else 0.0
    total_net_pnl = sum(t.get("net_pnl", t["pnl"]) for t in trades)
    total_gross_pnl = sum(t.get("gross_pnl", t["pnl"]) for t in trades)
    total_charges = sum(t.get("charges", 0.0) for t in trades)

    gross_profit = sum(t.get("gross_pnl", t["pnl"]) for t in winning_trades)
    gross_loss = abs(sum(t.get("gross_pnl", t["pnl"]) for t in losing_trades))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit > 0 else 0.0)

    best_trade = max(trades, key=lambda x: x.get("net_pnl", x["pnl"])) if trades else None
    worst_trade = min(trades, key=lambda x: x.get("net_pnl", x["pnl"])) if trades else None

    # Summary Card
    print(f"Total Completed Trades : {total_trades}")
    print(f"Winning Trades         : {len(winning_trades)} ({win_rate:.1f}%)")
    print(f"Losing Trades          : {len(losing_trades)} ({100 - win_rate:.1f}%)")
    print(f"Profit Factor (Gross)  : {profit_factor:.2f}")
    print(f"Gross Realized P&L     : INR {total_gross_pnl:+,.2f}")
    print(f"Total Frictions/Taxes  : -INR {total_charges:,.2f} (STT + Brokerage + GST + Stamp)")
    print(f"Net Realized P&L       : INR {total_net_pnl:+,.2f}")
    if best_trade:
        best_pnl = best_trade.get("net_pnl", best_trade["pnl"])
        print(f"Best Trade             : {best_trade['symbol']} (+INR {best_pnl:,.2f} / {best_trade['return_pct']:+.2f}%)")
    if worst_trade:
        worst_pnl = worst_trade.get("net_pnl", worst_trade["pnl"])
        print(f"Worst Trade            : {worst_trade['symbol']} (INR {worst_pnl:,.2f} / {worst_trade['return_pct']:+.2f}%)")
    print("-" * 70)

    # 3. Daily P&L Breakdown
    if trades:
        print("\n📅 DAY-BY-DAY PERFORMANCE BREAKDOWN:")
        daily_summary = {}
        for t in trades:
            date_key = t["exit_time"].split()[0] if " " in t["exit_time"] else t["exit_time"].split("T")[0]
            daily_summary.setdefault(date_key, {"pnl": 0.0, "trades": 0, "wins": 0})
            daily_summary[date_key]["pnl"] += t["pnl"]
            daily_summary[date_key]["trades"] += 1
            if t["pnl"] > 0:
                daily_summary[date_key]["wins"] += 1

        print(f"{'Date':<14} | {'Trades':<8} | {'Win Rate':<10} | {'Day P&L (INR)':<15}")
        print("-" * 55)
        for date_str, stats in sorted(daily_summary.items()):
            day_wr = (stats["wins"] / stats["trades"] * 100) if stats["trades"] else 0.0
            print(f"{date_str:<14} | {stats['trades']:<8} | {day_wr:>6.1f}%    | {stats['pnl']:>+12,.2f}")
        print("-" * 55)

    # 4. Completed Trade Ledger Table
    if trades:
        print("\n📜 COMPLETED TRADES LEDGER:")
        df = pd.DataFrame(trades)
        cols_to_show = ["symbol", "quantity", "entry_price", "exit_price", "gross_pnl", "charges", "pnl", "return_pct", "exit_reason"]
        df_display = df[[c for c in cols_to_show if c in df.columns]].copy()
        df_display.rename(columns={
            "symbol": "Symbol",
            "quantity": "Qty",
            "entry_price": "Buy Price",
            "exit_price": "Sell Price",
            "gross_pnl": "Gross P&L",
            "charges": "Friction (₹)",
            "pnl": "Net P&L (₹)",
            "return_pct": "Return %",
            "exit_reason": "Exit Reason"
        }, inplace=True)
        print(df_display.to_string(index=False))

    # 5. Currently Active Positions
    if active_positions:
        print("\n" + "=" * 70)
        print(f"⏳ CURRENTLY OPEN POSITIONS ({len(active_positions)}):")
        for sym, pos in active_positions.items():
            print(f" • {sym:<12} | Qty: {pos['quantity']:<4} | Buy Price: ₹{pos['entry_price']:<8.2f} | SL: ₹{pos['stop_loss']:<8.2f} | Target: ₹{pos['target']:<8.2f}")
    else:
        print("\n⏳ Active Open Positions: None (all positions squared off).")

    print("=" * 70 + "\n")

if __name__ == "__main__":
    generate_report()
