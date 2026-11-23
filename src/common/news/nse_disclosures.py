import re
import threading
import time
from datetime import datetime
from typing import Any

import pytz
import requests

IST = pytz.timezone("Asia/Kolkata")

# -----------------------------------------------------------------------------
# Regulatory Risk Keywords & Red Flag Classifiers (SEBI / Exchange LODR)
# -----------------------------------------------------------------------------
CRITICAL_RED_FLAG_PATTERNS = [
    # Regulatory, Enforcement & Criminal Actions
    (
        r"\b(sebi|enforcement directorate|e\.d\.|cbi|income tax|sfio)\b.*\b(search|raid|seizure|summons|investigation)\b",
        "Regulatory Search / Raid / Investigation",
    ),
    (
        r"\b(show[\s-]cause notice|adjudication order|penalty imposed|penal action|regulatory restriction)\b",
        "Regulatory Show-Cause Notice / Penalty",
    ),
    (
        r"\b(restraint order|debarred|prohibited from securities market|trading suspension)\b",
        "SEBI / Exchange Debarment / Trading Suspension",
    ),
    # Corporate Governance & Key Management Resignations
    (
        r"\bresignation of (statutory auditor|chief financial officer|cfo|chief executive officer|ceo|managing director|independent director)\b",
        "Key Management / Auditor Resignation",
    ),
    (
        r"\b(statutory auditor|auditor).*\b(resigned|resignation|material reasons|adverse remarks|disclaimer of opinion)\b",
        "Auditor Resignation / Adverse Audit Remarks",
    ),
    # Insolvency, Bankruptcy & Debt Default
    (
        r"\b(nclt|insolvency|cirp|ibc|bankruptcy|insolvency resolution process)\b.*\b(admitted|petition|filed|initiated)\b",
        "Insolvency / NCLT CIRP Proceedings",
    ),
    (
        r"\b(default in (payment|redemption)|delay in servicing debt|debt default|interest default)\b",
        "Debt / Interest Default",
    ),
    (
        r"\b(downgrade|downgraded).*\b(default|rating d|junk)\b",
        "Credit Rating Downgraded to Default (D)",
    ),
    # Operational Catastrophe & Forensic Accounting
    (
        r"\b(forensic audit|special audit|accounting fraud|misappropriation of funds)\b",
        "Forensic Audit / Accounting Irregularity",
    ),
    (
        r"\b(closure of plant|labor strike|labour strike|workers[\s']*\s*strike|strike action|work stoppage|lock[\s-]out|factory shutdown|pollution control board order)\b",
        "Factory Shutdown / Labor Strike / Environmental Order",
    ),
]

CAUTION_FLAG_PATTERNS = [
    (
        r"\b(scheme of arrangement|demerger|amalgamation|restructuring|capital reduction)\b",
        "Demerger / Scheme of Arrangement",
    ),
    (
        r"\b(credit rating|rating agency).*\b(downgrade|downgraded|negative outlook|watch with negative implications)\b",
        "Credit Rating Downgrade / Negative Outlook",
    ),
    (
        r"\b(invocation of pledge|encumbrance|promoter share pledge)\b",
        "Promoter Share Pledge Invocation",
    ),
    (
        r"\b(termination of (contract|agreement)|cancellation of order|dispute|arbitration)\b",
        "Contract Termination / Major Dispute",
    ),
]

POSITIVE_CATALYST_PATTERNS = [
    (
        r"\b(receipt of (order|contract|work order|purchase order)|awarded (order|contract)|bagged (order|contract)|letter of award|loa)\b",
        "Major Order / Contract Win",
    ),
    (
        r"\b(declaration of dividend|interim dividend|special dividend|bonus shares|bonus issue|stock split|sub[\s-]division)\b",
        "Dividend / Bonus / Stock Split",
    ),
    (
        r"\b(credit rating|rating agency).*\b(upgrade|upgraded|positive outlook)\b",
        "Credit Rating Upgrade",
    ),
    (
        r"\b(relief from|exonerated|dismissed|favorable order|clean chit)\b",
        "Favorable Regulatory / Legal Relief",
    ),
]


