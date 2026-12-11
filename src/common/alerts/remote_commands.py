"""
Shared Telegram Remote Command Handlers
=======================================
Provides mode-independent handlers reused by both SwingTradingEngine and
IntradayTradingAgent:
  - Persistent /kill & /resume halt lockfiles (`data/trading_halt_<mode>.json`)
  - Live Zerodha account /portfolio feed (holdings, margins, positions)
  - Running /log [n] reader (`logs/agent_YYYY-MM-DD.log`, default 10 lines)
  - Live OCI Flex host /capacity [ocpus gb] query via OCI Compute Capacity Reports
"""

from __future__ import annotations

import html
import importlib.util
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytz

from src.common import agent_logger
from src.common.auth import get_active_kite_client, is_token_exception

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent.parent / "data"

_DEFAULT_LOG_LINES = 10
_MAX_LOG_LINES = 50
_MAX_TELEGRAM_CHARS = 3900


def get_halt_lock_path(mode: str, halt_dir: Path | None = None) -> Path:
    """Returns the persistent halt lockfile path for the given trading mode."""
    target_dir = halt_dir or DATA_DIR
    clean_mode = str(mode or "PAPER").strip().lower()
    return target_dir / f"trading_halt_{clean_mode}.json"


def activate_trading_halt(
    mode: str, reason: str = "Telegram /kill", halt_dir: Path | None = None
) -> Path:
    """Atomically persists a trading halt lockfile that survives process restarts."""
    lock_path = get_halt_lock_path(mode, halt_dir=halt_dir)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "halted": True,
        "mode": str(mode).upper(),
        "reason": str(reason),
        "halted_at_ist": datetime.now(IST).isoformat(timespec="seconds"),
    }
    tmp_path = lock_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp_path, lock_path)
    return lock_path


def is_trading_halted(mode: str, halt_dir: Path | None = None) -> tuple[bool, str]:
    """Returns (True, reason) when a persistent trading halt lock is active."""
    lock_path = get_halt_lock_path(mode, halt_dir=halt_dir)
    if not lock_path.is_file():
        return False, ""
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("halted"):
            return True, str(data.get("reason") or "Telegram /kill halt active")
    except Exception:
        return True, "Persistent trading halt lockfile present"
    return False, ""


def clear_trading_halt(mode: str, halt_dir: Path | None = None) -> bool:
    """Removes the persistent trading halt lockfile if present."""
    lock_path = get_halt_lock_path(mode, halt_dir=halt_dir)
    if not lock_path.is_file():
        return False
    try:
        lock_path.unlink()
        return True
    except OSError:
        return False


def parse_log_command(text: str) -> tuple[bool, int]:
    """
    Parses `/log`, `/log 0`, `/log 20`, `/logs 15`, or `/log@BotName`.
    Omitted count or `0` defaults to the last 10 lines; counts > 50 clamp to 50.
    Returns (is_log_cmd, line_count).
    """
    clean = (text or "").strip()
    if not clean:
        return False, 0

    parts = clean.split()
    head = parts[0].lower()
    if "@" in head and head.startswith("/"):
        head = head.split("@", 1)[0]

    if head not in ("/log", "log", "/logs", "logs"):
        return False, 0
    if len(parts) == 1:
        return True, _DEFAULT_LOG_LINES
    if len(parts) > 2:
        return False, 0
    try:
        requested = int(parts[1])
    except ValueError:
        return False, 0

    if requested <= 0:
        return True, _DEFAULT_LOG_LINES
    return True, min(requested, _MAX_LOG_LINES)


def _find_latest_log_file(log_dir: Path) -> Path | None:
    """Returns today's agent log file if non-empty, else the newest agent_*.log file."""
    today_path = log_dir / f"agent_{datetime.now(IST).strftime('%Y-%m-%d')}.log"
    if today_path.is_file() and today_path.stat().st_size > 0:
        return today_path
    if not log_dir.is_dir():
        return None
    candidates = sorted(
        (p for p in log_dir.glob("agent_*.log") if p.is_file() and p.stat().st_size > 0),
        key=lambda p: p.name,
        reverse=True,
    )
    return candidates[0] if candidates else None


