import argparse

from src.common import config
from src.common.news.news_fetcher import fetch_market_news, fetch_stock_news


def display_stock_news(symbol: str):
    data = fetch_stock_news(symbol)
    summary = data["sentiment_summary"]

    print("\n" + "=" * 65)
    print(f"📰 NEWS & SENTIMENT: [{data['symbol']}]")
    print("=" * 65)
    print(f"Overall Sentiment: {summary['overall_label']} (Score: {summary['average_score']:+.2f})")
    print(f"Articles Analyzed: {summary['article_count']}\n")

    if not data["articles"]:
        print("No recent news found for this symbol.")
        return

    for i, a in enumerate(data["articles"], 1):
        sent = a["sentiment"]
        tag = f"[{sent['label']}]"
        print(f"{i}. {tag:<10} {a['title']}")
        print(f"   Source : {a['publisher']} | {a.get('published', '')}")
        if a["link"]:
            print(f"   Link   : {a['link']}")
        print()


def display_market_news():
    data = fetch_market_news()
    summary = data["sentiment_summary"]

    print("\n" + "=" * 65)
    print("🌍 INDIAN MACRO MARKET NEWS & SENTIMENT (NIFTY 50)")
    print("=" * 65)
    print(
        f"Market Sentiment: {summary['overall_label']} (Score: {summary['average_score']:+.2f})\n"
    )

    for i, a in enumerate(data["articles"], 1):
        sent = a["sentiment"]
        tag = f"[{sent['label']}]"
        print(f"{i}. {tag:<10} {a['title']}")
        print(f"   Source : {a['publisher']}")
        print()


def display_watchlist_news(symbols: list):
    print("\n" + "=" * 65)
    print(f"📋 WATCHLIST NEWS SENTIMENT DASHBOARD ({len(symbols)} stocks)")
    print("=" * 65)
    print(f"{'Stock':<15} | {'Sentiment':<12} | {'Score':<8} | {'Headlines Analyzed':<15}")
    print("-" * 65)

    for sym in symbols:
        try:
            data = fetch_stock_news(sym, limit=3)
            sumry = data["sentiment_summary"]
            print(
                f"{sym:<15} | {sumry['overall_label']:<12} | {sumry['average_score']:>+6.2f} | {sumry['article_count']:>8} articles"
            )
        except Exception as e:
            print(f"{sym:<15} | ERROR: {e}")
    print("=" * 65)


def main():
    parser = argparse.ArgumentParser(description="Zerodha Trading Agent News & Sentiment Analyzer")
    parser.add_argument(
        "--symbol",
        type=str,
        help="Fetch news for a specific stock (e.g. INFY, M&M, RELIANCE)",
    )
    parser.add_argument(
        "--market",
        action="store_true",
        help="Fetch broad Indian macroeconomic/Nifty news",
    )
    parser.add_argument(
        "--watchlist",
        type=str,
        help="Comma-separated symbols to check sentiment for (e.g. M&M,IOC,HEROMOTOCO)",
    )

    args = parser.parse_args()

    if args.symbol:
        display_stock_news(args.symbol)
    elif args.market:
        display_market_news()
    elif args.watchlist:
        stocks = [s.strip().upper() for s in args.watchlist.split(",") if s.strip()]
        display_watchlist_news(stocks)
    else:
        # Default: Show market news + stocks from stocks.md
        display_market_news()
        stocks = config.load_watchlist_from_file()
        display_watchlist_news(stocks)


if __name__ == "__main__":
    main()