class NSEDisclosureFetcher:
    """
    Direct Real-Time Regulatory Disclosures Client for National Stock Exchange of India (NSE).
    Connects to the official NSE Corporate Announcements API with browser-like session emulation.
    """

    BASE_URL = "https://www.nseindia.com"
    ANNOUNCEMENTS_URL = "https://www.nseindia.com/api/corporate-announcements?index=equities"

    def __init__(self):
        self._session: requests.Session | None = None
        self._last_session_time = 0.0
        self._lock = threading.Lock()

    def _get_session(self) -> requests.Session | None:
        with self._lock:
            now = time.time()
            # Refresh session every 10 minutes to maintain valid NSE session cookies
            if self._session is None or (now - self._last_session_time) > 600:
                s = requests.Session()
                s.headers.update(
                    {
                        "User-Agent": (
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/120.0.0.0 Safari/537.36"
                        ),
                        "Accept-Language": "en-US,en;q=0.9",
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                    }
                )
                resp = None
                try:
                    # Initial GET primes the required exchange cookies (e.g. nsit, nseappid)
                    resp = s.get(self.BASE_URL, timeout=8)
                    if self._session is not None:
                        try:
                            self._session.close()
                        except Exception:
                            pass
                    self._session = s
                    self._last_session_time = now
                except Exception as e:
                    print(f"[Warning] Failed to initialize NSE session cookies: {e}")
                    try:
                        s.close()
                    except Exception:
                        pass
                    self._session = None
                finally:
                    if resp is not None:
                        try:
                            resp.close()
                        except Exception:
                            pass
            return self._session

    def close(self) -> None:
        """Closes any active HTTP session and releases sockets."""
        with self._lock:
            if self._session is not None:
                try:
                    self._session.close()
                except Exception:
                    pass
                self._session = None

    def __del__(self) -> None:
        self.close()

    def fetch_disclosures(self, symbol: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """
        Fetches live corporate announcements from NSE (backwards-compatible wrapper).
        """
        results, _, _ = self.fetch_disclosures_with_status(symbol=symbol, limit=limit)
        return results

    def fetch_disclosures_with_status(
        self, symbol: str | None = None, limit: int = 50
    ) -> tuple[list[dict[str, Any]], str, str | None]:
        """
        Fetches live corporate announcements from NSE.
        Returns:
            (results, status, error_message)
            status: "VALID" (successful response) or "FAILED" (network/HTTP failure)
        """
        s = self._get_session()
        if s is None:
            return (
                [],
                "FAILED",
                "Unable to establish valid NSE HTTP session (cookie priming failed)",
            )

        url = self.ANNOUNCEMENTS_URL
        if symbol:
            clean_sym = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
            url = f"{self.ANNOUNCEMENTS_URL}&symbol={clean_sym}"

        headers = {
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-announcements",
        }

        resp = None
        try:
            resp = s.get(url, headers=headers, timeout=10)
            if resp.status_code == 200:
                try:
                    raw_items = resp.json()
                except Exception as json_err:
                    return (
                        [],
                        "FAILED",
                        f"Invalid JSON response from NSE announcements endpoint: {json_err}",
                    )

                if not isinstance(raw_items, list):
                    return (
                        [],
                        "FAILED",
                        f"Unexpected response format from NSE: expected list, got {type(raw_items).__name__}",
                    )

                results = []
                for item in raw_items[:limit]:
                    if not isinstance(item, dict):
                        continue
                    sym = str(item.get("symbol") or "").strip()
                    dt_str = str(item.get("an_dt") or item.get("exchdisstime") or "")
                    desc = str(item.get("desc") or "")
                    text = str(item.get("attchmntText") or "")
                    summary = str(item.get("voiceSummary") or "")
                    pdf_url = str(item.get("attchmntFile") or "")
                    company = str(item.get("sm_name") or sym)

                    results.append(
                        {
                            "symbol": sym,
                            "company_name": company,
                            "category": desc,
                            "headline": text,
                            "summary": summary,
                            "disseminated_time": dt_str,
                            "pdf_url": pdf_url,
                        }
                    )
                return results, "VALID", None
            else:
                return [], "FAILED", f"HTTP {resp.status_code} from NSE announcements endpoint"
        except Exception as e:
            return [], "FAILED", str(e)
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass


class RegulatoryRiskAnalyzer:
    """
    Analyzes corporate disclosures for material corporate governance red flags,
    statutory auditor resignations, SEBI investigations, insolvency proceedings, and positive catalysts.
    """

    @staticmethod
    def analyze_disclosure(disclosure: dict[str, Any]) -> dict[str, Any]:
        combined_text = (
            f"{disclosure.get('category', '')} {disclosure.get('headline', '')} {disclosure.get('summary', '')}"
        ).lower()

        critical_flags = []
        caution_flags = []
        positive_flags = []

        # Check Critical Red Flags
        for pattern, label in CRITICAL_RED_FLAG_PATTERNS:
            if re.search(pattern, combined_text, re.IGNORECASE):
                critical_flags.append(label)

        # Check Caution Flags
        for pattern, label in CAUTION_FLAG_PATTERNS:
            if re.search(pattern, combined_text, re.IGNORECASE):
                caution_flags.append(label)

        # Check Positive Flags
        for pattern, label in POSITIVE_CATALYST_PATTERNS:
            if re.search(pattern, combined_text, re.IGNORECASE):
                positive_flags.append(label)

        if critical_flags:
            risk_level = "CRITICAL"
        elif caution_flags:
            risk_level = "CAUTION"
        elif positive_flags:
            risk_level = "POSITIVE"
        else:
            risk_level = "NEUTRAL"

        return {
            "symbol": disclosure.get("symbol"),
            "company_name": disclosure.get("company_name"),
            "time": disclosure.get("disseminated_time"),
            "headline": disclosure.get("headline"),
            "risk_level": risk_level,
            "critical_flags": list(set(critical_flags)),
            "caution_flags": list(set(caution_flags)),
            "positive_flags": list(set(positive_flags)),
            "pdf_url": disclosure.get("pdf_url"),
        }


# Singleton instances
_nse_fetcher = NSEDisclosureFetcher()
_risk_analyzer = RegulatoryRiskAnalyzer()


def check_symbol_regulatory_flags(symbol: str, lookback_hours: int = 48) -> dict[str, Any]:
    """
    Evaluates whether an equity has any active critical regulatory or corporate governance issues
    filed on the National Stock Exchange within the specified lookback window.
    Used by the TradingAgent as a deterministic fail-closed gate before entering any position.
    """
    clean_sym = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
    disclosures, feed_status, err = _nse_fetcher.fetch_disclosures_with_status(
        symbol=clean_sym, limit=10
    )

    if feed_status == "FAILED":
        return {
            "status": "FAILED",
            "has_critical_issue": True,
            "risk_level": "UNKNOWN",
            "data_unavailable": True,
            "flags": ["REGULATORY_FEED_ERROR"],
            "reason": f"NSE Regulatory Announcements feed failed/rate-limited ({err}). Failing closed to prevent unverified entry.",
            "disclosures_count": 0,
        }

    if not disclosures:
        return {
            "status": "VALID",
            "has_critical_issue": False,
            "risk_level": "SAFE",
            "data_unavailable": False,
            "flags": [],
            "reason": "No recent exchange disclosures found.",
            "disclosures_count": 0,
        }

    now = datetime.now(IST)
    active_critical = []
    active_caution = []
    active_positive = []

    for d in disclosures:
        # Check filing age
        time_str = d.get("disseminated_time", "")
        filing_dt = None
        for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                filing_dt = IST.localize(datetime.strptime(time_str.strip(), fmt))
                break
            except Exception:
                continue

        if filing_dt:
            age_hours = (now - filing_dt).total_seconds() / 3600.0
            if age_hours > lookback_hours:
                continue
        else:
            # Unparseable timestamp: skip rather than treating as active forever
            continue

        analysis = _risk_analyzer.analyze_disclosure(d)
        if analysis["critical_flags"]:
            active_critical.extend(analysis["critical_flags"])
        if analysis["caution_flags"]:
            active_caution.extend(analysis["caution_flags"])
        if analysis["positive_flags"]:
            active_positive.extend(analysis["positive_flags"])

    if active_critical:
        return {
            "status": "VALID",
            "has_critical_issue": True,
            "risk_level": "CRITICAL",
            "flags": list(set(active_critical)),
            "reason": f"Critical regulatory filing detected: {', '.join(set(active_critical))}",
            "disclosures_count": len(disclosures),
        }
    elif active_caution:
        return {
            "status": "VALID",
            "has_critical_issue": False,
            "risk_level": "CAUTION",
            "flags": list(set(active_caution)),
            "reason": f"Corporate restructuring/caution filing: {', '.join(set(active_caution))}",
            "disclosures_count": len(disclosures),
        }
    elif active_positive:
        return {
            "status": "VALID",
            "has_critical_issue": False,
            "risk_level": "POSITIVE",
            "flags": list(set(active_positive)),
            "reason": f"Positive catalyst filing: {', '.join(set(active_positive))}",
            "disclosures_count": len(disclosures),
        }
    else:
        return {
            "status": "VALID",
            "has_critical_issue": False,
            "risk_level": "SAFE",
            "flags": [],
            "reason": "Recent filings contain standard operational updates.",
            "disclosures_count": len(disclosures),
        }


def scan_recent_market_disclosures(
    watchlist: list[str] | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """
    Fetches the live stream of recent corporate disclosures across the market.
    If a watchlist is provided, highlights matches against watchlist symbols.
    """
    raw_disclosures = _nse_fetcher.fetch_disclosures(limit=limit)
    analyzed_list = []

    clean_watchlist = set(
        s.upper().strip().replace(".NS", "").replace(".BO", "") for s in (watchlist or [])
    )

    for d in raw_disclosures:
        sym = d.get("symbol", "").upper().strip()
        analysis = _risk_analyzer.analyze_disclosure(d)
        analysis["in_watchlist"] = sym in clean_watchlist if clean_watchlist else True
        analyzed_list.append(analysis)

    return analyzed_list