def build_log_tail_message(
    count: int = _DEFAULT_LOG_LINES,
    log_dir: Path | None = None,
) -> str:
    """Builds a secret-redacted HTML Telegram message with the last N running log lines."""
    target_dir = log_dir or agent_logger.LOGS_DIR
    n_lines = _DEFAULT_LOG_LINES if count <= 0 else min(int(count), _MAX_LOG_LINES)
    log_file = _find_latest_log_file(target_dir)
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    if log_file is None:
        return (
            f"📜 <b>[AGENT LOG]</b>\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n"
            f"• <i>No running log entries found yet in <code>{html.escape(str(target_dir))}</code>.</i>"
        )

    raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    tail_lines = [
        agent_logger.redact_secrets(line) for line in raw_lines[-n_lines:] if line.strip()
    ]
    if not tail_lines:
        return (
            f"📜 <b>[AGENT LOG — {html.escape(log_file.name)}]</b>\n"
            f"• <b>Time</b>: <code>{now_str}</code>\n"
            f"• <i>Log file is currently empty.</i>"
        )

    header = (
        f"📜 <b>[AGENT LOG — Last {len(tail_lines)} lines]</b>\n"
        f"• <b>File</b>: <code>{html.escape(log_file.name)}</code>\n"
        f"• <b>Time</b>: <code>{now_str}</code>\n"
    )
    escaped_lines = [html.escape(line) for line in tail_lines]
    # Keep oldest trimmed if individual log lines are long so message stays < 4096 chars
    budget = _MAX_TELEGRAM_CHARS - len(header) - len("<pre></pre>")
    kept: list[str] = []
    used = 0
    for line in reversed(escaped_lines):
        line_cost = len(line) + 1
        if kept and used + line_cost > budget:
            break
        if not kept and len(line) > budget:
            line = "..." + line[-(budget - 3) :]
        kept.append(line)
        used += len(line) + 1
    kept.reverse()
    return f"{header}<pre>{chr(10).join(kept)}</pre>"


def _format_live_holdings_rows(
    holdings: list[dict[str, Any]],
) -> tuple[list[str], float, float, float]:
    """Formats live Zerodha Demat holdings lines and computes aggregate valuation totals."""
    sorted_holdings = sorted(
        holdings,
        key=lambda h: abs(
            (float(h.get("quantity", 0)) + float(h.get("t1_quantity", 0)))
            * float(h.get("last_price", 0.0))
        ),
        reverse=True,
    )
    total_cost = 0.0
    total_val = 0.0
    total_pnl = 0.0
    rows: list[str] = []

    for h in sorted_holdings:
        qty = int(h.get("quantity", 0) or 0) + int(h.get("t1_quantity", 0) or 0)
        avg_p = float(h.get("average_price", 0.0) or 0.0)
        ltp = float(h.get("last_price", 0.0) or 0.0)
        pnl = float(h.get("pnl", (ltp - avg_p) * qty) or 0.0)
        day_pct = float(h.get("day_change_percentage", 0.0) or 0.0)
        total_cost += qty * avg_p
        total_val += qty * ltp
        total_pnl += pnl

        if len(rows) < 15:
            sym = html.escape(str(h.get("tradingsymbol", "")))
            pnl_icon = "🟢" if pnl >= 0 else "🔴"
            rows.append(
                f"  {pnl_icon} <b>{sym}</b>: {qty} qty | LTP ₹{ltp:,.2f} "
                f"(Avg ₹{avg_p:,.2f}) | PnL ₹{pnl:+,.2f} ({day_pct:+.2f}%)"
            )

    if len(sorted_holdings) > 15:
        rows.append(f"  <i>... and {len(sorted_holdings) - 15} more holding(s)</i>")

    return rows, total_cost, total_val, total_pnl


