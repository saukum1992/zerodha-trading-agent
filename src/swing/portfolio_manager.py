"""
Zerodha Trading Agent — Swing / Long-Term Portfolio Manager.

Provides dedicated portfolio state management, capital tracking, and trade logging
strictly segregated from the intraday (MIS) trading engine.
Operates on delivery equity (CNC) positions.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytz

from src.common import config

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def calculate_indian_delivery_charges(
    buy_price: float, sell_price: float, quantity: int
) -> dict[str, float]:
    """
    Calculates exact statutory taxes and Zerodha charges for NSE Delivery Equity (CNC):
      - Brokerage: Zero (Free for equity delivery on Zerodha)
      - STT (Securities Transaction Tax): 0.1% on Buy + 0.1% on Sell turnover
      - Exchange Transaction Charges: 0.00297% on round-trip turnover (NSE equity cash segment)
        (Source: Zerodha Charges & Fees Page / NSE Circular effective October 1, 2024, verified 2026-11-22)
      - GST: 18% on (Brokerage + Exchange Txn Charges + SEBI Turnover Charges)
      - SEBI Turnover Charges: ₹10 per crore (0.0001% on round-trip turnover)
      - Stamp Duty: 0.015% on Buy turnover
      - DP Charges: ₹13.50 + 18% GST = ₹15.93 per scrip debited on sell transactions
    """
    buy_turnover = buy_price * quantity
    sell_turnover = sell_price * quantity
    total_turnover = buy_turnover + sell_turnover

    brokerage = 0.0  # Zero brokerage on Zerodha delivery
    stt = round((buy_turnover + sell_turnover) * 0.001, 2)
    # NSE Exchange Transaction Charges: 0.00297% (Source: Zerodha Charges & Fees Page / NSE Circular effective October 1, 2024, verified 2026-11-22)
    exchange_charges = round(total_turnover * 0.0000297, 2)
    sebi_charges = round(total_turnover * 0.000001, 2)
    # GST: 18% applied on (Brokerage + Exchange Txn Charges + SEBI Charges) per statutory tax guidelines
    gst = round((brokerage + exchange_charges + sebi_charges) * 0.18, 2)
    stamp_duty = round(buy_turnover * 0.00015, 2)
    # DP (Depository Participant) Charges: ₹13.50 + 18% GST = ₹15.93 per scrip per sell transaction
    dp_charges = round(13.50 * 1.18, 2) if sell_price > 0 else 0.0

    total_charges = round(
        brokerage + stt + exchange_charges + gst + sebi_charges + stamp_duty + dp_charges, 2
    )

    return {
        "brokerage": brokerage,
        "stt": stt,
        "exchange_charges": exchange_charges,
        "gst": gst,
        "sebi_charges": sebi_charges,
        "stamp_duty": stamp_duty,
        "dp_charges": dp_charges,
        "total_charges": total_charges,
    }


class SwingPortfolioManager:
    """
    Manages long-term / swing portfolio state and capital allocation.
    Guarantees strict segregation from the intraday risk budget.
    """

    def __init__(
        self,
        mode: str = config.SWING_MODE,
        compound_sizing: bool = False,
    ):
        self.mode = mode.upper()
        self.capital_budget = float(config.SWING_CAPITAL_BUDGET)
        self.max_positions = int(config.SWING_MAX_POSITIONS)
        self.max_allocation_per_stock = float(config.SWING_MAX_ALLOCATION_PER_STOCK)
        self.compound_sizing = bool(compound_sizing)

        self.portfolio_file = DATA_DIR / f"swing_portfolio_{self.mode.lower()}.json"
        self.trades_file = DATA_DIR / f"swing_trades_{self.mode.lower()}.json"

        self._ensure_files()

    def _ensure_files(self) -> None:
        if not self.portfolio_file.exists():
            with open(self.portfolio_file, "w", encoding="utf-8") as f:
                json.dump({}, f, indent=2)
        if not self.trades_file.exists():
            with open(self.trades_file, "w", encoding="utf-8") as f:
                json.dump([], f, indent=2)

    def load_portfolio(self) -> dict[str, dict[str, Any]]:
        """Loads active swing positions from disk."""
        try:
            with open(self.portfolio_file, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"[Warning] Could not load swing portfolio ({self.mode}): {e}")
            return {}

    def save_portfolio(self, portfolio: dict[str, dict[str, Any]]) -> None:
        """Persists active swing positions to disk atomically."""
        try:
            temp_file = self.portfolio_file.with_suffix(".tmp")
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(portfolio, f, indent=2, default=str)
            temp_file.replace(self.portfolio_file)
        except Exception as e:
            print(f"[Error] Could not save swing portfolio ({self.mode}): {e}")

    def load_trade_history(self) -> list[dict[str, Any]]:
        """Loads closed swing trade history."""
        try:
            with open(self.trades_file, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception as e:
            print(f"[Warning] Could not load swing trade history ({self.mode}): {e}")
            return []

    def get_deployed_capital(self) -> float:
        """Calculates total capital currently invested in active swing positions."""
        portfolio = self.load_portfolio()
        total_invested = 0.0
        for pos in portfolio.values():
            qty = int(pos.get("quantity", 0))
            price = float(pos.get("entry_price", 0.0))
            total_invested += qty * price
        return round(total_invested, 2)

    def get_effective_capital_budget(self) -> float:
        """
        Returns effective swing capital budget.
        When compound_sizing is enabled, adds closed realized net PnL to base capital_budget.
        """
        if not self.compound_sizing:
            return self.capital_budget
        history = self.load_trade_history()
        realized_pnl = sum(float(t.get("net_pnl", 0.0)) for t in history)
        return max(0.0, round(self.capital_budget + realized_pnl, 2))

    def get_available_budget(self) -> float:
        """Returns remaining available budget strictly reserved for swing trades."""
        deployed = self.get_deployed_capital()
        effective = self.get_effective_capital_budget()
        return max(0.0, round(effective - deployed, 2))

    def can_open_position(self, symbol: str, estimated_cost: float) -> tuple[bool, str]:
        """
        Validates whether a new swing position qualifies under the long-term risk mandate:
          1. Dedicated swing capital availability
          2. Maximum concurrent swing positions limit
          3. Single stock allocation cap
          4. Non-duplication check
        """
        clean_sym = symbol.upper().strip()
        portfolio = self.load_portfolio()

        if clean_sym in portfolio:
            return False, f"{clean_sym} is already held in the swing portfolio"

        if len(portfolio) >= self.max_positions:
            return (
                False,
                f"Max swing positions reached ({len(portfolio)}/{self.max_positions})",
            )

        available_budget = self.get_available_budget()
        if estimated_cost > available_budget:
            return (
                False,
                f"Insufficient swing budget: Required ₹{estimated_cost:,.2f} > Available ₹{available_budget:,.2f}",
            )

        effective_budget = self.get_effective_capital_budget()
        max_allowed_per_stock = effective_budget * self.max_allocation_per_stock
        if estimated_cost > max_allowed_per_stock:
            return (
                False,
                f"Position cost ₹{estimated_cost:,.2f} exceeds per-stock allocation limit (₹{max_allowed_per_stock:,.2f})",
            )

        return True, "Approved"

    def add_position(
        self,
        symbol: str,
        entry_price: float,
        quantity: int,
        stop_loss: float,
        trail_ema: float,
        target_1: float,
        target_2: float,
        conviction_score: float = 0.0,
        notes: str = "",
        gtt_id: str | None = None,
        strategy: str = "STAGE2_BREAKOUT",
    ) -> dict[str, Any]:
        """Adds a newly executed swing position to the persistent portfolio."""
        clean_sym = symbol.upper().strip()
        portfolio = self.load_portfolio()
        now_dt = datetime.now(IST)

        pos_record = {
            "symbol": clean_sym,
            "entry_date": now_dt.strftime("%Y-%m-%d"),
            "entry_time": now_dt.strftime("%Y-%m-%d %H:%M:%S IST"),
            "entry_price": round(entry_price, 2),
            "quantity": quantity,
            "invested_capital": round(entry_price * quantity, 2),
            "initial_stop_loss": round(stop_loss, 2),
            "current_stop_loss": round(stop_loss, 2),
            "trail_ema": round(trail_ema, 2),
            "highest_price": round(entry_price, 2),
            "target_1": round(target_1, 2),
            "target_2": round(target_2, 2),
            "target_1_hit": False,
            "product": "CNC",
            "conviction_score": round(conviction_score, 1),
            "gtt_id": gtt_id,
            "notes": notes,
            "strategy": strategy,
        }

        portfolio[clean_sym] = pos_record
        self.save_portfolio(portfolio)
        return pos_record

    def update_position(self, symbol: str, updates: dict[str, Any]) -> bool:
        """Updates attributes of an active swing position (e.g. trailing stop, highest price)."""
        clean_sym = symbol.upper().strip()
        portfolio = self.load_portfolio()
        if clean_sym not in portfolio:
            return False

        portfolio[clean_sym].update(updates)
        self.save_portfolio(portfolio)
        return True

    def remove_position(self, symbol: str) -> bool:
        """Removes an active swing position directly from the portfolio."""
        clean_sym = symbol.upper().strip()
        portfolio = self.load_portfolio()
        if clean_sym in portfolio:
            del portfolio[clean_sym]
            self.save_portfolio(portfolio)
            return True
        return False

    def close_position(
        self,
        symbol: str,
        exit_price: float,
        reason: str = "Exit",
        quantity_to_close: int | None = None,
    ) -> dict[str, Any] | None:
        """
        Closes an active swing position (or partially closes quantity_to_close),
        computes net PnL after delivery statutory charges, logs to closed trades ledger,
        and frees allocated capital.
        """
        clean_sym = symbol.upper().strip()
        portfolio = self.load_portfolio()
        if clean_sym not in portfolio:
            return None

        pos = portfolio[clean_sym]
        entry_price = float(pos["entry_price"])
        total_quantity = int(pos["quantity"])

        close_qty = (
            min(total_quantity, int(quantity_to_close))
            if quantity_to_close is not None
            else total_quantity
        )
        remaining_qty = total_quantity - close_qty
        closed_invested = round(entry_price * close_qty, 2)

        if remaining_qty > 0:
            pos["quantity"] = remaining_qty
            pos["invested_capital"] = round(entry_price * remaining_qty, 2)
            portfolio[clean_sym] = pos
        else:
            del portfolio[clean_sym]
        self.save_portfolio(portfolio)

        quantity = close_qty
        exit_dt = datetime.now(IST)

        # Calculate holding period in calendar days
        try:
            entry_d = datetime.strptime(pos["entry_date"], "%Y-%m-%d").date()
            holding_days = max(1, (exit_dt.date() - entry_d).days)
        except Exception:
            holding_days = 1

        gross_pnl = (exit_price - entry_price) * quantity
        charges_info = calculate_indian_delivery_charges(
            buy_price=entry_price, sell_price=exit_price, quantity=quantity
        )
        net_pnl = round(gross_pnl - charges_info["total_charges"], 2)
        roi_pct = round((net_pnl / closed_invested) * 100.0, 2) if closed_invested > 0 else 0.0

        trade_record = {
            "symbol": clean_sym,
            "entry_date": pos["entry_date"],
            "exit_date": exit_dt.strftime("%Y-%m-%d"),
            "entry_price": entry_price,
            "exit_price": round(exit_price, 2),
            "quantity": quantity,
            "invested_capital": closed_invested,
            "holding_days": holding_days,
            "gross_pnl": round(gross_pnl, 2),
            "charges": charges_info,
            "net_pnl": net_pnl,
            "roi_pct": roi_pct,
            "exit_reason": reason,
            "product": "CNC",
            "mode": self.mode,
        }

        # Append to trade history
        history = self.load_trade_history()
        history.append(trade_record)
        try:
            temp_file = self.trades_file.with_suffix(".tmp")
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(history, f, indent=2, default=str)
            temp_file.replace(self.trades_file)
        except Exception as e:
            print(f"[Error] Could not save swing trade record: {e}")

        return trade_record

    def get_portfolio_summary(
        self, current_prices: dict[str, float] | None = None
    ) -> dict[str, Any]:
        """
        Returns an aggregate overview of the swing portfolio:
        Total budget, deployed capital, available capital, unrealized PnL, and open positions.
        """
        portfolio = self.load_portfolio()
        prices = current_prices or {}

        deployed = 0.0
        current_market_value = 0.0
        positions_list = []

        for sym, pos in portfolio.items():
            qty = int(pos.get("quantity", 0))
            entry_p = float(pos.get("entry_price", 0.0))
            invested = qty * entry_p
            deployed += invested

            curr_p = prices.get(sym, entry_p)
            mkt_val = qty * curr_p
            current_market_value += mkt_val

            unrealized_pnl = mkt_val - invested
            unrealized_pnl_pct = (unrealized_pnl / invested * 100.0) if invested > 0 else 0.0

            pos_copy = dict(pos)
            pos_copy["current_price"] = curr_p
            pos_copy["market_value"] = round(mkt_val, 2)
            pos_copy["unrealized_pnl"] = round(unrealized_pnl, 2)
            pos_copy["unrealized_pnl_pct"] = round(unrealized_pnl_pct, 2)
            positions_list.append(pos_copy)

        effective_budget = self.get_effective_capital_budget()
        available = max(0.0, round(effective_budget - deployed, 2))
        total_unrealized_pnl = round(current_market_value - deployed, 2)

        return {
            "mode": self.mode,
            "capital_budget": self.capital_budget,
            "effective_capital_budget": effective_budget,
            "deployed_capital": round(deployed, 2),
            "available_budget": available,
            "utilization_pct": round((deployed / effective_budget * 100.0), 2)
            if effective_budget > 0
            else 0.0,
            "open_positions_count": len(portfolio),
            "max_positions": self.max_positions,
            "total_market_value": round(current_market_value, 2),
            "total_unrealized_pnl": total_unrealized_pnl,
            "positions": positions_list,
        }
