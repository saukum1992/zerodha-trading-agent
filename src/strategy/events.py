"""
Macro Events, Earnings Blackout & Corporate Actions Engine.
Protects capital from unpredictable event-volatility spikes:
1. RBI Monetary Policy Committee (MPC) announcement days
2. Union Budget & Major Election Days
3. Monthly F&O Expiry days (elevated volatility / gamma pin risk)
4. Quarterly Earnings / Ex-Date Corporate Action Blackouts (T-1 to T+1)
"""

from datetime import date, datetime, timedelta
from typing import Dict, Any, Tuple, Optional, Set

# RBI MPC Policy Decision Days (2024 - 2027)
RBI_MPC_DATES: Set[date] = {
    # 2024
    date(2024, 2, 8), date(2024, 4, 5), date(2024, 6, 7),
    date(2024, 8, 8), date(2024, 10, 9), date(2024, 12, 6),
    # 2025
    date(2025, 2, 7), date(2025, 4, 9), date(2025, 6, 6),
    date(2025, 8, 8), date(2025, 10, 8), date(2025, 12, 5),
    # 2026
    date(2026, 2, 6), date(2026, 4, 8), date(2026, 6, 5),
    date(2026, 8, 7), date(2026, 10, 7), date(2026, 12, 4),
    # 2027
    date(2027, 2, 5), date(2027, 4, 7), date(2027, 6, 4),
    date(2027, 8, 6), date(2027, 10, 8), date(2027, 12, 3),
}

# Union Budget & Major Political Event Days (2024 - 2027)
UNION_BUDGET_DATES: Set[date] = {
    date(2024, 2, 1),   # Interim Budget 2024
    date(2024, 6, 4),   # General Election 2024 Result Day
    date(2024, 7, 23),  # Full Union Budget 2024
    date(2025, 2, 1),   # Union Budget 2025
    date(2026, 2, 1),   # Union Budget 2026
    date(2027, 2, 1),   # Union Budget 2027
}

# Conglomerate Correlation Groups: Hard limit of max 1 concurrent position per corporate group
CONGLOMERATE_GROUPS: Dict[str, Set[str]] = {
    "TATA_GROUP": {"TATAMOTORS", "TMPV", "TMCV", "TATAPOWER", "TATASTEEL", "TATACOMM", "TATAELXSI", "TCS"},
    "RELIANCE_GROUP": {"RELIANCE", "JPL"},
    "ADANI_GROUP": {"ADANIENT", "ADANIPORTS", "ADANIPOWER"},
    "BAJAJ_GROUP": {"BAJFINANCE", "BAJAJFINSV", "BAJAJ-AUTO"},
}

# Corporate Earnings / Ex-Date Blackouts (T-1 to T+1)
# Symbols mapped to their confirmed earnings announcement dates
EARNINGS_CALENDAR: Dict[str, Set[date]] = {
    # Sample schedule / active tracking registry
    "INFY": {date(2026, 10, 16), date(2027, 1, 15), date(2027, 4, 16)},
    "TCS": {date(2026, 10, 10), date(2027, 1, 12), date(2027, 4, 12)},
    "HDFCBANK": {date(2026, 10, 19), date(2027, 1, 18), date(2027, 4, 19)},
    "RELIANCE": {date(2026, 10, 14), date(2027, 1, 19), date(2027, 4, 20)},
    "M&M": {date(2026, 11, 7), date(2027, 2, 10), date(2027, 5, 14)},
}

def is_monthly_expiry_day(target_date: Optional[date] = None) -> bool:
    """
    Identifies if today is the Monthly F&O Expiry day on NSE.
    Monthly contracts expire on the last Thursday of the calendar month.
    """
    today = target_date or date.today()
    if today.weekday() != 3:  # 3 = Thursday
        return False
    # Check if this Thursday is the last Thursday of the month
    next_week = today + timedelta(days=7)
    return next_week.month != today.month

def check_macro_event_regime(target_date: Optional[date] = None) -> Dict[str, Any]:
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
            "reason": f"Union Budget / General Election Event Blackout ({d.strftime('%d-%b-%Y')})"
        }

    if d in RBI_MPC_DATES:
        return {
            "is_blackout": False,
            "is_elevated_vol": True,
            "event_multiplier": 0.5,
            "reason": f"RBI Monetary Policy Committee (MPC) Decision Day ({d.strftime('%d-%b-%Y')}) - Sizing Halved"
        }

    if is_monthly_expiry_day(d):
        return {
            "is_blackout": False,
            "is_elevated_vol": True,
            "event_multiplier": 0.6,
            "reason": f"NSE Monthly F&O Expiry Day - Elevated Gamma & Volatility - Sizing Scaled Down to 60%"
        }

    return {
        "is_blackout": False,
        "is_elevated_vol": False,
        "event_multiplier": 1.0,
        "reason": "Normal Macro Trading Regime"
    }

def is_corporate_action_blackout(symbol: str, target_date: Optional[date] = None) -> Tuple[bool, str]:
    """
    Checks if a symbol is within its T-1 to T+1 earnings or corporate action blackout window.
    """
    d = target_date or date.today()
    clean_sym = symbol.upper().strip()
    action_dates = EARNINGS_CALENDAR.get(clean_sym, set())

    for act_date in action_dates:
        diff_days = abs((d - act_date).days)
        if diff_days <= 1:
            return True, f"Earnings / Corporate Action Window ({act_date.strftime('%d-%b')} ± 1 day)"

    return False, "Clear of Corporate Actions"

def get_conglomerate_group(symbol: str) -> Optional[str]:
    """
    Returns conglomerate group name for correlation clustering control (e.g. TATA_GROUP).
    """
    clean_sym = symbol.upper().strip()
    for group_name, members in CONGLOMERATE_GROUPS.items():
        if clean_sym in members:
            return group_name
    return None