def build_live_portfolio_message(
    kite: Any,
    mode: str = "PAPER",
    halted: bool = False,
) -> str:
    """
    Queries live Zerodha Kite profile, margins, Demat holdings, and net positions
    and renders a formatted HTML Telegram message regardless of PAPER or LIVE mode.
    """
    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    profile: dict[str, Any] = kite.profile() or {}
    margins: dict[str, Any] = kite.margins(segment="equity") or {}
    holdings: list[dict[str, Any]] = list(kite.holdings() or [])
    positions_resp: dict[str, Any] = kite.positions() or {}
    net_positions: list[dict[str, Any]] = list(positions_resp.get("net", []) or [])

    user_name = html.escape(str(profile.get("user_name") or "User"))
    user_id = html.escape(str(profile.get("user_id") or ""))
    avail_block = margins.get("available", {}) or {}
    avail_cash = float(avail_block.get("live_balance", avail_block.get("cash", 0.0)) or 0.0)
    net_margin = float(margins.get("net", 0.0) or 0.0)
    agent_state = "🛑 HALTED (/kill)" if halted else f"🟢 ACTIVE ({str(mode).upper()})"

    lines = [
        "🏦 <b>[LIVE ZERODHA ACCOUNT PORTFOLIO]</b>",
        f"• <b>Time</b>: <code>{now_str}</code>",
        f"• <b>Account</b>: <code>{user_name} ({user_id})</code>"
        if user_id
        else f"• <b>Account</b>: <code>{user_name}</code>",
        f"• <b>Agent Loop</b>: <code>{agent_state}</code>",
        f"• <b>Available Cash</b>: <code>₹{avail_cash:,.2f}</code>",
        f"• <b>Net Equity Margin</b>: <code>₹{net_margin:,.2f}</code>",
    ]

    if holdings:
        holding_rows, cost, val, pnl = _format_live_holdings_rows(holdings)
        ret_pct = (pnl / cost * 100.0) if cost > 0 else 0.0
        lines.extend(
            [
                f"• <b>Demat Value</b>: <code>₹{val:,.2f}</code> (Cost <code>₹{cost:,.2f}</code>)",
                f"• <b>Holdings P&amp;L</b>: <code>₹{pnl:+,.2f} ({ret_pct:+.2f}%)</code>",
                f"\n<b>📦 Demat Holdings ({len(holdings)}):</b>",
                *holding_rows,
            ]
        )
    else:
        lines.append("\n📦 <b>Demat Holdings:</b> <i>None in Zerodha account.</i>")

    open_or_traded_pos = [
        p
        for p in net_positions
        if int(p.get("quantity", 0) or 0) != 0 or float(p.get("pnl", 0.0) or 0.0) != 0.0
    ]
    if open_or_traded_pos:
        lines.append(f"\n<b>📊 Net Positions Today ({len(open_or_traded_pos)}):</b>")
        for p in open_or_traded_pos[:10]:
            sym = html.escape(str(p.get("tradingsymbol", "")))
            prod = html.escape(str(p.get("product", "")))
            qty = int(p.get("quantity", 0) or 0)
            ltp = float(p.get("last_price", 0.0) or 0.0)
            pnl = float(p.get("pnl", 0.0) or 0.0)
            lines.append(f"  • <b>{sym}</b> ({prod}): {qty} qty @ ₹{ltp:,.2f} | PnL ₹{pnl:+,.2f}")
    else:
        lines.append("\n📊 <b>Net Positions Today:</b> <i>No intraday/F&amp;O positions.</i>")

    msg = "\n".join(lines)
    if len(msg) > _MAX_TELEGRAM_CHARS:
        return msg[: _MAX_TELEGRAM_CHARS - 20] + "\n<i>...(truncated)</i>"
    return msg


