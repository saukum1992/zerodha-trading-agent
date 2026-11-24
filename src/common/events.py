"""
Macro Events, Earnings Blackout & Corporate Actions Engine.
Protects capital from unpredictable event-volatility spikes:
1. Indian Stock Exchange (NSE / BSE) Trading Holidays & Calendar Verification
2. RBI Monetary Policy Committee (MPC) announcement days
3. Union Budget & Major Election Days
4. Monthly F&O Expiry days with exchange holiday preponement / backward-shifting
5. Corporate Earnings / Ex-Date Corporate Action Blackouts (T-1 to T+1)
6. Conglomerate correlation clustering limits
"""

import json
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Any

import pytz

IST = pytz.timezone("Asia/Kolkata")
MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)
EXCHANGE_HOLIDAYS_NSE_BSE: dict[date, str] = {
    # 2024
    date(2024, 1, 22): "Special Holiday (Ayodhya Pran Pratishtha)",
    date(2024, 1, 26): "Republic Day",
    date(2024, 3, 8): "Mahashivratri",
    date(2024, 3, 25): "Holi",
    date(2024, 3, 29): "Good Friday",
    date(2024, 4, 11): "Id-Ul-Fitr",
    date(2024, 4, 17): "Ram Navami",
    date(2024, 5, 1): "Maharashtra Day",
    date(2024, 5, 20): "General Elections",
    date(2024, 6, 17): "Bakri Id",
    date(2024, 7, 17): "Moharram",
    date(2024, 8, 15): "Independence Day",
    date(2024, 10, 2): "Mahatma Gandhi Jayanti",
    date(2024, 11, 1): "Diwali Laxmi Pujan",
    date(2024, 11, 15): "Gurunanak Jayanti",
    date(2024, 11, 20): "Maharashtra Assembly Elections",
    date(2024, 12, 25): "Christmas",
    # 2025
    date(2025, 2, 26): "Mahashivratri",
    date(2025, 3, 14): "Holi",
    date(2025, 3, 31): "Id-Ul-Fitr",
    date(2025, 4, 10): "Mahavir Jayanti",
    date(2025, 4, 14): "Dr. Ambedkar Jayanti",
    date(2025, 4, 18): "Good Friday",
    date(2025, 5, 1): "Maharashtra Day",
    date(2025, 6, 7): "Bakri Id",
    date(2025, 8, 15): "Independence Day",
    date(2025, 8, 27): "Ganesh Chaturthi",
    date(2025, 10, 2): "Mahatma Gandhi Jayanti / Dussehra",
    date(2025, 10, 21): "Diwali-Laxmi Pujan",
    date(2025, 10, 22): "Diwali Balipratipada",
    date(2025, 11, 5): "Gurunanak Jayanti",
    date(2025, 12, 25): "Christmas",
    # 2026
    date(2026, 1, 26): "Republic Day",
    date(2026, 2, 16): "Mahashivratri",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 20): "Id-Ul-Fitr",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day",
    date(2026, 5, 27): "Bakri Id",
    date(2026, 6, 26): "Moharram",
    date(2026, 8, 15): "Independence Day",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Mahatma Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 8): "Diwali Laxmi Pujan",
    date(2026, 11, 10): "Diwali Balipratipada",
    date(2026, 11, 24): "Gurunanak Jayanti",
    date(2026, 12, 25): "Christmas",
    # 2027
    date(2027, 1, 26): "Republic Day",
    date(2027, 3, 8): "Mahashivratri",
    date(2027, 3, 22): "Holi",
    date(2027, 3, 26): "Good Friday",
    date(2027, 4, 9): "Id-Ul-Fitr",
    date(2027, 4, 14): "Dr. Ambedkar Jayanti",
    date(2027, 5, 1): "Maharashtra Day",
    date(2027, 5, 17): "Bakri Id",
    date(2027, 6, 16): "Moharram",
    date(2027, 8, 15): "Independence Day",
    date(2027, 9, 4): "Ganesh Chaturthi",
    date(2027, 10, 2): "Mahatma Gandhi Jayanti",
    date(2027, 10, 9): "Dussehra",
    date(2027, 10, 29): "Diwali Laxmi Pujan",
    date(2027, 11, 14): "Gurunanak Jayanti",
    date(2027, 12, 25): "Christmas",
    # 2028
    date(2028, 1, 26): "Republic Day",
    date(2028, 2, 24): "Mahashivratri",
    date(2028, 3, 11): "Holi",
    date(2028, 4, 14): "Dr. Ambedkar Jayanti / Good Friday",
    date(2028, 5, 1): "Maharashtra Day",
    date(2028, 8, 15): "Independence Day",
    date(2028, 10, 2): "Mahatma Gandhi Jayanti",
    date(2028, 10, 18): "Diwali Laxmi Pujan",
    date(2028, 12, 25): "Christmas",
}

