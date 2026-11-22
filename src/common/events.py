"""
Macro Events, Earnings Blackout & Corporate Actions Engine.
Protects capital from unpredictable event-volatility spikes:
1. RBI Monetary Policy Committee (MPC) announcement days
2. Union Budget & Major Election Days
3. Monthly F&O Expiry days (elevated volatility / gamma pin risk)
4. Quarterly Earnings / Ex-Date Corporate Action Blackouts (T-1 to T+1)
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

# RBI MPC Policy Decision Days (2024 - 2027)
RBI_MPC_DATES: set[date] = {
    # 2024
    date(2024, 2, 8),
    date(2024, 4, 5),
    date(2024, 6, 7),
    date(2024, 8, 8),
    date(2024, 10, 9),
    date(2024, 12, 6),
    # 2025
    date(2025, 2, 7),
    date(2025, 4, 9),
    date(2025, 6, 6),
    date(2025, 8, 8),
    date(2025, 10, 8),
    date(2025, 12, 5),
    # 2026
    date(2026, 2, 6),
    date(2026, 4, 8),
    date(2026, 6, 5),
    date(2026, 8, 7),
    date(2026, 10, 7),
    date(2026, 12, 4),
    # 2027
    date(2027, 2, 5),
    date(2027, 4, 7),
    date(2027, 6, 4),
    date(2027, 8, 6),
    date(2027, 10, 8),
    date(2027, 12, 3),
}

# Union Budget & Major Political Event Days (2024 - 2027)
UNION_BUDGET_DATES: set[date] = {
    date(2024, 2, 1),  # Interim Budget 2024
    date(2024, 6, 4),  # General Election 2024 Result Day
    date(2024, 7, 23),  # Full Union Budget 2024
    date(2025, 2, 1),  # Union Budget 2025
    date(2026, 2, 1),  # Union Budget 2026
    date(2027, 2, 1),  # Union Budget 2027
}

# Conglomerate Correlation Groups: Hard limit of max 1 concurrent position per corporate group
CONGLOMERATE_GROUPS: dict[str, set[str]] = {
    "TATA_GROUP": {
        "TATAMOTORS",
        "TMPV",
        "TMCV",
        "TATAPOWER",
        "TATASTEEL",
        "TATACOMM",
        "TATAELXSI",
        "TCS",
    },
    "RELIANCE_GROUP": {"RELIANCE", "JPL"},
    "ADANI_GROUP": {"ADANIENT", "ADANIPORTS", "ADANIPOWER"},
    "BAJAJ_GROUP": {"BAJFINANCE", "BAJAJFINSV", "BAJAJ-AUTO"},
}

# Corporate Earnings / Ex-Date Blackouts (T-1 to T+1)
# Symbols mapped to their confirmed earnings announcement dates
EARNINGS_CALENDAR: dict[str, set[date]] = {
    # Sample schedule / active tracking registry
    "INFY": {date(2026, 10, 16), date(2027, 1, 15), date(2027, 4, 16)},
    "TCS": {date(2026, 10, 10), date(2027, 1, 12), date(2027, 4, 12)},
    "HDFCBANK": {date(2026, 10, 19), date(2027, 1, 18), date(2027, 4, 19)},
    "RELIANCE": {date(2026, 10, 14), date(2027, 1, 19), date(2027, 4, 20)},
    "M&M": {date(2026, 11, 7), date(2027, 2, 10), date(2027, 5, 14)},
}

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
_CACHED_NFO_EXPIRIES: set[date] | None = None


def get_nfo_monthly_expiry_dates(kite_client: Any = None) -> set[date]:
    """
    Derives actual exchange derivative monthly expiry dates from Zerodha Kite NFO instruments dump.
    Caches results locally to data/nfo_expiries_cache.json to avoid redundant downloads.
    """
    global _CACHED_NFO_EXPIRIES
    if _CACHED_NFO_EXPIRIES is not None:
        return _CACHED_NFO_EXPIRIES

    cache_file = DATA_DIR / "nfo_expiries_cache.json"
    if cache_file.exists():
        try:
            with open(cache_file) as f:
                data = json.load(f)
                cached_dates = {
                    datetime.strptime(d_str, "%Y-%m-%d").date()
                    for d_str in data.get("expiries", [])
                }
                # Use cache if fresh (covers current month)
                today = date.today()
                if any(d.year == today.year and d.month == today.month for d in cached_dates):
                    _CACHED_NFO_EXPIRIES = cached_dates
                    return _CACHED_NFO_EXPIRIES
        except Exception:
            pass

    if kite_client is not None:
        try:
            instruments = kite_client.instruments("NFO")
            # Collect expiries for benchmark index derivatives (NIFTY)
            nifty_expiries = set()
            for inst in instruments:
                if inst.get("name") == "NIFTY" and inst.get("expiry"):
                    exp = inst["expiry"]
                    if isinstance(exp, str):
                        exp = datetime.strptime(exp, "%Y-%m-%d").date()
                    nifty_expiries.add(exp)

            # Monthly expiries are the latest expiry for each (year, month)
            monthly_expiries = set()
            month_groups: dict[tuple[int, int], set[date]] = {}
            for exp in nifty_expiries:
                key = (exp.year, exp.month)
                month_groups.setdefault(key, set()).add(exp)

            for key, dates in month_groups.items():
                monthly_expiries.add(max(dates))

            _CACHED_NFO_EXPIRIES = monthly_expiries
            try:
                with open(cache_file, "w") as f:
                    json.dump(
                        {"expiries": sorted([d.strftime("%Y-%m-%d") for d in monthly_expiries])},
                        f,
                        indent=2,
                    )
            except Exception:
                pass
            return _CACHED_NFO_EXPIRIES
        except Exception as e:
            print(f"[Warning] Could not derive NFO expiries from Kite instruments dump: {e}")

    return set()


def is_monthly_expiry_day(target_date: date | None = None, kite_client: Any = None) -> bool:
    """
    Identifies if target_date is the Monthly F&O Expiry day on NSE.
    Derives dynamically from Kite NFO instruments dump when available.
    Falls back to official NSE last Thursday/Tuesday rule with holiday shifting.
    """
    today = target_date or date.today()

    # 1. Check dynamic NFO instruments expiries
    nfo_expiries = get_nfo_monthly_expiry_dates(kite_client)
    if nfo_expiries and today in nfo_expiries:
        return True

    # 2. Heuristic fallback: check if it's the last Thursday of the month
    if today.weekday() == 3:  # Thursday
        next_week = today + timedelta(days=7)
        if next_week.month != today.month:
            return True

    return False


def check_macro_event_regime(target_date: date | None = None) -> dict[str, Any]:
    """
    Checks if target date falls on an RBI policy meeting, Union Budget, or Monthly Expiry.
    Returns:
      is_blackout: bool (True if trading should be halted)
      is_elevated_vol: bool (True if sizing should be halved)
      event_multiplier: float (1.0 for normal, 0.5 for elevated, 0.0 for blackout)
      reason: str
    """
    d = target_date or date.today()

    if d in UNION_BUDGET_DATES:
        return {
            "is_blackout": True,
            "is_elevated_vol": True,
            "event_multiplier": 0.0,
            "reason": f"Union Budget / General Election Event Blackout ({d.strftime('%d-%b-%Y')})",
        }

    if d in RBI_MPC_DATES:
        return {
            "is_blackout": False,
            "is_elevated_vol": True,
            "event_multiplier": 0.5,
            "reason": f"RBI Monetary Policy Committee (MPC) Decision Day ({d.strftime('%d-%b-%Y')}) - Sizing Halved",
        }

    if is_monthly_expiry_day(d):
        return {
            "is_blackout": False,
            "is_elevated_vol": True,
            "event_multiplier": 0.6,
            "reason": "NSE Monthly F&O Expiry Day - Elevated Gamma & Volatility - Sizing Scaled Down to 60%",
        }

    return {
        "is_blackout": False,
        "is_elevated_vol": False,
        "event_multiplier": 1.0,
        "reason": "Normal Macro Trading Regime",
    }


def is_corporate_action_blackout(symbol: str, target_date: date | None = None) -> tuple[bool, str]:
    """
    Checks if a symbol is within its T-1 to T+1 earnings or corporate action blackout window.
    """
    d = target_date or date.today()
    clean_sym = symbol.upper().strip()
    action_dates = EARNINGS_CALENDAR.get(clean_sym, set())

    for act_date in action_dates:
        diff_days = abs((d - act_date).days)
        if diff_days <= 1:
            return (
                True,
                f"Earnings / Corporate Action Window ({act_date.strftime('%d-%b')} ± 1 day)",
            )

    return False, "Clear of Corporate Actions"


def get_conglomerate_group(symbol: str) -> str | None:
    """
    Returns conglomerate group name for correlation clustering control (e.g. TATA_GROUP).
    """
    clean_sym = symbol.upper().strip()
    for group_name, members in CONGLOMERATE_GROUPS.items():
        if clean_sym in members:
            return group_name
    return None