def format_open_positions_with_pnl(
    positions: dict[str, dict[str, Any]],
    order_manager: Any = None,
    sl_keys: tuple[str, ...] = ("current_stop_loss", "initial_stop_loss", "stop_loss"),
) -> tuple[list[str], float, float, bool]:
    """
    Formats open strategy position lines with live CMP and unrealized P&L for Telegram /status.
    Returns (formatted_lines, total_unrealized_pnl, total_cost, has_live_pnl).
    """
    if not positions:
        return [], 0.0, 0.0, False

    from src.common.data_loader import SYMBOL_ALIASES

    tsym_map = {
        sym: SYMBOL_ALIASES.get(sym.upper().strip(), sym.upper().strip()) for sym in positions
    }
    quotes: dict[str, Any] = {}
    if order_manager is not None:
        if getattr(order_manager, "kite", None) is None:
            active_kite = get_active_kite_client()
            if active_kite is not None:
                order_manager.kite = active_kite
        if hasattr(order_manager, "get_quotes"):
            try:
                raw_quotes = order_manager.get_quotes(list(dict.fromkeys(tsym_map.values())))
                if isinstance(raw_quotes, dict):
                    quotes = raw_quotes
            except Exception:
                quotes = {}

    lines: list[str] = []
    total_pnl = 0.0
    total_cost = 0.0
    has_live_pnl = False

    for sym, pos in positions.items():
        qty = int(pos.get("quantity", 0) or 0)
        ep = float(pos.get("entry_price", 0.0) or 0.0)
        sl = 0.0
        for key in sl_keys:
            val = pos.get(key)
            if val is not None and float(val or 0.0) > 0.0:
                sl = float(val)
                break

        tsym = tsym_map.get(sym, sym.upper().strip())
        q_info = (
            quotes.get(f"NSE:{tsym}")
            or quotes.get(tsym)
            or quotes.get(f"NSE:{sym}")
            or quotes.get(sym)
            or {}
        )
        raw_ltp = q_info.get("last_price") if isinstance(q_info, dict) else None
        ltp = (
            float(raw_ltp)
            if isinstance(raw_ltp, (int, float)) and not isinstance(raw_ltp, bool) and raw_ltp > 0
            else 0.0
        )

        safe_sym = html.escape(str(sym))
        if ltp > 0.0 and ep > 0.0:
            pnl = (ltp - ep) * qty
            pnl_pct = ((ltp - ep) / ep) * 100.0
            total_pnl += pnl
            total_cost += ep * qty
            has_live_pnl = True
            icon = "🟢" if pnl >= 0 else "🔴"
            lines.append(
                f"  {icon} <b>{safe_sym}</b>: {qty} qty @ ₹{ep:,.2f} | "
                f"CMP: ₹{ltp:,.2f} | PnL: <code>₹{pnl:+,.2f} ({pnl_pct:+.2f}%)</code> "
                f"(SL: ₹{sl:,.2f})"
            )
        else:
            lines.append(
                f"  • <b>{safe_sym}</b>: {qty} qty @ ₹{ep:,.2f} "
                f"(SL: ₹{sl:,.2f} | PnL: <i>CMP unavailable</i>)"
            )

    return lines, total_pnl, total_cost, has_live_pnl


def send_live_portfolio_reply(
    preferred_kite: Any,
    auth_controller: Any,
    notifier: Any,
    mode: str,
) -> bool:
    """Fetches and sends live Zerodha portfolio feed via Telegram regardless of PAPER/LIVE."""
    kite = get_active_kite_client(preferred_kite)
    if kite is None:
        notifier.send_message(
            "🔐 <b>[LIVE ZERODHA PORTFOLIO UNAVAILABLE]</b>\n"
            "• No valid Zerodha Kite session is active for today.\n"
            "• Send <code>/login</code> to authenticate."
        )
        return False

    try:
        halted, _ = is_trading_halted(mode)
        msg = build_live_portfolio_message(kite, mode=mode, halted=halted)
        return bool(notifier.send_message(msg))
    except Exception as err:
        if is_token_exception(err):
            if auth_controller is not None:
                auth_controller.handle_token_exception(notifier, detail=str(err))
            else:
                notifier.send_message(
                    "🔐 <b>[ZERODHA SESSION EXPIRED]</b>\nSend <code>/login</code> to refresh."
                )
            return False
        safe_err = html.escape(agent_logger.redact_secrets(str(err)))
        notifier.send_message(f"⚠️ <b>[LIVE PORTFOLIO FETCH FAILED]</b>\n<code>{safe_err}</code>")
        return False


