import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import pytz
import yfinance as yf

from src.common.news.nse_disclosures import check_symbol_regulatory_flags
from src.common.news.sentiment import FinancialSentimentAnalyzer

IST = pytz.timezone("Asia/Kolkata")
analyzer = FinancialSentimentAnalyzer()

# High-conviction company name mapping for precision Google News Indian financial queries
COMPANY_NAME_MAP: dict[str, str] = {
    "M&M": "Mahindra & Mahindra",
    "HEROMOTOCO": "Hero MotoCorp",
    "MOTHERSON": "Samvardhana Motherson",
    "SUNDRMFAST": "Sundram Fasteners",
    "KPITTECH": "KPIT Technologies",
    "BHARATFORG": "Bharat Forge",
    "TMPV": "Tata Motors",
    "TMCV": "Tata Motors Commercial",
    "TATAMOTORS": "Tata Motors",
    "WIPRO": "Wipro",
    "TATAELXSI": "Tata Elxsi",
    "INFY": "Infosys",
    "TCS": "Tata Consultancy Services",
    "SBIN": "State Bank of India",
    "JSFB": "Jana Small Finance Bank",
    "HDFCBANK": "HDFC Bank",
    "ICICIBANK": "ICICI Bank",
    "AXISBANK": "Axis Bank",
    "POWERGRID": "Power Grid Corporation",
    "IOC": "Indian Oil Corporation",
    "RELIANCE": "Reliance Industries",
    "NTPC": "NTPC",
    "TATAPOWER": "Tata Power",
    "ONGC": "ONGC",
    "ITC": "ITC Limited",
    "HINDUNILVR": "Hindustan Unilever",
    "TATASTEEL": "Tata Steel",
    "JSWSTEEL": "JSW Steel",
    "HINDALCO": "Hindalco Industries",
    "JPL": "Jio Platforms Reliance",
    "BHARTIARTL": "Bharti Airtel",
    "INDUSTOWER": "Indus Towers",
    "TATACOMM": "Tata Communications",
    "HFCL": "HFCL",
}


def clean_ticker_symbol(symbol: str) -> str:
    s = symbol.upper().strip()
    if not s.endswith(".NS") and not s.endswith(".BO") and not s.startswith("^"):
        s = f"{s}.NS"
    return s.replace("&", "%26")


def _fetch_google_news_rss(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """
    Fetches real-time financial headlines from Google News India Edition RSS feed.
    Aggregates Moneycontrol, Economic Times, Livemint, Business Standard, Reuters India within minutes of breaking.
    """
    encoded_query = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded_query}&hl=en-IN&gl=IN&ceid=IN:en"

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            )
        },
    )

    articles = []
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            xml_data = response.read()
            root = ET.fromstring(xml_data)

            for item in root.findall(".//item")[:limit]:
                raw_title = item.findtext("title", "").strip()
                link = item.findtext("link", "").strip()
                pub_date_str = item.findtext("pubDate", "").strip()

                # Parse publisher and clean title: Google News titles typically end with " - Publisher Name"
                publisher = "Financial Media"
                clean_title = raw_title
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    clean_title = parts[0].strip()
                    publisher = parts[1].strip()

                source_elem = item.find("source")
                if source_elem is not None and source_elem.text:
                    publisher = source_elem.text.strip()

                # Parse publication time to IST
                time_str = pub_date_str
                if pub_date_str:
                    try:
                        dt = parsedate_to_datetime(pub_date_str)
                        dt_ist = dt.astimezone(IST)
                        time_str = dt_ist.strftime("%Y-%m-%d %H:%M IST")
                    except Exception:
                        pass

                sentiment = analyzer.analyze_headline(clean_title)

                articles.append(
                    {
                        "title": clean_title,
                        "publisher": publisher,
                        "link": link,
                        "published": time_str,
                        "sentiment": sentiment,
                    }
                )
    except Exception:
        # Silently fail-over to fallback provider
        pass

    return articles


