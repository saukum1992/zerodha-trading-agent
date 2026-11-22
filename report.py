import json
from pathlib import Path

TRADES_FILE = Path(__file__).resolve().parent / "data" / "paper_trades.json"
POSITIONS_FILE = Path(__file__).resolve().parent / "data" / "active_positions_paper.json"
LEGACY_POSITIONS_FILE = Path(__file__).resolve().parent / "data" / "active_positions.json"


def generate_report():
    print("\n" + "=" * 80)
    print("📊 QUANTITATIVE EXPECTANCY & PERFORMANCE ANALYTICS REPORT")
    print("=" * 80)

    # 1. Active Open Positions
    active_positions = {}
    target_pos_file = POSITIONS_FILE if POSITIONS_FILE.exists() else LEGACY_POSITIONS_FILE
    if target_pos_file.exists():
        try:
            with open(target_pos_file) as f:
                active_positions = json.load(f)
        except Exception:
            active_positions = {}

    # 2. Closed Trades
    trades = []
    if TRADES_FILE.exists():
        try:
            with open(TRADES_FILE) as f:
                trades = json.load(f)
        except Exception:
            trades = []

    if not trades and not active_positions:
        print("\nNo paper trades recorded yet.")
        print("\n" + "!" * 80)
        print(
            "⚠️  STATISTICAL CONFIDENCE WARNING: Insufficient paper trade sample size (0 < 30 recommended)."
        )
        print(
            "   Live capital deployment must remain disabled until >= 30 closed trades are accumulated across live market sessions."
        )
        print("!" * 80)
        print("\nTo start running the paper trading agent:")
        print("  python trade.py live\n")
        print("=" * 80)
        return

    # Basic Counts & PnL
    total_trades = len(trades)
    winning_trades = [t for t in trades if t["pnl"] > 0]
    losing_trades = [t for t in trades if t["pnl"] <= 0]

    win_rate = (len(winning_trades) / total_trades * 100) if total_trades else 0.0
    loss_rate = 100.0 - win_rate

    total_net_pnl = sum(t.get("net_pnl", t["pnl"]) for t in trades)
    total_gross_pnl = sum(t.get("gross_pnl", t["pnl"]) for t in trades)
    total_charges = sum(t.get("charges", 0.0) for t in trades)

    gross_profit = sum(t.get("gross_pnl", t["pnl"]) for t in winning_trades)
    gross_loss = abs(sum(t.get("gross_pnl", t["pnl"]) for t in losing_trades))
    profit_factor = (
        (gross_profit / gross_loss)
        if gross_loss > 0
        else (gross_profit if gross_profit > 0 else 0.0)
    )

    # Expectancy in Rupees
    avg_win_inr = (
        (sum(t.get("net_pnl", t["pnl"]) for t in winning_trades) / len(winning_trades))
        if winning_trades
        else 0.0
    )
    avg_loss_inr = (
        (abs(sum(t.get("net_pnl", t["pnl"]) for t in losing_trades)) / len(losing_trades))
        if losing_trades
        else 0.0
    )
    expectancy_inr = (total_net_pnl / total_trades) if total_trades else 0.0
    payoff_ratio = (avg_win_inr / avg_loss_inr) if avg_loss_inr > 0 else 0.0

    # R-Multiple Analysis: R = Net PnL / Planned Risk
    r_multiples = []
    win_r_multiples = []
    loss_r_multiples = []

    for t in trades:
        planned_r = t.get("planned_risk")
        if not planned_r or planned_r <= 0:
            # Fallback estimation: 1.2% ATR or SL distance
            entry = t.get("entry_price", 100.0)
            qty = t.get("quantity", 1)
            planned_r = max(1.0, entry * 0.012 * qty)
        net = t.get("net_pnl", t["pnl"])
        r_val = net / planned_r
        t["calc_r"] = round(r_val, 2)
        r_multiples.append(r_val)
        if net > 0:
            win_r_multiples.append(r_val)
        else:
            loss_r_multiples.append(abs(r_val))

    avg_win_r = (sum(win_r_multiples) / len(win_r_multiples)) if win_r_multiples else 0.0
    avg_loss_r = (sum(loss_r_multiples) / len(loss_r_multiples)) if loss_r_multiples else 0.0
    expectancy_r = (sum(r_multiples) / total_trades) if total_trades else 0.0

    # Summary Dashboard
    print(f"Total Completed Trades : {total_trades}")
    print(
        f"Win Rate / Loss Rate   : {win_rate:.1f}% ({len(winning_trades)} wins) / {loss_rate:.1f}% ({len(losing_trades)} losses)"
    )
    print(f"Profit Factor (Gross)  : {profit_factor:.2f}")
    print(
        f"Payoff Ratio (Win/Loss): {payoff_ratio:.2f}x (Avg Win: ₹{avg_win_inr:,.2f} [{avg_win_r:+.2f}R] | Avg Loss: ₹{avg_loss_inr:,.2f} [{avg_loss_r:+.2f}R])"
    )
    print(
        f"Mathematical Expectancy: {expectancy_r:+.2f} R per trade (Avg Realized: ₹{expectancy_inr:+,.2f} per trade)"
    )
    print(f"Gross Realized P&L     : INR {total_gross_pnl:+,.2f}")
    print(f"Total Frictions/Taxes  : -INR {total_charges:,.2f} (STT + Brokerage + GST + Stamp)")
    print(f"Net Realized P&L       : INR {total_net_pnl:+,.2f}")
    print("-" * 80)

    if total_trades < 30:
        print("\n" + "!" * 80)
        print(
            f"⚠️  STATISTICAL CONFIDENCE WARNING: Insufficient paper trade sample size ({total_trades} < 30 recommended)."
        )
        print(
            "   Live capital deployment must remain disabled until >= 30 closed trades are accumulated across live market sessions."
        )
        print("!" * 80)

    if trades:
        # -------------------------------------------------------------
        # Slice 1: Expectancy by Symbol (Negative-Edge Pruning)
        # -------------------------------------------------------------
        print("\n🔍 SLICE 1: EXPECTANCY BY SYMBOL (Drop Negative-Edge Names):")
        sym_summary = {}
        for t in trades:
            s = t["symbol"]
            sym_summary.setdefault(s, {"trades": 0, "wins": 0, "net_pnl": 0.0, "r_sum": 0.0})
            sym_summary[s]["trades"] += 1
            sym_summary[s]["net_pnl"] += t.get("net_pnl", t["pnl"])
            sym_summary[s]["r_sum"] += t.get("calc_r", 0.0)
            if t.get("net_pnl", t["pnl"]) > 0:
                sym_summary[s]["wins"] += 1

        print(
            f"{'Symbol':<12} | {'Trades':<8} | {'Win Rate':<10} | {'Avg R':<9} | {'Net P&L (INR)':<15} | {'Edge Status':<12}"
        )
        print("-" * 75)
        for sym, st in sorted(sym_summary.items(), key=lambda x: x[1]["net_pnl"], reverse=True):
            s_wr = (st["wins"] / st["trades"] * 100) if st["trades"] else 0.0
            s_avg_r = (st["r_sum"] / st["trades"]) if st["trades"] else 0.0
            edge_tag = "Positive ✅" if st["net_pnl"] > 0 else "Negative ❌"
            print(
                f"{sym:<12} | {st['trades']:<8} | {s_wr:>6.1f}%    | {s_avg_r:>+6.2f}R  | {st['net_pnl']:>+12,.2f}  | {edge_tag:<12}"
            )
        print("-" * 75)

        # -------------------------------------------------------------
        # Slice 2: Expectancy by Conviction Score Bucket
        # -------------------------------------------------------------
        print("\n🎯 SLICE 2: EXPECTANCY BY CONVICTION SCORE BUCKET:")
        bucket_summary = {"70 - 75": [], "75 - 80": [], "80 - 85": [], "85+": []}
        for t in trades:
            sc = t.get("conviction_score", 70.0)
            if sc >= 85.0:
                bucket_summary["85+"].append(t)
            elif sc >= 80.0:
                bucket_summary["80 - 85"].append(t)
            elif sc >= 75.0:
                bucket_summary["75 - 80"].append(t)
            else:
                bucket_summary["70 - 75"].append(t)

        print(
            f"{'Score Bucket':<14} | {'Trades':<8} | {'Win Rate':<10} | {'Avg R':<9} | {'Net P&L (INR)':<15}"
        )
        print("-" * 65)
        for b_name, b_trades in bucket_summary.items():
            b_cnt = len(b_trades)
            if b_cnt == 0:
                print(f"{b_name:<14} | {0:<8} | {'N/A':<10} | {'N/A':<9} | {'₹0.00':<15}")
                continue
            b_wins = sum(1 for x in b_trades if x.get("net_pnl", x["pnl"]) > 0)
            b_wr = b_wins / b_cnt * 100
            b_pnl = sum(x.get("net_pnl", x["pnl"]) for x in b_trades)
            b_r = sum(x.get("calc_r", 0.0) for x in b_trades) / b_cnt
            print(
                f"{b_name:<14} | {b_cnt:<8} | {b_wr:>6.1f}%    | {b_r:>+6.2f}R  | {b_pnl:>+12,.2f}"
            )
        print("-" * 65)

        # -------------------------------------------------------------
        # Slice 3: Expectancy by Time of Day
        # -------------------------------------------------------------
        print("\n⏰ SLICE 3: PERFORMANCE BY INTRADAY TIME WINDOW:")
        session_summary = {
            "Morning (09:45-11:30)": [],
            "Afternoon (13:15-15:15)": [],
            "Other": [],
        }
        for t in trades:
            entry_t_str = t.get("entry_time", "")
            if " " in entry_t_str:
                hour = int(entry_t_str.split()[1].split(":")[0])
                minute = int(entry_t_str.split()[1].split(":")[1])
                t_val = hour * 60 + minute
                if 9 * 60 + 45 <= t_val <= 11 * 60 + 30:
                    session_summary["Morning (09:45-11:30)"].append(t)
                elif 13 * 60 + 15 <= t_val <= 15 * 60 + 15:
                    session_summary["Afternoon (13:15-15:15)"].append(t)
                else:
                    session_summary["Other"].append(t)

        print(
            f"{'Time Window':<26} | {'Trades':<8} | {'Win Rate':<10} | {'Avg R':<9} | {'Net P&L (INR)':<15}"
        )
        print("-" * 75)
        for s_name, s_trades in session_summary.items():
            s_cnt = len(s_trades)
            if s_cnt == 0:
                continue
            s_wins = sum(1 for x in s_trades if x.get("net_pnl", x["pnl"]) > 0)
            s_wr = s_wins / s_cnt * 100
            s_pnl = sum(x.get("net_pnl", x["pnl"]) for x in s_trades)
            s_r = sum(x.get("calc_r", 0.0) for x in s_trades) / s_cnt
            print(
                f"{s_name:<26} | {s_cnt:<8} | {s_wr:>6.1f}%    | {s_r:>+6.2f}R  | {s_pnl:>+12,.2f}"
            )
        print("-" * 75)

        # -------------------------------------------------------------
        # Slice 4: Breakdown by Exit Reason
        # -------------------------------------------------------------
        print("\n🚪 SLICE 4: BREAKDOWN BY EXIT MECHANISM:")
        exit_summary = {}
        for t in trades:
            reason = t.get("exit_reason", "Manual")
            clean_reason = reason.split("(")[0].strip()
            exit_summary.setdefault(clean_reason, {"trades": 0, "wins": 0, "net_pnl": 0.0})
            exit_summary[clean_reason]["trades"] += 1
            exit_summary[clean_reason]["net_pnl"] += t.get("net_pnl", t["pnl"])
            if t.get("net_pnl", t["pnl"]) > 0:
                exit_summary[clean_reason]["wins"] += 1

        print(f"{'Exit Mechanism':<24} | {'Trades':<8} | {'Win Rate':<10} | {'Net P&L (INR)':<15}")
        print("-" * 65)
        for r_name, r_stats in sorted(
            exit_summary.items(), key=lambda x: x[1]["net_pnl"], reverse=True
        ):
            r_wr = (r_stats["wins"] / r_stats["trades"] * 100) if r_stats["trades"] else 0.0
            print(
                f"{r_name:<24} | {r_stats['trades']:<8} | {r_wr:>6.1f}%    | {r_stats['net_pnl']:>+12,.2f}"
            )
        print("-" * 65)

    # Currently Active Positions
    if active_positions:
        print("\n" + "=" * 80)
        print(f"⏳ CURRENTLY OPEN POSITIONS ({len(active_positions)}):")
        for sym, pos in active_positions.items():
            planned_r = pos.get("planned_risk", 0.0)
            atr_v = pos.get("atr", 0.0)
            runner_tag = " [A+ Runner 🚀]" if pos.get("is_runner") else ""
            print(
                f" • {sym:<12} | Qty: {pos['quantity']:<4} | Buy: ₹{pos['entry_price']:<8.2f} | SL: ₹{pos['stop_loss']:<8.2f} | Target: ₹{pos['target']:<8.2f} | Risk: ₹{planned_r:<6.2f} (ATR: ₹{atr_v:.2f}){runner_tag}"
            )
    else:
        print("\n⏳ Active Open Positions: None (all positions squared off).")

    print("=" * 80 + "\n")


if __name__ == "__main__":
    generate_report()