def handle_help_command(cmd: str, notifier: Any) -> bool:
    """Handles `/help`, `help`, `/commands`, or `/help@BotName`; returns True if handled."""
    parts = (cmd or "").strip().split()
    if len(parts) != 1:
        return False
    head = parts[0].lower()
    if "@" in head and head.startswith("/"):
        head = head.split("@", 1)[0]
    if head not in ("/help", "help", "/commands", "commands"):
        return False
    notifier.send_help_reply()
    return True


def handle_log_command(cmd: str, notifier: Any, log_dir: Path | None = None) -> bool:
    """Handles `/log`, `/log 0`, or `/log <N>` commands; returns True if handled."""
    is_log, count = parse_log_command(cmd)
    if not is_log:
        return False
    notifier.send_message(build_log_tail_message(count=count, log_dir=log_dir))
    return True


def parse_capacity_command(text: str) -> tuple[bool, str | None, float | None, float | None]:
    """
    Parses `/capacity`, `/flex`, `/capacity <ocpus> <memory_gb>`, or
    `/capacity <shape> <ocpus> <memory_gb>` (with optional `@BotName` suffix).

    Returns:
        `(is_capacity_cmd, shape_override, ocpus_override, memory_gb_override)`
    """
    clean = (text or "").strip()
    if not clean:
        return False, None, None, None

    parts = clean.split()
    head = parts[0].lower()
    if "@" in head and head.startswith("/"):
        head = head.split("@", 1)[0]

    if head not in ("/capacity", "capacity", "/flex", "flex"):
        return False, None, None, None

    if len(parts) == 1:
        return True, None, None, None

    if len(parts) == 3:
        try:
            ocpus = float(parts[1])
            mem_gb = float(parts[2])
        except ValueError:
            return False, None, None, None
        if ocpus <= 0 or mem_gb <= 0:
            return False, None, None, None
        return True, None, ocpus, mem_gb

    if len(parts) == 4:
        shape = parts[1].strip()
        try:
            ocpus = float(parts[2])
            mem_gb = float(parts[3])
        except ValueError:
            return False, None, None, None
        if not shape or ocpus <= 0 or mem_gb <= 0:
            return False, None, None, None
        return True, shape, ocpus, mem_gb

    return False, None, None, None