# Backwards compatibility alias for older imports
NSE_HOLIDAYS_2024_2027 = EXCHANGE_HOLIDAYS_NSE_BSE
MAX_SUPPORTED_CALENDAR_DATE: date = max(EXCHANGE_HOLIDAYS_NSE_BSE.keys())


def is_exchange_holiday(target_date: date) -> tuple[bool, str]:
    """
    Checks if target date is an official Indian Stock Exchange trading holiday.
    Fails closed if the calendar circular is expired.
    """
    if target_date > MAX_SUPPORTED_CALENDAR_DATE:
        return (
            True,
            f"Exchange holiday calendar expired (covered through {MAX_SUPPORTED_CALENDAR_DATE}). Circular update required (Failing closed).",
        )
    if target_date.weekday() >= 5:
        return True, "Weekend (Saturday / Sunday)"
    if target_date in EXCHANGE_HOLIDAYS_NSE_BSE:
        return True, f"Exchange Trading Holiday: {EXCHANGE_HOLIDAYS_NSE_BSE[target_date]}"
    return False, "Trading Day"


def is_market_open(current_dt: datetime | None = None) -> tuple[bool, str]:
    """
    Checks if given time (default now in IST) is within trading hours,
    not a weekend, and not an official NSE/BSE holiday.
    Returns (True, "Market is Open") or (False, reason).
    """
    now = current_dt or datetime.now(IST)
    today = now.date()

    # Check exchange holiday / calendar expiration / weekend
    is_hol, hol_reason = is_exchange_holiday(today)
    if is_hol:
        return False, hol_reason

    curr_time = now.time()
    if not (MARKET_OPEN <= curr_time <= MARKET_CLOSE):
        return (
            False,
            f"Outside operating hours ({curr_time.strftime('%H:%M:%S')} IST, Open: 09:15 - 15:30 IST)",
        )

    return True, "Market is Open"


# -----------------------------------------------------------------------------
# Macro Events: RBI MPC & Union Budget
# -----------------------------------------------------------------------------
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

UNION_BUDGET_DATES: set[date] = {
    date(2024, 2, 1),
    date(2024, 6, 4),
    date(2024, 7, 23),
    date(2025, 2, 1),
    date(2026, 2, 1),
    date(2027, 2, 1),
    date(2028, 2, 1),
}

# -----------------------------------------------------------------------------
# Conglomerate Correlation Groups
# -----------------------------------------------------------------------------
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
        "TATACONSUM",
        "TRENT",
        "TITAN",
    },
    "RELIANCE_GROUP": {"RELIANCE", "JPL"},
    "ADANI_GROUP": {"ADANIENT", "ADANIPORTS", "ADANIPOWER", "ADANIGREEN"},
    "BAJAJ_GROUP": {"BAJFINANCE", "BAJAJFINSV", "BAJAJ-AUTO"},
}

# -----------------------------------------------------------------------------
# Corporate Earnings / Ex-Date Blackouts (T-1 to T+1) — Dynamic Runtime Engine
# -----------------------------------------------------------------------------
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"


def get_corporate_actions_file(mode: str | None = None) -> Path:
    """
    Returns mode-isolated corporate actions cache file to prevent cache contamination
    between LIVE capital execution and PAPER/TEST offline simulations.
    """
    from src.common import config

    m = (mode or getattr(config, "TRADING_MODE", "PAPER")).lower().strip()
    if m == "live":
        return DATA_DIR / "corporate_actions_calendar_live.json"
    elif m == "test":
        return DATA_DIR / "corporate_actions_calendar_test.json"
    else:
        return DATA_DIR / "corporate_actions_calendar_paper.json"


CORPORATE_ACTIONS_FILE = get_corporate_actions_file()
_CACHED_NFO_EXPIRIES: set[date] | None = None
_CACHED_CORP_CALENDARS: dict[str, dict[str, Any]] = {}

