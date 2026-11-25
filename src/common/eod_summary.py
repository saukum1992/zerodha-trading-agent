"""
End-of-Day (EOD) Summary Generator (Read-Only)
==============================================
Reads logs/agent_YYYY-MM-DD.log, data/orders_paper.json, data/swing_portfolio_paper.json,
and cached historical closes to print and append a daily summary to logs/eod_YYYY-MM-DD.txt.
Never places orders or starts a login flow.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytz

from src.common import agent_logger

IST = pytz.timezone("Asia/Kolkata")
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DATA_DIR = ROOT_DIR / "data"

_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2})")
_REJ_RE = re.compile(r"REJECTION \| .*?\breason=([^\s]+)")


def _latest_cached_close(hist_dir: Path, symbol: str) -> float | None:
    safe = symbol.upper().strip().replace("&", "_AND_").replace("^", "").replace(" ", "_")
    for suffix in ("_1y_1d.csv", "_3y_1d.csv"):
        p = hist_dir / f"{safe}{suffix}"
        if p.exists():
            try:
                df = pd.read_csv(p, index_col=0)
                if not df.empty and "Close" in df.columns:
                    return float(df["Close"].iloc[-1])
            except Exception:
                pass
    return None


def generate_eod_summary(
    target_date: str | None = None,
    log_dir: Path | None = None,
    data_dir: Path | None = None,
) -> str:
    """Builds, appends to logs/eod_YYYY-MM-DD.txt, and returns the EOD summary text."""
    date_str = target_date or datetime.now(IST).strftime("%Y-%m-%d")
    l_dir = log_dir or agent_logger.LOGS_DIR
    d_dir = data_dir or DEFAULT_DATA_DIR

    log_file = l_dir / f"agent_{date_str}.log"
    scan_count = 0
    rejections: Counter[str] = Counter()
    heartbeats: list[str] = []

    if log_file.exists():
        for line in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if "SCAN_START |" in line:
                scan_count += 1
            m_rej = _REJ_RE.search(line)
            if m_rej:
                rejections[m_rej.group(1)] += 1
            if "HEARTBEAT |" in line:
                m_ts = _TS_RE.match(line)
                if m_ts:
                    heartbeats.append(m_ts.group(1))

    first_hb = heartbeats[0] if heartbeats else "N/A"
    last_hb = heartbeats[-1] if heartbeats else "N/A"
    full_session = False
    if len(heartbeats) >= 2:
        try:
            t_first = datetime.fromisoformat(first_hb).timetz()
            t_last = datetime.fromisoformat(last_hb).timetz()
            full_session = (t_first.hour, t_first.minute) <= (9, 20) and (
                t_last.hour,
                t_last.minute,
            ) >= (15, 25)
        except Exception:
            full_session = False

    orders_today: list[dict[str, Any]] = []
    orders_file = d_dir / "orders_paper.json"
    if orders_file.exists():
        try:
            raw_orders = json.loads(orders_file.read_text(encoding="utf-8"))
            if isinstance(raw_orders, list):
                for o in raw_orders:
                    ts_val = str(o.get("timestamp", ""))
                    if ts_val.startswith(date_str):
                        orders_today.append(o)
        except Exception:
            pass

    open_positions: dict[str, Any] = {}
    port_file = d_dir / "swing_portfolio_paper.json"
    if port_file.exists():
        try:
            raw_port = json.loads(port_file.read_text(encoding="utf-8"))
            if isinstance(raw_port, dict):
                open_positions = raw_port
        except Exception:
            pass

    lines = [
        f"=== EOD SUMMARY ({date_str}) [READ-ONLY | PAPER] ===",
        f"Scan cycles: {scan_count}",
        f"Heartbeats: count={len(heartbeats)} | first={first_hb} | last={last_hb} | full_session={full_session}",
        "Top rejection reasons:",
    ]
    if rejections:
        for reason, cnt in rejections.most_common(5):
            lines.append(f"  - {reason}: {cnt}")
    else:
        lines.append("  - None")

    lines.append(f"Paper orders placed today ({len(orders_today)}):")
    if orders_today:
        for o in orders_today:
            lines.append(
                f"  - {o.get('transaction_type', '?')} {o.get('quantity', 0)}x {o.get('symbol', '?')} "
                f"@ Rs.{float(o.get('price', 0.0)):,.2f} ({o.get('status', '?')})"
            )
    else:
        lines.append("  - None")

    lines.append(f"Open paper positions ({len(open_positions)}):")
    hist_dir = d_dir / "historical"
    total_unrealized = 0.0
    if open_positions:
        for sym, pos in open_positions.items():
            qty = int(pos.get("quantity", 0))
            entry = float(pos.get("entry_price", 0.0))
            cmp = _latest_cached_close(hist_dir, sym) or entry
            pnl = (cmp - entry) * qty
            total_unrealized += pnl
            lines.append(
                f"  - {sym}: {qty} qty | entry=Rs.{entry:,.2f} | last_close=Rs.{cmp:,.2f} | unrealized=Rs.{pnl:+,.2f}"
            )
        lines.append(f"Total unrealized P&L: Rs.{total_unrealized:+,.2f}")
    else:
        lines.append("  - None")

    summary = "\n".join(lines) + "\n"
    l_dir.mkdir(parents=True, exist_ok=True)
    eod_file = l_dir / f"eod_{date_str}.txt"
    with open(eod_file, "a", encoding="utf-8") as f:
        f.write(summary + "\n")
    return summary