def _load_capacity_monitor_module() -> ModuleType:
    """Load `scripts/monitor_oci_capacity.py` without requiring `scripts` on sys.path."""
    mod_name = "monitor_oci_capacity"
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "monitor_oci_capacity.py"
    spec = importlib.util.spec_from_file_location(mod_name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load OCI capacity monitor module at {script_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def build_live_capacity_message(
    *,
    shape: str | None = None,
    ocpus: float | None = None,
    memory_gb: float | None = None,
) -> str:
    """Query live OCI Compute Capacity Reports and render an HTML Telegram reply."""
    monitor_mod = _load_capacity_monitor_module()
    resolved_shape = (
        shape or os.environ.get("OCI_CAPACITY_SHAPE", "VM.Standard.A1.Flex")
    ).strip() or "VM.Standard.A1.Flex"
    env_ads = os.environ.get("OCI_CAPACITY_AD", "").strip()
    ads = [env_ads] if env_ads else None

    summary = monitor_mod.run_capacity_check(
        auth_mode="auto",
        availability_domains=ads,
        shape=resolved_shape,
        ocpus=ocpus,
        memory_gb=memory_gb,
        dry_run=True,
    )

    now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    region = html.escape(summary.region or "OCI Home Region")
    distinct_shapes = list(
        dict.fromkeys(getattr(r, "shape", resolved_shape) for r in summary.results)
    ) or [resolved_shape]
    multi_shape = len(distinct_shapes) > 1
    shape_title = "Shapes" if multi_shape else "Shape"
    lines = [
        "☁️ <b>[OCI LIVE CAPACITY CHECK]</b>",
        f"• <b>Time</b>: <code>{now_str}</code>",
        f"• <b>Region</b>: <code>{region}</code>",
        f"• <b>{shape_title}</b>: <code>{html.escape(', '.join(distinct_shapes))}</code>",
    ]
    if ocpus is not None and memory_gb is not None and "flex" in resolved_shape.lower():
        lines.append(f"• <b>Config</b>: <code>{ocpus:g} OCPUs / {memory_gb:g} GB RAM</code>")

    results_by_ad: dict[str, list[Any]] = {}
    for r in summary.results:
        results_by_ad.setdefault(r.availability_domain, []).append(r)

    any_available = False
    for ad, ad_results in results_by_ad.items():
        safe_ad = html.escape(ad)
        if len(ad_results) == 1:
            r = ad_results[0]
            if r.error:
                safe_err = html.escape(agent_logger.redact_secrets(str(r.error)))
                lines.append(f"• ⚠️ <b>{safe_ad}</b>: <code>ERROR</code> ({safe_err})")
            elif r.is_available:
                any_available = True
                count_note = (
                    f" (count={r.available_count})" if r.available_count is not None else ""
                )
                lines.append(
                    f"• 🟢 <b>{safe_ad}</b>: <code>{html.escape(r.availability_status)}</code>{count_note}"
                )
            else:
                lines.append(
                    f"• 🔴 <b>{safe_ad}</b>: <code>{html.escape(r.availability_status)}</code>"
                )
            continue

        lines.append(f"• <b>AD</b>: <code>{safe_ad}</code>")
        for r in ad_results:
            r_shape = str(getattr(r, "shape", resolved_shape))
            if multi_shape:
                short_shape = (
                    "A1.Flex"
                    if r_shape == "VM.Standard.A1.Flex"
                    else ("E2.1.Micro" if r_shape == "VM.Standard.E2.1.Micro" else r_shape)
                )
                size_label = f"{short_shape} {r.ocpus:g}c / {r.memory_gb:g} GB"
            elif "flex" in r_shape.lower():
                size_label = f"{r.ocpus:g}c / {r.memory_gb:g} GB"
            else:
                size_label = r_shape

            if r.error:
                safe_err = html.escape(agent_logger.redact_secrets(str(r.error)))
                lines.append(
                    f"  ⚠️ <code>{html.escape(size_label)}</code>: <code>ERROR</code> ({safe_err})"
                )
            elif r.is_available:
                any_available = True
                count_note = (
                    f" (count={r.available_count})" if r.available_count is not None else ""
                )
                lines.append(
                    f"  🟢 <code>{html.escape(size_label)}</code>: <code>{html.escape(r.availability_status)}</code>{count_note}"
                )
            else:
                lines.append(
                    f"  🔴 <code>{html.escape(size_label)}</code>: <code>{html.escape(r.availability_status)}</code>"
                )

    if any_available:
        lines.append(
            "\n🚀 Run <code>terraform apply</code> now before the Always Free pool fills up."
        )
    return "\n".join(lines)


def handle_capacity_command(cmd: str, notifier: Any) -> bool:
    """Handles `/capacity` and `/flex` commands; returns True if handled."""
    is_cap, shape, ocpus, memory_gb = parse_capacity_command(cmd)
    if not is_cap:
        return False
    try:
        msg = build_live_capacity_message(shape=shape, ocpus=ocpus, memory_gb=memory_gb)
    except Exception as err:
        safe_err = html.escape(agent_logger.redact_secrets(str(err)))
        msg = f"⚠️ <b>[OCI CAPACITY CHECK FAILED]</b>\n<code>{safe_err}</code>"
    notifier.send_message(msg)
    return True