def _fetch_yfinance_news_fallback(symbol: str, limit: int = 5) -> list[dict[str, Any]]:
    """
    Secondary fallback: Fetches news from Yahoo Finance if Google News is unavailable.
    """
    ticker_sym = clean_ticker_symbol(symbol)
    try:
        ticker = yf.Ticker(ticker_sym)
        raw_news = ticker.news or []
    except Exception:
        raw_news = []

    articles = []
    for item in raw_news[:limit]:
        title = item.get("title") or item.get("content", {}).get("title", "")
        publisher = item.get("publisher") or item.get("content", {}).get("provider", {}).get(
            "displayName", "Unknown"
        )
        link = item.get("link") or item.get("content", {}).get("canonicalUrl", {}).get("url", "")

        pub_time = item.get("providerPublishTime")
        if pub_time:
            time_str = datetime.fromtimestamp(pub_time, tz=IST).strftime("%Y-%m-%d %H:%M IST")
        else:
            time_str = item.get("content", {}).get("pubDate", "")

        sentiment = analyzer.analyze_headline(title)
        articles.append(
            {
                "title": title,
                "publisher": publisher,
                "link": link,
                "published": time_str,
                "sentiment": sentiment,
            }
        )
    return articles


def fetch_stock_news(symbol: str, limit: int = 5) -> dict[str, Any]:
    """
    Fetches real-time news for a stock using a hybrid multi-layer engine:
      1. Real-Time Google News RSS (India Financials Edition - Moneycontrol, ET, Mint)
      2. Yahoo Finance fallback if RSS returns fewer than 2 items
      3. Live National Stock Exchange (NSE) Regulatory Disclosures & Red-Flag Analysis
    """
    clean_sym = symbol.upper().strip().replace(".NS", "").replace(".BO", "")
    company_name = COMPANY_NAME_MAP.get(clean_sym, clean_sym)

    # 1. Primary: Real-Time Google News India Financial RSS
    query = f"{clean_sym} share price OR {company_name} share news"
    articles = _fetch_google_news_rss(query, limit=limit)

    # 2. Fallback: If RSS returned insufficient articles, query yfinance
    if len(articles) < 2:
        yf_articles = _fetch_yfinance_news_fallback(clean_sym, limit=limit)
        # Combine unique articles based on title
        seen_titles = set(a["title"].lower() for a in articles)
        for ya in yf_articles:
            if ya["title"].lower() not in seen_titles:
                articles.append(ya)
                seen_titles.add(ya["title"].lower())
            if len(articles) >= limit:
                break

    articles = articles[:limit]
    summary = analyzer.aggregate_sentiment(articles)

    # 3. NSE Direct Regulatory Filings Risk Assessment
    regulatory_check = check_symbol_regulatory_flags(clean_sym, lookback_hours=48)

    return {
        "symbol": clean_sym,
        "company_name": company_name,
        "sentiment_summary": summary,
        "articles": articles,
        "regulatory_risk": regulatory_check,
    }


def fetch_market_news(limit: int = 8) -> dict[str, Any]:
    """
    Fetches broad Indian macroeconomic and market news (NIFTY 50 / SENSEX / RBI / Economy).
    """
    # 1. Real-time Indian Market RSS
    articles = _fetch_google_news_rss("NIFTY 50 NSE India stock market news", limit=limit)

    # 2. Fallback to ^NSEI yfinance if needed
    if len(articles) < 3:
        yf_articles = _fetch_yfinance_news_fallback("^NSEI", limit=limit)
        seen_titles = set(a["title"].lower() for a in articles)
        for ya in yf_articles:
            if ya["title"].lower() not in seen_titles:
                articles.append(ya)
                seen_titles.add(ya["title"].lower())
            if len(articles) >= limit:
                break

    articles = articles[:limit]
    summary = analyzer.aggregate_sentiment(articles)

    return {
        "market": "NIFTY 50 / Indian Equities",
        "sentiment_summary": summary,
        "articles": articles,
    }
