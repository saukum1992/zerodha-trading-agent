#!/usr/bin/env python3
"""
🛡️ Live Broker SELL Verification Script — Zerodha Kite Connect Diagnostic

Purpose:
  Verifies that your Zerodha Kite Connect setup, authentication, account permissions,
  holdings/eDIS authorization, pre-trade validator, and order API can submit an actual
  SELL request.

Modes:
  1. preflight (Default when CONFIRM_REAL_ORDER!=YES):
     Read-only verification of Kite profile, equity margins, Demat holdings (including
     CDSL eDIS/DDPI authorised_quantity), open positions, order book access, live quote,
     and local PreTradeValidator SELL approval. Places ZERO orders.

  2. limit-cancel (Default when CONFIRM_REAL_ORDER=YES):
     Places a real 1-share LIMIT SELL order safely above market (+8% above LTP, clamped
     inside NSE upper_circuit_limit) so it enters the exchange order book without filling,
     verifies order acceptance via kite.order_history(), and immediately cancels it via
     kite.cancel_order().
     - Supports MIS (no holding needed; tests Kite API SELL acceptance + cancel).
     - Supports CNC (requires >= 1 held share; also validates CDSL eDIS/DDPI without
       liquidating your holding).

  3. market:
     Places an actual 1-share MARKET SELL order on Zerodha and polls until COMPLETE.
     - Without --round-trip: sells 1 existing CNC holding (or 1 MIS short-sell).
     - With --round-trip: for CNC, buys 1 share first then sells it back to end flat;
       for MIS, sells 1 share then covers it back to end flat.

Usage:
  # 1. Read-only preflight check (zero orders placed)
  python scripts/verify_sell_live.py
  python scripts/verify_sell_live.py MOTHERSON

  # 2. Safe non-filling 1-share LIMIT SELL + immediate CANCEL test
  $env:CONFIRM_REAL_ORDER="YES"
  python scripts/verify_sell_live.py MOTHERSON --mode limit-cancel --product MIS

  # 3. Safe CNC LIMIT SELL + CANCEL on an existing Demat holding (tests eDIS/DDPI)
  $env:CONFIRM_REAL_ORDER="YES"
  python scripts/verify_sell_live.py MOTHERSON --mode limit-cancel --product CNC

  # 4. Actual 1-share CNC round-trip (BUY 1 -> SELL 1 -> end flat)
  $env:CONFIRM_REAL_ORDER="YES"
  python scripts/verify_sell_live.py MOTHERSON --mode market --product CNC --round-trip

  # 5. Actual 1-share MARKET SELL of an existing CNC holding
  $env:CONFIRM_REAL_ORDER="YES"
  python scripts/verify_sell_live.py MOTHERSON --mode market --product CNC

Safety Controls:
  - Read-only by default unless CONFIRM_REAL_ORDER=YES is set in the environment.
  - Live modes require typing the exact target symbol at the terminal confirmation prompt.
  - Strictly capped to 1 share.
  - NEVER executed automatically or by the automated test suite.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

# Ensure repository root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.common.auth import get_kite_client  # noqa: E402
from src.common.data_loader import SYMBOL_ALIASES  # noqa: E402
from src.common.order_manager import get_instrument_tick_size, snap_to_tick  # noqa: E402
from src.common.pre_trade import OrderIntent, PreTradeValidator  # noqa: E402

DEFAULT_TEST_SYMBOL = "MOTHERSON"


def resolve_trading_symbol(symbol: str) -> str:
    """Resolves user-provided symbol through repository SYMBOL_ALIASES."""
    clean_sym = symbol.upper().strip()
    return SYMBOL_ALIASES.get(clean_sym, clean_sym)


def check_safety_guard() -> None:
    """Enforces safety guard environment variable before any real order placement."""
    if os.getenv("CONFIRM_REAL_ORDER") != "YES":
        print("\n" + "=" * 72)
        print("🚨 SAFETY LOCK ENGAGED: REAL-BROKER SELL ORDER PREVENTED")
        print("=" * 72)
        print("Live order modes interact directly with your live Zerodha Kite account.")
        print("To authorize real 1-share SELL testing, set:")
        print('  Windows PowerShell:  $env:CONFIRM_REAL_ORDER="YES"')
        print("  Linux / macOS Bash:  export CONFIRM_REAL_ORDER=YES")
        print("Then re-run this script.")
        print("=" * 72 + "\n")
        sys.exit(1)


def compute_safe_limit_sell_price(
    cmp: float,
    upper_circuit: float = 0.0,
    explicit_price: float | None = None,
    tick_size: float = 0.05,
) -> float:
    """
    Computes a tick-snapped LIMIT SELL price strictly above current market price (CMP)
    and inside NSE upper circuit limits so a limit-cancel test rests safely without filling.
    """
    step = tick_size if tick_size and tick_size > 0 else 0.05
    if explicit_price is not None:
        snapped = snap_to_tick(explicit_price, tick_size=step)
        if snapped <= 0:
            raise ValueError(f"Explicit limit price must be > 0 (got {explicit_price}).")
        return snapped

    if cmp <= 0:
        raise ValueError(f"Invalid current market price: {cmp}")

    target = snap_to_tick(cmp * 1.08, tick_size=step)
    if target <= cmp:
        target = snap_to_tick(cmp + (step * 2.0), tick_size=step)

    if upper_circuit > 0:
        max_allowed = snap_to_tick(upper_circuit - step, tick_size=step)
        if max_allowed <= cmp:
            raise ValueError(
                f"Symbol is at/near upper circuit (CMP ₹{cmp:,.2f}, upper circuit ₹{upper_circuit:,.2f}); "
                "cannot place a safe non-filling LIMIT SELL above market."
            )
        target = min(target, max_allowed)

    if target <= cmp:
        raise ValueError(
            f"Computed limit price ₹{target:,.2f} is not strictly above CMP ₹{cmp:,.2f}."
        )
    return target


def calculate_round_trip_charges(price: float) -> dict[str, float]:
    """Computes conservative statutory equity delivery charges for a 1-share round-trip."""
    turnover = price * 2.0
    brokerage = 0.0
    stt = round(turnover * 0.001, 2)
    exchange_charges = round(turnover * 0.0000297, 2)
    sebi_charges = round(turnover * 0.000001, 2)
    stamp_duty = round(price * 0.00015, 2)
    gst = round((brokerage + exchange_charges + sebi_charges) * 0.18, 2)
    dp_charges = 15.93  # ₹13.50 + 18% GST if settled Demat shares are sold
    total_charges = round(
        brokerage + stt + exchange_charges + sebi_charges + stamp_duty + gst + dp_charges,
        2,
    )
    return {
        "turnover": turnover,
        "stt": stt,
        "exchange_charges": exchange_charges,
        "sebi_charges": sebi_charges,
        "stamp_duty": stamp_duty,
        "gst": gst,
        "dp_charges": dp_charges,
        "total_charges": total_charges,
    }


def diagnose_sell_error(err: Exception) -> str:
    """Translates common Zerodha Kite SELL rejection messages into actionable guidance."""
    msg = str(err)
    lower = msg.lower()
    if "no ips configured" in lower or "allowed ip" in lower or "static-ip" in lower:
        return (
            "Kite Connect requires a whitelisted Static IP for order placement (SEBI algo rule). "
            "Add your OCI VM public IP / local IP in Kite Developer Console -> App Settings -> Static IP."
        )
    if "tick size" in lower or "multiple of tick" in lower:
        return (
            "Order price is not a valid multiple of the instrument's NSE tick size "
            "(e.g. ₹0.10 for >= ₹1,000 scripts). Verify tick_size from kite.instruments('NSE')."
        )
    if "edis" in lower or "tpin" in lower or "authoris" in lower or "cdsl" in lower:
        return (
            "CDSL eDIS / TPIN authorization required for CNC Demat sell. "
            "Authorize your holdings in Kite (Portfolio -> Holdings -> Authorise) or enable DDPI."
        )
    if "insufficient" in lower and ("holding" in lower or "stock" in lower or "quantity" in lower):
        return (
            "No sellable CNC holding for this symbol. Pass --product MIS (for limit-cancel) "
            "or --product CNC --round-trip (to buy 1 share and sell it back)."
        )
    if "market" in lower and ("closed" in lower or "after" in lower or "amo" in lower):
        return (
            "NSE regular market session is closed (09:15–15:30 IST weekdays). "
            "Reaching this OMS rejection confirms your API key & order endpoint work; "
            "re-run during live market hours for full order acceptance."
        )
    if "margin" in lower or "funds" in lower:
        return "Insufficient equity margin in Zerodha account for this order."
    if "permission" in lower or "token" in lower:
        return "API permission or session token issue. Try refreshing login with `python trade.py login`."
    return "Inspect the exact Zerodha broker error message above."


def summarize_holdings_and_positions(
    kite: Any, trading_symbol: str
) -> tuple[list[dict[str, Any]], int, int, int]:
    """
    Fetches broker holdings and CNC/MIS positions.
    Returns (holdings, cnc_sellable_qty, cnc_authorised_qty, mis_net_qty).
    """
    holdings = kite.holdings() or []
    positions = (kite.positions() or {}).get("net", []) or []

    demat_qty = 0
    t1_qty = 0
    authorised_qty = 0
    for h in holdings:
        if str(h.get("tradingsymbol", "")).upper().strip() == trading_symbol:
            demat_qty += int(h.get("quantity", 0) or 0)
            t1_qty += int(h.get("t1_quantity", 0) or 0)
            authorised_qty += int(h.get("authorised_quantity", 0) or 0)

    pos_cnc_qty = 0
    mis_net_qty = 0
    for p in positions:
        if str(p.get("tradingsymbol", "")).upper().strip() == trading_symbol:
            prod = str(p.get("product", "")).upper()
            qty = int(p.get("quantity", 0) or 0)
            if prod == "CNC":
                pos_cnc_qty += qty
            elif prod == "MIS":
                mis_net_qty += qty

    cnc_sellable_qty = max(demat_qty + t1_qty, pos_cnc_qty)
    return holdings, cnc_sellable_qty, authorised_qty, mis_net_qty


def poll_order_history(
    kite: Any,
    order_id: str,
    stop_statuses: tuple[str, ...],
    max_retries: int = 8,
    delay_sec: float = 0.4,
) -> tuple[str, dict[str, Any]]:
    """Polls kite.order_history(order_id) until a target/terminal status is observed."""
    last_entry: dict[str, Any] = {}
    for idx in range(max_retries):
        try:
            history = kite.order_history(order_id) or []
            if history:
                last_entry = history[-1]
                status = str(last_entry.get("status", "UNKNOWN")).upper()
                if status in stop_statuses:
                    return status, last_entry
        except Exception:
            pass
        if idx < max_retries - 1:
            time.sleep(delay_sec)
    return str(last_entry.get("status", "UNKNOWN")).upper(), last_entry


def fetch_quote(kite: Any, trading_symbol: str) -> tuple[float, float, float]:
    """Fetches (last_price, lower_circuit_limit, upper_circuit_limit) for NSE:trading_symbol."""
    quote_key = f"NSE:{trading_symbol}"
    quotes = kite.quote([quote_key]) or {}
    q_data = quotes.get(quote_key, {})
    cmp = float(q_data.get("last_price", 0.0) or 0.0)
    lower_circuit = float(q_data.get("lower_circuit_limit", 0.0) or 0.0)
    upper_circuit = float(q_data.get("upper_circuit_limit", 0.0) or 0.0)
    if cmp <= 0.0:
        raise ValueError(f"Invalid market quote returned for {quote_key}: ₹{cmp}")
    return cmp, lower_circuit, upper_circuit


def run_preflight(
    kite: Any,
    trading_symbol: str,
    product: str | None = None,
) -> dict[str, Any]:
    """Runs read-only diagnostics verifying Kite auth, margins, holdings/eDIS, quote, and RMS."""
    print("\n" + "=" * 72)
    print(f"🔍 ZERODHA LIVE SELL PREFLIGHT CHECK (READ-ONLY): {trading_symbol}")
    print("=" * 72)

    profile = kite.profile() or {}
    print(
        f"[1/5] ✅ Profile OK: {profile.get('user_name')} ({profile.get('user_id')}) | "
        f"Broker: {profile.get('broker', 'ZERODHA')}"
    )

    margins = kite.margins(segment="equity") or {}
    live_bal = float((margins.get("available") or {}).get("live_balance", 0.0) or 0.0)
    net_margin = float(margins.get("net", 0.0) or 0.0)
    print(
        f"[2/5] ✅ Equity Margin OK: Available Cash ₹{live_bal:,.2f} | Net Margin ₹{net_margin:,.2f}"
    )

    holdings, cnc_qty, auth_qty, mis_qty = summarize_holdings_and_positions(kite, trading_symbol)
    orders = kite.orders() or []
    print(
        f"[3/5] ✅ Portfolio & Orders OK: {len(holdings)} Demat holdings | "
        f"{len(orders)} orders in today's order book"
    )

    if holdings:
        print("\n📦 Demat Holdings Summary (eDIS / DDPI Readiness):")
        print("-" * 72)
        print(
            f"{'Symbol':<15} {'Qty':>6} {'T1':>6} {'AuthQty':>8} {'LTP':>10}  {'CNC Sell Status'}"
        )
        print("-" * 72)
        for h in holdings:
            sym = str(h.get("tradingsymbol", ""))
            q = int(h.get("quantity", 0) or 0)
            t1 = int(h.get("t1_quantity", 0) or 0)
            aq = int(h.get("authorised_quantity", 0) or 0)
            ltp = float(h.get("last_price", 0.0) or 0.0)
            if aq > 0:
                status_note = "Ready (DDPI / eDIS authorised)"
            elif q > 0:
                status_note = "Needs eDIS TPIN or DDPI before CNC SELL"
            elif t1 > 0:
                status_note = "T+1 unsettled (BTST sellable)"
            else:
                status_note = "Zero qty"
            print(f"{sym:<15} {q:>6} {t1:>6} {aq:>8} {ltp:>10.2f}  {status_note}")
        print("-" * 72)

    print(
        f"    Target {trading_symbol}: CNC sellable qty={cnc_qty} "
        f"(authorised={auth_qty}), MIS net qty={mis_qty}"
    )

    cmp, lower_c, upper_c = fetch_quote(kite, trading_symbol)
    tick_size = get_instrument_tick_size(kite, trading_symbol)
    print(
        f"[4/5] ✅ Live Quote OK: NSE:{trading_symbol} LTP=₹{cmp:,.2f} "
        f"(Circuits: ₹{lower_c:,.2f} – ₹{upper_c:,.2f} | Tick: ₹{tick_size:.2f})"
    )

    eff_product = product or ("CNC" if cnc_qty > 0 else "MIS")
    validator = PreTradeValidator(mode="LIVE", kite_client=kite)
    intent = OrderIntent(
        symbol=trading_symbol,
        transaction_type="SELL",
        quantity=1,
        price=cmp,
        product=eff_product,
        exchange="NSE",
        order_type="LIMIT",
        reason="verify_sell_live preflight",
    )
    ok, reason = validator.validate_intent(intent=intent)
    print(f"[5/5] {'✅' if ok else '❌'} PreTradeValidator SELL Check ({eff_product}): {reason}")

    print("\n" + "-" * 72)
    print("Next step — run an actual 1-share SELL API test (zero fill, auto-cancelled):")
    print('  $env:CONFIRM_REAL_ORDER="YES"')
    print(
        f"  python scripts/verify_sell_live.py {trading_symbol} --mode limit-cancel --product {eff_product}"
    )
    if cnc_qty <= 0:
        print("\nOr test an actual 1-share CNC BUY -> SELL round-trip (returns flat):")
        print('  $env:CONFIRM_REAL_ORDER="YES"')
        print(
            f"  python scripts/verify_sell_live.py {trading_symbol} --mode market --product CNC --round-trip"
        )
    print("-" * 72 + "\n")

    return {
        "trading_symbol": trading_symbol,
        "cmp": cmp,
        "lower_circuit": lower_c,
        "upper_circuit": upper_c,
        "cnc_sellable_qty": cnc_qty,
        "authorised_qty": auth_qty,
        "mis_net_qty": mis_qty,
        "pretrade_ok": ok,
    }


def _confirm_symbol_interactively(prompt_symbol: str) -> None:
    try:
        typed = input(f"\nType '{prompt_symbol}' to confirm live execution (or Ctrl+C to abort): ")
    except KeyboardInterrupt:
        print("\nAborted by user. Zero orders placed.")
        sys.exit(0)

    if typed.strip().upper() != prompt_symbol:
        print(
            f"Confirmation mismatch ('{typed.strip()}' != '{prompt_symbol}'). Aborted. Zero orders placed."
        )
        sys.exit(0)


def run_limit_cancel(
    kite: Any,
    trading_symbol: str,
    product: str,
    explicit_limit_price: float | None = None,
) -> dict[str, Any]:
    """
    Places a 1-share LIMIT SELL safely above CMP, confirms acceptance via order_history,
    and immediately cancels it to verify live SELL API capability with zero fill risk.
    """
    _, cnc_qty, auth_qty, _ = summarize_holdings_and_positions(kite, trading_symbol)
    if product == "CNC" and cnc_qty <= 0:
        print(
            f"\n🚨 Cannot place CNC LIMIT SELL for {trading_symbol}: broker reports 0 CNC holdings/positions."
        )
        print(
            "   Use --product MIS for a holding-free limit-cancel test, or pass --mode market --product CNC --round-trip."
        )
        sys.exit(1)

    cmp, lower_c, upper_c = fetch_quote(kite, trading_symbol)
    tick_size = get_instrument_tick_size(kite, trading_symbol)
    limit_price = compute_safe_limit_sell_price(
        cmp=cmp, upper_circuit=upper_c, explicit_price=explicit_limit_price, tick_size=tick_size
    )

    print("\n" + "=" * 72)
    print(f"🔬 LIVE ZERODHA SELL LIMIT-CANCEL TEST: 1x {trading_symbol} ({product})")
    print("=" * 72)
    print(f"• Target Symbol        : NSE:{trading_symbol}")
    print(f"• Product / Side       : {product} SELL (1 share)")
    print(
        f"• Current LTP          : ₹{cmp:,.2f} (Circuits: ₹{lower_c:,.2f} – ₹{upper_c:,.2f} | Tick: ₹{tick_size:.2f})"
    )
    print(
        f"• Safe Limit Price     : ₹{limit_price:,.2f} (+{((limit_price / cmp) - 1) * 100:.2f}% above LTP)"
    )
    if product == "CNC" and auth_qty <= 0:
        print(
            "⚠️  Note: Demat authorised_quantity=0; if DDPI is off and eDIS TPIN is not done, "
            "Zerodha may reject with an eDIS prompt."
        )
    print(
        "• Action Sequence      : Place 1x LIMIT SELL -> verify in order_history -> cancel immediately."
    )
    print("-" * 72)

    _confirm_symbol_interactively(trading_symbol)

    sdk_product = getattr(kite, f"PRODUCT_{product}", product)
    print(
        f"\n[1/3] Submitting LIVE LIMIT SELL order: 1x {trading_symbol} @ ₹{limit_price:,.2f} ({product})..."
    )
    try:
        order_id = str(
            kite.place_order(
                variety=kite.VARIETY_REGULAR,
                exchange=kite.EXCHANGE_NSE,
                tradingsymbol=trading_symbol,
                transaction_type=kite.TRANSACTION_TYPE_SELL,
                quantity=1,
                product=sdk_product,
                order_type=kite.ORDER_TYPE_LIMIT,
                price=float(limit_price),
                validity=kite.VALIDITY_DAY,
            )
        )
    except Exception as err:
        print(f"\n❌ Broker rejected SELL order: {err}")
        print(f"💡 Diagnosis: {diagnose_sell_error(err)}")
        sys.exit(1)

    print(f"✅ SELL order submitted! Order ID: {order_id}")

    print("\n[2/3] Verifying order status on Zerodha OMS...")
    status, hist = poll_order_history(
        kite,
        order_id,
        stop_statuses=("OPEN", "COMPLETE", "REJECTED", "CANCELLED"),
    )
    print(f"🔎 OMS Status: {status} | Status Message: {hist.get('status_message', 'N/A')}")

    if status == "REJECTED":
        reason = str(hist.get("status_message") or "Rejected by exchange/RMS")
        print(f"\n❌ Order {order_id} was REJECTED after submission: {reason}")
        print(f"💡 Diagnosis: {diagnose_sell_error(RuntimeError(reason))}")
        return {"status": "rejected", "order_id": order_id, "reason": reason}

    if status == "COMPLETE":
        print(
            f"\n⚠️ Order {order_id} FILLED immediately @ ₹{hist.get('average_price', limit_price)}! "
            "Check your Zerodha positions."
        )
        return {"status": "complete", "order_id": order_id}

    if status == "CANCELLED":
        print(f"\nℹ️ Order {order_id} already shows CANCELLED.")
        return {"status": "cancelled", "order_id": order_id}

    print(f"\n[3/3] Cancelling test SELL order {order_id}...")
    try:
        kite.cancel_order(variety=kite.VARIETY_REGULAR, order_id=order_id)
    except Exception as ce:
        print(f"⚠️ cancel_order returned warning: {ce}")

    post_status, post_hist = poll_order_history(
        kite,
        order_id,
        stop_statuses=("CANCELLED", "COMPLETE", "REJECTED"),
    )
    print(f"✅ Post-cancel status: {post_status}")
    if post_status == "CANCELLED":
        print("\n🎉 SUCCESS: Your setup can submit and cancel live Zerodha SELL orders cleanly!")
    else:
        print(
            f"\n⚠️ Order {order_id} status after cancel is {post_status} "
            f"({post_hist.get('status_message', '')}). Please verify in Kite UI."
        )
    return {"status": post_status.lower(), "order_id": order_id}


def run_market_sell(
    kite: Any,
    trading_symbol: str,
    product: str,
    round_trip: bool = False,
) -> dict[str, Any]:
    """
    Executes an actual 1-share MARKET SELL order on Zerodha and confirms fill.
    When round_trip=True:
      - CNC: buys 1 share first, then sells 1 share back to end flat.
      - MIS: sells 1 share, then covers 1 share back to end flat.
    """
    _, cnc_qty, auth_qty, _ = summarize_holdings_and_positions(kite, trading_symbol)
    if product == "CNC" and not round_trip and cnc_qty <= 0:
        print(
            f"\n🚨 Cannot execute standalone CNC MARKET SELL for {trading_symbol}: "
            "broker reports 0 CNC holdings/positions."
        )
        print("   Pass --round-trip to buy 1 share and sell it back, or choose a held symbol.")
        sys.exit(1)

    cmp, _, _ = fetch_quote(kite, trading_symbol)
    charges = calculate_round_trip_charges(cmp)

    print("\n" + "=" * 72)
    print(f"🚨 LIVE ZERODHA MARKET SELL TEST: 1x {trading_symbol} ({product})")
    print("=" * 72)
    print(f"• Target Symbol        : NSE:{trading_symbol}")
    print(f"• Product / Quantity   : {product} / 1 share")
    print(f"• Current LTP          : ₹{cmp:,.2f}")
    if round_trip:
        print(
            f"• Est. Max Charges     : ~₹{charges['total_charges']:.2f} "
            f"(includes ₹{charges['dp_charges']:.2f} worst-case DP fee; same-day T+0 CNC has ₹0 DP)"
        )
        if product == "CNC":
            print(
                "• Action Sequence      : BUY 1 CNC MARKET -> confirm fill -> SELL 1 CNC MARKET (flat)."
            )
        else:
            print(
                "• Action Sequence      : SELL 1 MIS MARKET -> confirm fill -> BUY 1 MIS MARKET (flat)."
            )
    else:
        print("• Action Sequence      : SELL 1 share at MARKET -> confirm COMPLETE fill.")
        if product == "CNC" and auth_qty <= 0:
            print(
                "⚠️  Note: Demat authorised_quantity=0; if DDPI is off and eDIS TPIN is not done, "
                "Zerodha may reject with an eDIS prompt."
            )
    print("-" * 72)

    _confirm_symbol_interactively(trading_symbol)

    sdk_product = getattr(kite, f"PRODUCT_{product}", product)

    if round_trip and product == "CNC":
        print(f"\n[1/2] Placing prerequisite 1-share CNC BUY for {trading_symbol}...")
        try:
            buy_id = str(
                kite.place_order(
                    variety=kite.VARIETY_REGULAR,
                    exchange=kite.EXCHANGE_NSE,
                    tradingsymbol=trading_symbol,
                    transaction_type=kite.TRANSACTION_TYPE_BUY,
                    quantity=1,
                    product=sdk_product,
                    order_type=kite.ORDER_TYPE_MARKET,
                    validity=kite.VALIDITY_DAY,
                )
            )
            b_status, b_hist = poll_order_history(
                kite, buy_id, stop_statuses=("COMPLETE", "REJECTED", "CANCELLED")
            )
            if b_status != "COMPLETE":
                reason = str(b_hist.get("status_message") or b_status)
                print(f"❌ Prerequisite BUY {buy_id} did not fill ({reason}). Aborting SELL test.")
                return {"status": "aborted", "buy_order_id": buy_id, "reason": reason}
            print(
                f"✅ Prerequisite BUY filled @ ₹{float(b_hist.get('average_price', cmp)):,.2f} (Order ID: {buy_id})"
            )
        except Exception as err:
            print(f"❌ Prerequisite BUY failed: {err}")
            print(f"💡 Diagnosis: {diagnose_sell_error(err)}")
            sys.exit(1)

    print(f"\nPlacing LIVE MARKET SELL: 1x {trading_symbol} ({product})...")
    try:
        sell_id = str(
            kite.place_order(
                variety=kite.VARIETY_REGULAR,
                exchange=kite.EXCHANGE_NSE,
                tradingsymbol=trading_symbol,
                transaction_type=kite.TRANSACTION_TYPE_SELL,
                quantity=1,
                product=sdk_product,
                order_type=kite.ORDER_TYPE_MARKET,
                validity=kite.VALIDITY_DAY,
            )
        )
    except Exception as err:
        print(f"\n❌ Broker rejected MARKET SELL order: {err}")
        print(f"💡 Diagnosis: {diagnose_sell_error(err)}")
        if round_trip and product == "CNC":
            print(
                f"⚠️  IMPORTANT: Your prerequisite 1-share BUY of {trading_symbol} filled! "
                "Please sell it manually in Kite UI if needed."
            )
        sys.exit(1)

    s_status, s_hist = poll_order_history(
        kite, sell_id, stop_statuses=("COMPLETE", "REJECTED", "CANCELLED")
    )
    sell_avg = float(s_hist.get("average_price", cmp) or cmp)
    if s_status != "COMPLETE":
        reason = str(s_hist.get("status_message") or s_status)
        print(f"\n❌ MARKET SELL {sell_id} status={s_status}: {reason}")
        print(f"💡 Diagnosis: {diagnose_sell_error(RuntimeError(reason))}")
        return {"status": s_status.lower(), "sell_order_id": sell_id, "reason": reason}

    print(f"✅ LIVE MARKET SELL COMPLETE! Order ID: {sell_id} @ ₹{sell_avg:,.2f}")

    if round_trip and product == "MIS":
        print(f"\n[2/2] Covering 1-share MIS short for {trading_symbol} to return flat...")
        try:
            cover_id = str(
                kite.place_order(
                    variety=kite.VARIETY_REGULAR,
                    exchange=kite.EXCHANGE_NSE,
                    tradingsymbol=trading_symbol,
                    transaction_type=kite.TRANSACTION_TYPE_BUY,
                    quantity=1,
                    product=sdk_product,
                    order_type=kite.ORDER_TYPE_MARKET,
                    validity=kite.VALIDITY_DAY,
                )
            )
            c_status, c_hist = poll_order_history(
                kite, cover_id, stop_statuses=("COMPLETE", "REJECTED", "CANCELLED")
            )
            print(
                f"✅ Cover BUY {cover_id} status={c_status} @ ₹{float(c_hist.get('average_price', cmp)):,.2f}"
            )
        except Exception as cerr:
            print(
                f"🚨 Failed to cover MIS short for {trading_symbol}: {cerr}. "
                "Please square off 1 share manually in Kite UI!"
            )

    print("\n🎉 SUCCESS: Actual live SELL execution verified on Zerodha!")
    return {"status": "complete", "sell_order_id": sell_id, "average_price": sell_avg}


def build_parser() -> argparse.ArgumentParser:
    """Builds CLI argument parser for verify_sell_live.py."""
    parser = argparse.ArgumentParser(
        description=(
            "Verify Zerodha Kite Connect API readiness and real SELL order placement "
            "(read-only preflight by default; live modes require CONFIRM_REAL_ORDER=YES)."
        )
    )
    parser.add_argument(
        "symbol",
        nargs="?",
        default=DEFAULT_TEST_SYMBOL,
        help=f"NSE trading symbol to test (default: {DEFAULT_TEST_SYMBOL}).",
    )
    parser.add_argument(
        "--mode",
        choices=("preflight", "limit-cancel", "market"),
        default=None,
        help=(
            "Execution mode: 'preflight' (read-only check), 'limit-cancel' (1-share far LIMIT SELL "
            "+ immediate cancel), or 'market' (actual 1-share MARKET SELL). "
            "Defaults to 'limit-cancel' when CONFIRM_REAL_ORDER=YES, else 'preflight'."
        ),
    )
    parser.add_argument(
        "--product",
        choices=("CNC", "MIS"),
        default=None,
        help="Kite product type: CNC (delivery) or MIS (intraday). Auto-detected if omitted.",
    )
    parser.add_argument(
        "--limit-price",
        type=float,
        default=None,
        help="Optional explicit limit price for --mode limit-cancel (default: +8%% above LTP).",
    )
    parser.add_argument(
        "--round-trip",
        action="store_true",
        help=(
            "For --mode market: buy 1 share first then sell it back (CNC) or sell 1 share then "
            "cover it back (MIS) so you return flat."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    trading_symbol = resolve_trading_symbol(args.symbol)
    env_armed = os.getenv("CONFIRM_REAL_ORDER") == "YES"
    mode = args.mode or ("limit-cancel" if env_armed else "preflight")

    if mode != "preflight":
        check_safety_guard()

    print(f"\n[Auth] Connecting to Zerodha Kite Connect for symbol: {trading_symbol}...")
    try:
        kite = get_kite_client()
    except Exception as err:
        print(f"🚨 Authentication failed: {err}")
        sys.exit(1)

    if mode == "preflight":
        run_preflight(kite=kite, trading_symbol=trading_symbol, product=args.product)
        return

    product = args.product
    if product is None:
        if mode == "market" and args.round_trip:
            product = "CNC"
        else:
            _, cnc_qty, _, _ = summarize_holdings_and_positions(kite, trading_symbol)
            product = "CNC" if cnc_qty > 0 else "MIS"
            print(
                f"[Auto-Product] Selected {product} "
                f"({'CNC holding found' if cnc_qty > 0 else 'no CNC holding found; using MIS'})."
            )

    if mode == "limit-cancel":
        run_limit_cancel(
            kite=kite,
            trading_symbol=trading_symbol,
            product=product,
            explicit_limit_price=args.limit_price,
        )
    elif mode == "market":
        run_market_sell(
            kite=kite,
            trading_symbol=trading_symbol,
            product=product,
            round_trip=args.round_trip,
        )


if __name__ == "__main__":
    main()
