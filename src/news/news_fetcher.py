from datetime import datetime
from typing import Any

import yfinance as yf

from src.news.sentiment import FinancialSentimentAnalyzer

analyzer = FinancialSentimentAnalyzer()


def clean_ticker_symbol(symbol: str) -> str:
    s = symbol.upper().strip()
    if not s.endswith(".NS") and not s.endswith(".BO") and not s.startswith("^"):
        s = f"{s}.NS"
    return s.replace("&", "%26")


def fetch_stock_news(symbol: str, limit: int = 5) -> dict[str, Any]:
    """
    Fetches latest news for a given stock and computes sentiment scores.
    """
    ticker_sym = clean_ticker_symbol(symbol)
    ticker = yf.Ticker(ticker_sym)
    raw_news = ticker.news or []

    articles = []
    for item in raw_news[:limit]:
        title = item.get("title") or item.get("content", {}).get("title", "")
        publisher = item.get("publisher") or item.get("content", {}).get("provider", {}).get(
            "displayName", "Unknown"
        )
        link = item.get("link") or item.get("content", {}).get("canonicalUrl", {}).get("url", "")

        # Publish time
        pub_time = item.get("providerPublishTime")
        if pub_time:
            time_str = datetime.fromtimestamp(pub_time).strftime("%Y-%m-%d %H:%M")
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

    summary = analyzer.aggregate_sentiment(articles)

    return {
        "symbol": symbol.upper(),
        "sentiment_summary": summary,
        "articles": articles,
    }


def fetch_market_news(limit: int = 8) -> dict[str, Any]:
    """
    Fetches broad Indian macroeconomic and market news (NIFTY 50 / SENSEX).
    """
    nifty = yf.Ticker("^NSEI")
    raw_news = nifty.news or []

    articles = []
    for item in raw_news[:limit]:
        title = item.get("title") or item.get("content", {}).get("title", "")
        publisher = item.get("publisher") or item.get("content", {}).get("provider", {}).get(
            "displayName", "Unknown"
        )
        link = item.get("link") or item.get("content", {}).get("canonicalUrl", {}).get("url", "")

        sentiment = analyzer.analyze_headline(title)
        articles.append(
            {
                "title": title,
                "publisher": publisher,
                "link": link,
                "sentiment": sentiment,
            }
        )

    summary = analyzer.aggregate_sentiment(articles)
    return {
        "market": "NIFTY 50 / Indian Equities",
        "sentiment_summary": summary,
        "articles": articles,
    }
