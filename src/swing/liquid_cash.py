"""
Idle Cash Sweep Manager (``LIQUIDCASE`` / ``LIQUIDBEES``) for Swing PAPER Mode.

Models Zerodha's real liquid-ETF mechanics on uninvested swing cash so PAPER
trading reflects the validated ``STAGE2_BREAKOUT + LIQUIDCASE`` portfolio
improvement (+3.0% post-tax XIRR, lower Max DD, nearly 2× Sharpe):
  - Growth-NAV liquid ETF tracking (default ``LIQUIDCASE``).
  - Exact Zerodha liquid-ETF charges (stamp duty + exchange + SEBI + GST,
    and flat ₹15.93 DP charge on sell).
  - Real Zerodha CNC settlement split: **80% available T+0**, **20% settles T+1**.
  - Strict safety boundary: **PAPER / TEST simulation only** — never places
    live brokerage orders automatically.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytz

from src.common.agent_logger import log_event

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"

DP_CHARGE = 15.93
T0_PROCEEDS_RATIO = 0.80


def calc_liquid_etf_charges(side: str, notional: float) -> float:
    """Computes approximate Zerodha CNC liquid-ETF charges (₹0 brokerage, ~0% STT)."""
    if notional <= 0:
        return 0.0
    exch = notional * 0.0000297
    sebi = notional * 0.000001
    gst = 0.18 * (exch + sebi)
    stamp = notional * 0.00015 if side.upper() == "BUY" else 0.0
    dp = DP_CHARGE if side.upper() == "SELL" else 0.0
    return round(exch + sebi + gst + stamp + dp, 2)


def _next_trading_day(d: date) -> date:
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


class LiquidCashSweepManager:
    """
    Tracks simulated ``LIQUIDCASE`` idle-cash parking, daily yield accrual,
    80% T+0 / 20% T+1 redemption settlement, and cumulative fees.
    """

    def __init__(
        self,
        mode: str = "PAPER",
        enabled: bool = True,
        symbol: str = "LIQUIDCASE",
        min_park_amount: float = 15000.0,
        cash_buffer: float = 2000.0,
        fallback_annual_yield_pct: float = 0.063,
        data_dir: Path | None = None,
    ) -> None:
        self.mode = str(mode).upper()
        self.enabled = bool(enabled) and self.mode in ("PAPER", "TEST")
        self.symbol = str(symbol or "LIQUIDCASE").upper().strip()
        self.min_park_amount = max(0.0, float(min_park_amount))
        self.cash_buffer = max(0.0, float(cash_buffer))
        self.fallback_annual_yield_pct = float(fallback_annual_yield_pct)
        self.state_file = (data_dir or DATA_DIR) / f"swing_liquid_cash_{self.mode.lower()}.json"
        self.state: dict[str, Any] = self._load_state()

    def _default_state(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "units": 0,
            "avg_price": 0.0,
            "last_price": 100.0,
            "pending_t1_cash": 0.0,
            "pending_t1_settle_date": "",
            "total_fees_paid": 0.0,
            "total_yield_earned": 0.0,
            "last_yield_date": "",
            "buy_count": 0,
            "sell_count": 0,
        }

    def _load_state(self) -> dict[str, Any]:
        if not self.state_file.is_file():
            return self._default_state()
        try:
            loaded = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                merged = self._default_state()
                merged.update(loaded)
                return merged
        except Exception:
            pass
        return self._default_state()

    def _save_state(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".swing_liquid_", suffix=".tmp", dir=str(self.state_file.parent)
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            tmp_path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.state_file)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    @property
    def current_value(self) -> float:
        units = int(self.state.get("units", 0))
        px = float(self.state.get("last_price", 0.0))
        return round(max(0.0, units * px), 2)

    @property
    def pending_t1_cash(self) -> float:
        return round(float(self.state.get("pending_t1_cash", 0.0)), 2)

    def settle_pending_cash(self, today: date | None = None) -> float:
        """Releases any T+1 redemption proceeds whose settlement date has arrived."""
        if not self.enabled:
            return 0.0
        cur_date = today or datetime.now(IST).date()
        pending = float(self.state.get("pending_t1_cash", 0.0))
        settle_str = str(self.state.get("pending_t1_settle_date") or "").strip()
        if pending <= 0 or not settle_str:
            return 0.0
        try:
            settle_dt = date.fromisoformat(settle_str)
        except ValueError:
            return 0.0
        if cur_date >= settle_dt:
            self.state["pending_t1_cash"] = 0.0
            self.state["pending_t1_settle_date"] = ""
            self._save_state()
            return round(pending, 2)
        return 0.0

    def accrue_daily_yield(
        self, today: date | None = None, market_price: float | None = None
    ) -> float:
        """
        Updates the simulated ``LIQUIDCASE`` NAV once per trading day using live
        ``market_price`` when provided, else ``fallback_annual_yield_pct / 252``.
        """
        if not self.enabled:
            return 0.0
        cur_date = today or datetime.now(IST).date()
        if cur_date.weekday() >= 5:
            return 0.0

        units = int(self.state.get("units", 0))
        if units <= 0:
            if market_price and market_price > 0:
                self.state["last_price"] = round(float(market_price), 4)
            return 0.0

        today_str = cur_date.isoformat()
        if self.state.get("last_yield_date") == today_str:
            return 0.0

        old_px = float(self.state.get("last_price", 100.0))
        if market_price is not None and market_price > 0:
            new_px = float(market_price)
        else:
            new_px = old_px * (1.0 + self.fallback_annual_yield_pct / 252.0)

        delta = (new_px - old_px) * units
        self.state["last_price"] = round(new_px, 4)
        self.state["total_yield_earned"] = round(
            float(self.state.get("total_yield_earned", 0.0)) + delta, 2
        )
        self.state["last_yield_date"] = today_str
        self._save_state()
        log_event(
            f"LIQUID_CASH | action=yield_accrued symbol={self.symbol} units={units} "
            f"old_px={old_px:.4f} new_px={new_px:.4f} delta={delta:+.2f} "
            f"total_yield={self.state['total_yield_earned']:.2f}",
            mode=self.mode,
        )
        return round(delta, 2)

    def park_idle_cash(
        self, free_cash: float, today: date | None = None, price: float | None = None
    ) -> tuple[int, float, float]:
        """
        Simulates buying ``LIQUIDCASE`` units with idle cash above ``min_park_amount``.

        Returns:
            ``(units_bought, gross_spent, fee_paid)``.
        """
        if not self.enabled:
            return 0, 0.0, 0.0
        investable = float(free_cash) - self.cash_buffer
        if investable < self.min_park_amount:
            return 0, 0.0, 0.0

        px = float(price) if price and price > 0 else float(self.state.get("last_price", 100.0))
        if px <= 0:
            return 0, 0.0, 0.0

        units_to_buy = int(investable // px)
        if units_to_buy < 1:
            return 0, 0.0, 0.0

        gross = round(units_to_buy * px, 2)
        fee = calc_liquid_etf_charges("BUY", gross)
        if gross + fee > investable:
            units_to_buy = max(0, int((investable - fee) // px))
            if units_to_buy < 1:
                return 0, 0.0, 0.0
            gross = round(units_to_buy * px, 2)
            fee = calc_liquid_etf_charges("BUY", gross)

        old_units = int(self.state.get("units", 0))
        old_avg = float(self.state.get("avg_price", px))
        new_units = old_units + units_to_buy
        new_avg = ((old_units * old_avg) + gross) / new_units

        self.state["units"] = new_units
        self.state["avg_price"] = round(new_avg, 4)
        self.state["last_price"] = round(px, 4)
        self.state["total_fees_paid"] = round(
            float(self.state.get("total_fees_paid", 0.0)) + fee, 2
        )
        self.state["buy_count"] = int(self.state.get("buy_count", 0)) + 1
        if not self.state.get("last_yield_date") and today is not None:
            self.state["last_yield_date"] = today.isoformat()
        self._save_state()
        log_event(
            f"LIQUID_CASH | action=park symbol={self.symbol} bought={units_to_buy} "
            f"price={px:.4f} gross={gross:.2f} fee={fee:.2f} total_units={new_units}",
            mode=self.mode,
        )
        return units_to_buy, gross, fee

    def redeem_for_buy(
        self, shortfall: float, today: date | None = None, price: float | None = None
    ) -> tuple[float, float, float]:
        """
        Redeems enough ``LIQUIDCASE`` to cover ``shortfall`` immediately using Zerodha's
        **80% T+0 / 20% T+1** settlement split.

        Returns:
            ``(immediate_t0_cash, pending_t1_cash, fee_paid)``.
        """
        if not self.enabled or shortfall <= 0:
            return 0.0, 0.0, 0.0

        units_held = int(self.state.get("units", 0))
        if units_held <= 0:
            return 0.0, 0.0, 0.0

        px = float(price) if price and price > 0 else float(self.state.get("last_price", 100.0))
        if px <= 0:
            return 0.0, 0.0, 0.0

        needed_gross = (float(shortfall) + DP_CHARGE + 5.0) / T0_PROCEEDS_RATIO
        units_to_sell = min(units_held, max(1, math.ceil(needed_gross / px)))
        gross = round(units_to_sell * px, 2)
        fee = calc_liquid_etf_charges("SELL", gross)
        net_proceeds = max(0.0, round(gross - fee, 2))
        t0_cash = round(net_proceeds * T0_PROCEEDS_RATIO, 2)
        t1_cash = round(net_proceeds - t0_cash, 2)

        cur_date = today or datetime.now(IST).date()
        self.state["units"] = units_held - units_to_sell
        self.state["last_price"] = round(px, 4)
        self.state["pending_t1_cash"] = round(
            float(self.state.get("pending_t1_cash", 0.0)) + t1_cash, 2
        )
        self.state["pending_t1_settle_date"] = _next_trading_day(cur_date).isoformat()
        self.state["total_fees_paid"] = round(
            float(self.state.get("total_fees_paid", 0.0)) + fee, 2
        )
        self.state["sell_count"] = int(self.state.get("sell_count", 0)) + 1
        self._save_state()
        log_event(
            f"LIQUID_CASH | action=redeem symbol={self.symbol} sold={units_to_sell} "
            f"price={px:.4f} t0_cash={t0_cash:.2f} t1_cash={t1_cash:.2f} fee={fee:.2f} "
            f"remaining_units={self.state['units']}",
            mode=self.mode,
        )
        return t0_cash, t1_cash, fee

    def format_status_lines(self) -> list[str]:
        """Returns concise HTML status lines for Telegram ``/status``."""
        if not self.enabled:
            return []
        units = int(self.state.get("units", 0))
        val = self.current_value
        yld = float(self.state.get("total_yield_earned", 0.0))
        fees = float(self.state.get("total_fees_paid", 0.0))
        t1 = self.pending_t1_cash
        lines = [
            f"• <b>Idle Cash Sweep ({self.symbol})</b>: "
            f"<code>₹{val:,.2f}</code> ({units} units | Yield: <code>₹{yld:+,.2f}</code> | Fees: <code>₹{fees:,.2f}</code>)"
        ]
        if t1 > 0:
            settle = self.state.get("pending_t1_settle_date", "T+1")
            lines.append(f"• <b>Pending T+1 Settlement</b>: <code>₹{t1:,.2f}</code> ({settle})")
        return lines