# Baseline corporate actions schedule (used strictly as seed / offline test fixture)
BASELINE_EVENT_FIXTURE_SCHEDULE: dict[str, list[dict[str, str]]] = {
    "M&M": [
        {"date": "2026-11-07", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-10", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
        {"date": "2027-05-14", "type": "EARNINGS", "desc": "Q4 FY27 Financial Results & Dividend"},
        {
            "date": "2027-07-09",
            "type": "DIVIDEND",
            "desc": "Final Dividend - Rs 21.10 per share (Ex-Date)",
        },
    ],
    "HEROMOTOCO": [
        {"date": "2026-11-12", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-09", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
        {"date": "2027-05-08", "type": "EARNINGS", "desc": "Q4 FY27 Financial Results"},
    ],
    "MOTHERSON": [
        {"date": "2026-11-14", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-12", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "SUNDRMFAST": [
        {"date": "2026-11-04", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-05", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "KPITTECH": [
        {"date": "2026-10-28", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-29", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "BHARATFORG": [
        {"date": "2026-11-14", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-13", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "TMPV": [
        {"date": "2026-11-08", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-02", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "TMCV": [
        {"date": "2026-11-08", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-02", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "TATAMOTORS": [
        {"date": "2026-11-08", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-02", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "WIPRO": [
        {"date": "2026-10-17", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-16", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "TATAELXSI": [
        {"date": "2026-10-10", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-14", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "INFY": [
        {"date": "2026-10-16", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {
            "date": "2026-10-28",
            "type": "DIVIDEND",
            "desc": "Interim Dividend - Rs 21.50 per share (Ex-Date)",
        },
        {"date": "2027-01-15", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
        {"date": "2027-04-16", "type": "EARNINGS", "desc": "Q4 FY27 Financial Results"},
    ],
    "TCS": [
        {"date": "2026-10-10", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {
            "date": "2026-10-18",
            "type": "DIVIDEND",
            "desc": "Interim Dividend - Rs 10.00 per share (Ex-Date)",
        },
        {"date": "2027-01-12", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
        {"date": "2027-04-12", "type": "EARNINGS", "desc": "Q4 FY27 Financial Results"},
    ],
    "SBIN": [
        {"date": "2026-11-08", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-06", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "JSFB": [
        {"date": "2026-10-24", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-23", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "HDFCBANK": [
        {"date": "2026-10-19", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-18", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
        {"date": "2027-04-19", "type": "EARNINGS", "desc": "Q4 FY27 Financial Results"},
    ],
    "ICICIBANK": [
        {"date": "2026-10-26", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-25", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "AXISBANK": [
        {"date": "2026-10-17", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-21", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "POWERGRID": [
        {"date": "2026-11-06", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-05", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "IOC": [
        {"date": "2026-10-28", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-29", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "RELIANCE": [
        {"date": "2026-10-14", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-19", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
        {"date": "2027-04-20", "type": "EARNINGS", "desc": "Q4 FY27 Financial Results"},
    ],
    "NTPC": [
        {"date": "2026-10-24", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-28", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "TATAPOWER": [
        {"date": "2026-11-06", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-09", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "ONGC": [
        {"date": "2026-11-11", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-11", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "ITC": [
        {"date": "2026-10-24", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-30", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "HINDUNILVR": [
        {"date": "2026-10-23", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-22", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "TATASTEEL": [
        {"date": "2026-11-06", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-04", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "JSWSTEEL": [
        {"date": "2026-10-25", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-24", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "HINDALCO": [
        {"date": "2026-11-11", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-12", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "JPL": [
        {"date": "2026-10-14", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-19", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "BHARTIARTL": [
        {"date": "2026-10-28", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-02-03", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "INDUSTOWER": [
        {"date": "2026-10-24", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-27", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
    "TATACOMM": [
        {"date": "2026-10-17", "type": "EARNINGS", "desc": "Q2 FY27 Financial Results"},
        {"date": "2027-01-20", "type": "EARNINGS", "desc": "Q3 FY27 Financial Results"},
    ],
}


class CorporateActionCalendar:
    """
    Authoritative Corporate Actions & Earnings Registry.
    Queries official NSE endpoints at runtime covering:
      1. Board meetings (Earnings, Financial Results, Dividend Consideration)
      2. Corporate Actions (Ex-dates for Dividends, Splits, Bonus Issues, Rights)
    Validates timestamps, isolates cache files by trading mode, and strictly FAILS CLOSED
    if external feeds are unavailable in LIVE mode (strictly rejecting offline baseline fixtures).
    """

    MAX_CALENDAR_AGE_DAYS: int = 30
    VALID_SOURCES_LIVE: set[str] = {
        "NSE_OFFICIAL_API",
        "NSE_CORPORATE_ACTIONS_OFFICIAL",
        "EXCHANGE_OFFICIAL",
        "EXCHANGE_OFFICIAL_API",
    }
    VALID_SOURCES_SIMULATION: set[str] = VALID_SOURCES_LIVE | {
        "BASELINE_FIXTURE_OFFLINE",
    }
    VALID_SOURCES: set[str] = VALID_SOURCES_SIMULATION

    @classmethod
    def fetch_from_nse(
        cls, watchlist: list[str], mode: str | None = None
    ) -> tuple[bool, dict[str, Any], str]:
        """
        Fetches upcoming corporate actions and board meetings directly from official NSE endpoints:
          - Board Meetings: /api/corporate-board-meetings?index=equities (Earnings / Financial Results)
          - Corporate Actions: /api/corporates-corporateActions?index=equities (Dividends, Splits, Bonuses, Rights ex-dates)
        """
        import requests

        symbols_set = {s.upper().strip() for s in watchlist}
        symbols_data: dict[str, Any] = {
            s: {
                "status": "VALID",
                "events": (
                    list(BASELINE_EVENT_FIXTURE_SCHEDULE.get(s, []))
                    if (mode or "").upper() != "LIVE"
                    else []
                ),
            }
            for s in symbols_set
        }

        from src.common.data_loader import SYMBOL_ALIASES

        for alias, target in SYMBOL_ALIASES.items():
            if target in symbols_set and alias not in symbols_data:
                symbols_data[alias] = symbols_data[target]

        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "application/json, text/plain, */*",
            }
        )

        bm_ok = False
        ca_ok = False
        fetch_errors = []

        try:
            # Prime session cookies
            try:
                session.get("https://www.nseindia.com", timeout=6)
            except Exception as e:
                fetch_errors.append(f"Cookie priming failed: {e}")

            # 1. Fetch Board Meetings (Earnings / Financial Results / Dividend Consideration)
            try:
                bm_resp = session.get(
                    "https://www.nseindia.com/api/corporate-board-meetings?index=equities",
                    timeout=6,
                )
                if bm_resp.status_code == 200:
                    raw_bm = bm_resp.json()
                    bm_list = raw_bm if isinstance(raw_bm, list) else raw_bm.get("data", [])
                    if isinstance(bm_list, list):
                        bm_ok = True
                        for item in bm_list:
                            sym = str(item.get("symbol", "")).upper().strip()
                            if sym in symbols_data:
                                meeting_date = item.get("meetingDate", "")
                                purpose = item.get("purpose", "Board Meeting")
                                if meeting_date:
                                    try:
                                        parsed_d = datetime.strptime(
                                            meeting_date, "%d-%b-%Y"
                                        ).strftime("%Y-%m-%d")
                                    except Exception:
                                        parsed_d = meeting_date
                                    p_up = purpose.upper()
                                    evt_type = (
                                        "EARNINGS"
                                        if ("RESULT" in p_up or "FINANCIAL" in p_up)
                                        else "BOARD_MEETING"
                                    )
                                    symbols_data[sym]["events"].append(
                                        {"date": parsed_d, "type": evt_type, "desc": purpose}
                                    )
                else:
                    fetch_errors.append(f"Board meetings HTTP {bm_resp.status_code}")
            except Exception as e:
                fetch_errors.append(f"Board meetings fetch error: {e}")

            # 2. Fetch Corporate Actions (Ex-Dates for Dividends, Splits, Bonus, Rights)
            try:
                ca_resp = session.get(
                    "https://www.nseindia.com/api/corporates-corporateActions?index=equities",
                    timeout=6,
                )
                if ca_resp.status_code == 200:
                    raw_ca = ca_resp.json()
                    ca_list = raw_ca if isinstance(raw_ca, list) else raw_ca.get("data", [])
                    if isinstance(ca_list, list):
                        ca_ok = True
                        for item in ca_list:
                            sym = str(item.get("symbol", "")).upper().strip()
                            if sym in symbols_data:
                                ex_date = item.get("exDate", "") or item.get("ex_date", "")
                                purpose = item.get("purpose", "") or item.get(
                                    "subject", "Corporate Action"
                                )
                                if ex_date:
                                    try:
                                        parsed_d = datetime.strptime(ex_date, "%d-%b-%Y").strftime(
                                            "%Y-%m-%d"
                                        )
                                    except Exception:
                                        try:
                                            parsed_d = datetime.strptime(
                                                ex_date, "%d-%m-%Y"
                                            ).strftime("%Y-%m-%d")
                                        except Exception:
                                            parsed_d = ex_date
                                    p_up = purpose.upper()
                                    if "SPLIT" in p_up or "SUB-DIVISION" in p_up:
                                        evt_type = "SPLIT"
                                    elif "BONUS" in p_up:
                                        evt_type = "BONUS"
                                    elif "DIVIDEND" in p_up:
                                        evt_type = "DIVIDEND"
                                    elif "RIGHT" in p_up:
                                        evt_type = "RIGHTS"
                                    elif "BUYBACK" in p_up:
                                        evt_type = "BUYBACK"
                                    else:
                                        evt_type = "CORPORATE_ACTION"
                                    symbols_data[sym]["events"].append(
                                        {"date": parsed_d, "type": evt_type, "desc": purpose}
                                    )
                else:
                    fetch_errors.append(f"Corporate actions HTTP {ca_resp.status_code}")
            except Exception as e:
                fetch_errors.append(f"Corporate actions fetch error: {e}")

            # If both endpoints failed, fail closed
            if not bm_ok and not ca_ok:
                err_summary = (
                    "; ".join(fetch_errors) or "All NSE corporate action endpoints unreachable"
                )
                return False, {}, f"Failed to fetch live corporate actions from NSE ({err_summary})"

            # Deduplicate events for each symbol by (date, type, desc)
            for sym, data_entry in symbols_data.items():
                evts = data_entry.get("events", [])
                seen_events = set()
                deduped = []
                for ev in evts:
                    key = (ev.get("date"), ev.get("type"), ev.get("desc"))
                    if key not in seen_events:
                        seen_events.add(key)
                        deduped.append(ev)
                data_entry["events"] = deduped

            now_ist = datetime.now(pytz.timezone("Asia/Kolkata"))
            cal = {
                "meta": {
                    "source": "NSE_OFFICIAL_API",
                    "endpoints": [
                        "https://www.nseindia.com/api/corporate-board-meetings?index=equities",
                        "https://www.nseindia.com/api/corporates-corporateActions?index=equities",
                    ],
                    "fetch_timestamp": now_ist.isoformat(),
                    "last_updated": now_ist.date().strftime("%Y-%m-%d"),
                    "status": "VALID",
                    "active_symbols_count": len(symbols_data),
                    "covered_categories": [
                        "EARNINGS_BOARD_MEETINGS",
                        "DIVIDENDS_EX_DATE",
                        "SPLITS_EX_DATE",
                        "BONUS_EX_DATE",
                        "RIGHTS_EX_DATE",
                    ],
                    "description": "Live corporate action and board meeting calendar fetched directly from official NSE API.",
                },
                "symbols": symbols_data,
            }

            target_file = get_corporate_actions_file(mode)
            try:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                with open(target_file, "w", encoding="utf-8") as f:
                    json.dump(cal, f, indent=2)
            except Exception:
                pass

            return True, cal, "Successfully fetched live corporate actions and ex-dates from NSE."
        except Exception as e:
            return False, {}, f"Failed to fetch live corporate actions from NSE: {e}"
        finally:
            try:
                session.close()
            except Exception:
                pass

    @classmethod
    def build_baseline_fixture(
        cls, watchlist: list[str] | None = None, mode: str | None = None
    ) -> dict[str, Any]:
        """
        Builds a baseline fixture calendar for offline simulation / testing.
        Explicitly labeled BASELINE_FIXTURE_OFFLINE to prevent source misrepresentation.
        Strictly prohibited when TRADING_MODE == 'LIVE'.
        """
        global _CACHED_CORP_CALENDARS
        from src.common import config

        active_mode = (mode or getattr(config, "TRADING_MODE", "PAPER")).upper()
        if active_mode == "LIVE":
            raise PermissionError(
                "Security Veto: BASELINE_FIXTURE_OFFLINE is strictly prohibited in LIVE trading mode. Authoritative exchange feeds are required."
            )

        if watchlist is None:
            watchlist = config.load_watchlist_from_file()

        symbols_map: dict[str, Any] = {}
        for sym in watchlist:
            clean_sym = sym.upper().strip()
            events = BASELINE_EVENT_FIXTURE_SCHEDULE.get(clean_sym, [])
            symbols_map[clean_sym] = {
                "status": "VALID",
                "events": list(events),
            }

        from src.common.data_loader import SYMBOL_ALIASES

        for alias, target in SYMBOL_ALIASES.items():
            if target in symbols_map and alias not in symbols_map:
                symbols_map[alias] = symbols_map[target]

        cal = {
            "meta": {
                "source": "BASELINE_FIXTURE_OFFLINE",
                "last_updated": date.today().strftime("%Y-%m-%d"),
                "status": "VALID",
                "mode": active_mode,
                "generated_from": "stocks.md",
                "active_symbols_count": len(symbols_map),
                "description": "Baseline corporate actions fixture for offline simulation and test execution.",
            },
            "symbols": symbols_map,
        }

        target_file = get_corporate_actions_file(active_mode)
        try:
            target_file.parent.mkdir(parents=True, exist_ok=True)
            with open(target_file, "w", encoding="utf-8") as f:
                json.dump(cal, f, indent=2)
        except Exception:
            pass

        _CACHED_CORP_CALENDARS[active_mode] = cal
        return cal

    @classmethod
    def load_calendar(cls, mode: str | None = None, force_reload: bool = False) -> dict[str, Any]:
        """
        Loads the corporate action calendar with strict mode isolation:
        1. Checks in-memory cache for active mode.
        2. Checks mode-specific disk cache file (e.g. corporate_actions_calendar_live.json).
        3. In LIVE mode: Queries official NSE endpoints (board meetings + corporate actions ex-dates).
           Strictly FAILS CLOSED if external feed fails; NEVER falls back to baseline fixture.
        4. In TEST/PAPER mode: Attempts NSE fetch, falls back to baseline fixture if offline.
        """
        global _CACHED_CORP_CALENDARS
        from src.common import config

        active_mode = (mode or getattr(config, "TRADING_MODE", "PAPER")).upper()
        today_str = date.today().strftime("%Y-%m-%d")

        # 1. In-memory mode-isolated cache
        if active_mode in _CACHED_CORP_CALENDARS and not force_reload:
            cached_cal = _CACHED_CORP_CALENDARS[active_mode]
            cached_meta = cached_cal.get("meta", {})
            is_valid, _ = cls.validate_metadata(cached_meta, mode=active_mode)
            if (
                is_valid
                and cached_meta.get("last_updated") == today_str
                and cached_meta.get("status") == "VALID"
            ):
                return cached_cal

        # 2. Disk mode-isolated cache file
        target_file = get_corporate_actions_file(active_mode)
        if target_file.exists() and not force_reload:
            try:
                with open(target_file, encoding="utf-8") as f:
                    cal = json.load(f)
                    if isinstance(cal, dict) and cal.get("meta", {}).get("status") == "VALID":
                        meta = cal.get("meta", {})
                        is_valid, _ = cls.validate_metadata(meta, mode=active_mode)
                        if is_valid:
                            _CACHED_CORP_CALENDARS[active_mode] = cal
                            return cal
            except Exception:
                pass

        # 3. Attempt authoritative fetch from official NSE API
        stocks = config.load_watchlist_from_file()
        is_live = active_mode == "LIVE"

        success, nse_cal, reason = cls.fetch_from_nse(stocks, mode=active_mode)
        if success:
            _CACHED_CORP_CALENDARS[active_mode] = nse_cal
            return nse_cal

        if is_live:
            # LIVE MODE: Strictly FAIL CLOSED if exchange feed cannot be verified
            print(
                f"[RMS BLOCKED] {reason}. Failing closed to prevent unmonitored risk in LIVE mode."
            )
            failed_cal = {
                "meta": {
                    "source": "FAILED",
                    "status": "FAILED",
                    "last_updated": None,
                    "reason": reason,
                },
                "symbols": {},
            }
            _CACHED_CORP_CALENDARS[active_mode] = failed_cal
            return failed_cal

        # TEST / PAPER simulation mode: Fallback to baseline fixture
        return cls.build_baseline_fixture(stocks, mode=active_mode)

    @classmethod
    def validate_metadata(
        cls,
        meta: dict[str, Any],
        as_of_date: date | None = None,
        target_date: date | None = None,
        mode: str | None = None,
    ) -> tuple[bool, str]:
        """
        Validates calendar source and freshness against maximum allowed age.
        Strictly rejects BASELINE_FIXTURE_OFFLINE in LIVE mode.
        Fails closed if source is unapproved or calendar is stale.
        """
        from src.common import config

        active_mode = (mode or getattr(config, "TRADING_MODE", "PAPER")).upper()
        source = meta.get("source", "")

        if active_mode == "LIVE":
            if source == "BASELINE_FIXTURE_OFFLINE":
                return (
                    False,
                    "Security Veto: 'BASELINE_FIXTURE_OFFLINE' calendar is strictly prohibited in LIVE trading mode. Authoritative live exchange data required.",
                )
            if source not in cls.VALID_SOURCES_LIVE:
                return (
                    False,
                    f"Invalid or untrusted corporate actions source for LIVE mode: '{source}'. Approved sources: {cls.VALID_SOURCES_LIVE}.",
                )
        else:
            if source not in cls.VALID_SOURCES_SIMULATION:
                return (
                    False,
                    f"Invalid or untrusted corporate actions source: '{source}'. Approved sources: {cls.VALID_SOURCES_SIMULATION}.",
                )

        last_updated_str = meta.get("last_updated", "")
        if not last_updated_str:
            return (
                False,
                "Corporate action calendar missing 'last_updated' timestamp. Failing closed.",
            )

        try:
            last_updated_date = datetime.strptime(last_updated_str, "%Y-%m-%d").date()
        except Exception:
            return (
                False,
                f"Corporate action calendar has invalid 'last_updated' format: '{last_updated_str}'. Failing closed.",
            )

        ref_date = as_of_date or target_date or date.today()
        age_days = (ref_date - last_updated_date).days
        if age_days > cls.MAX_CALENDAR_AGE_DAYS:
            return (
                False,
                f"Corporate action calendar is STALE ({age_days} days old > {cls.MAX_CALENDAR_AGE_DAYS} days max). Failing closed until updated.",
            )
        if age_days < -1:
            return (
                False,
                f"Corporate action calendar has future 'last_updated' date ({last_updated_date}). Failing closed.",
            )

        return True, "Metadata valid and fresh."

    @classmethod
    def get_symbol_events(
        cls,
        symbol: str,
        as_of_date: date | None = None,
        mode: str | None = None,
    ) -> tuple[str, list[dict[str, Any]], str]:
        """
        Retrieves events for symbol after strictly validating calendar metadata freshness.
        Returns:
            (status: "VALID" | "FAILED", events: list of event dicts, reason: str)
        """
        cal = cls.load_calendar(mode=mode)
        meta = cal.get("meta", {})
        is_meta_valid, meta_reason = cls.validate_metadata(
            meta, as_of_date=as_of_date or date.today(), mode=mode
        )
        if not is_meta_valid:
            return "FAILED", [], meta_reason

        symbols = cal.get("symbols", {})
        clean_sym = symbol.upper().strip()

        # Check direct symbol or known alias
        from src.common.data_loader import SYMBOL_ALIASES

        resolved_sym = SYMBOL_ALIASES.get(clean_sym, clean_sym)

        sym_data = symbols.get(clean_sym) or symbols.get(resolved_sym)
        if sym_data and sym_data.get("status") == "VALID":
            return "VALID", sym_data.get("events", []), "Authoritative corporate actions verified."

        # If not in maintained calendar, fail closed
        return (
            "FAILED",
            [],
            f"Corporate action / earnings calendar unverified or unavailable for {clean_sym}. Failing closed.",
        )


def get_theoretical_monthly_expiry(year: int, month: int) -> date:
    """
    Computes official NSE monthly equity derivative expiry for a given year & month.
    SEBI/NSE Rule: Last Thursday of the expiry month.
    Holiday Preponement Rule: If the last Thursday is an exchange holiday or weekend,
    expiry shifts backward day-by-day (to Wednesday, Tuesday, etc.) until a valid
    trading day is reached.
    """
    # 1. Start from the last day of the month
    if month == 12:
        next_month_first = date(year + 1, 1, 1)
    else:
        next_month_first = date(year, month + 1, 1)
    last_day = next_month_first - timedelta(days=1)

    # 2. Find the last Thursday (weekday == 3)
    offset = (last_day.weekday() - 3) % 7
    last_thursday = last_day - timedelta(days=offset)

    # 3. Apply holiday shift rule: step backward until finding a valid trading day
    candidate = last_thursday
    while candidate.month == month:
        is_hol, _ = is_exchange_holiday(candidate)
        if not is_hol:
            return candidate
        candidate -= timedelta(days=1)

    return last_thursday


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
                    datetime.strptime(d, "%Y-%m-%d").date() for d in data.get("expiries", [])
                }
                if cached_dates:
                    _CACHED_NFO_EXPIRIES = cached_dates
                    return _CACHED_NFO_EXPIRIES
        except Exception:
            pass

    if kite_client is not None:
        try:
            instruments = kite_client.instruments("NFO")
            nifty_expiries = set()
            for inst in instruments:
                if inst.get("name") == "NIFTY" and inst.get("expiry"):
                    exp = inst["expiry"]
                    if isinstance(exp, str):
                        exp = datetime.strptime(exp, "%Y-%m-%d").date()
                    nifty_expiries.add(exp)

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

    # Theoretical fallback with holiday shifting for 2024-2028
    fallback_expiries = set()
    current_year = date.today().year
    for y in range(current_year - 1, current_year + 2):
        for m in range(1, 13):
            fallback_expiries.add(get_theoretical_monthly_expiry(y, m))
    _CACHED_NFO_EXPIRIES = fallback_expiries
    return _CACHED_NFO_EXPIRIES


def is_monthly_expiry_day(target_date: date | None = None, kite_client: Any = None) -> bool:
    """
    Identifies if target_date is the Monthly F&O Expiry day on NSE.
    Derives dynamically from Kite NFO instruments dump when available.
    Falls back to official NSE last Thursday rule with holiday shifting.
    """
    today = target_date or date.today()

    # 1. Check dynamic NFO instruments expiries
    nfo_expiries = get_nfo_monthly_expiry_dates(kite_client)
    if nfo_expiries and today in nfo_expiries:
        return True

    # 2. Strict theoretical calculation with holiday backward-shifting
    theoretical_expiry = get_theoretical_monthly_expiry(today.year, today.month)
    return today == theoretical_expiry


def check_macro_event_regime(target_date: date | None = None) -> dict[str, Any]:
    """
    Checks if target date falls on an RBI policy meeting, Union Budget, or Monthly Expiry.
    Fails closed if holiday calendar is expired.
    """
    d = target_date or date.today()

    if d > MAX_SUPPORTED_CALENDAR_DATE:
        return {
            "is_blackout": True,
            "is_elevated_vol": True,
            "event_multiplier": 0.0,
            "reason": f"Exchange holiday calendar expired on {MAX_SUPPORTED_CALENDAR_DATE}. Failing closed until calendar circular is updated.",
        }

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


def is_corporate_action_blackout(
    symbol: str, target_date: date | None = None, mode: str | None = None
) -> tuple[bool, str, str]:
    """
    Checks if a symbol is within its T-1 to T+1 earnings or corporate action blackout window.
    Sourced from maintained CorporateActionCalendar.
    Returns:
        (is_blackout: bool, status: "VALID" | "FAILED", reason: str)
    Fails closed if the symbol's corporate action calendar is unverified or missing.
    """
    d = target_date or date.today()
    clean_sym = symbol.upper().strip()

    status, events, meta_reason = CorporateActionCalendar.get_symbol_events(
        clean_sym, as_of_date=date.today(), mode=mode
    )
    if status != "VALID":
        return (
            False,
            "FAILED",
            meta_reason,
        )

    for event in events:
        raw_date = event.get("date")
        if not raw_date:
            continue
        if isinstance(raw_date, str):
            act_date = datetime.strptime(raw_date, "%Y-%m-%d").date()
        else:
            act_date = raw_date

        diff_days = abs((d - act_date).days)
        if diff_days <= 1:
            desc = event.get("desc", event.get("type", "Corporate Action"))
            return (
                True,
                "VALID",
                f"{desc} ({act_date.strftime('%d-%b-%Y')} ± 1 day)",
            )

    return False, "VALID", "Clear of Corporate Actions"


def get_conglomerate_group(symbol: str) -> str | None:
    """
    Returns conglomerate group name for correlation clustering control (e.g. TATA_GROUP).
    """
    clean_sym = symbol.upper().strip()
    for group_name, members in CONGLOMERATE_GROUPS.items():
        if clean_sym in members:
            return group_name
    return None
