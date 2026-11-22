import re
from typing import Any

# Core financial keywords for sentiment detection
BULLISH_KEYWORDS = {
    "surge",
    "rally",
    "gain",
    "gains",
    "jump",
    "jumps",
    "beat",
    "beats",
    "growth",
    "profit",
    "profits",
    "upgraded",
    "upgrade",
    "buy",
    "bullish",
    "record",
    "high",
    "dividend",
    "acquisition",
    "expansion",
    "partnership",
    "soar",
    "soars",
    "positive",
    "outperform",
    "strong",
    "recovery",
    "winner",
    "multibagger",
}

BEARISH_KEYWORDS = {
    "fall",
    "falls",
    "drop",
    "drops",
    "plunge",
    "plunges",
    "slump",
    "loss",
    "losses",
    "miss",
    "misses",
    "downgrade",
    "downgraded",
    "sell",
    "bearish",
    "crash",
    "probe",
    "fraud",
    "penalty",
    "weak",
    "decline",
    "declines",
    "deficit",
    "warning",
    "risk",
    "tumble",
    "tumbles",
    "negative",
    "investigation",
    "cut",
}


class FinancialSentimentAnalyzer:
    """
    Lightweight rule-based financial sentiment analyzer tailored for stock market headlines.
    Scores headlines between -1.0 (very bearish) and +1.0 (very bullish).
    """

    def analyze_headline(self, headline: str) -> dict[str, Any]:
        if not headline:
            return {
                "score": 0.0,
                "label": "NEUTRAL",
                "bullish_words": [],
                "bearish_words": [],
            }

        # Tokenize and sanitize
        words = set(re.findall(r"\b[a-z]+\b", headline.lower()))

        matched_bullish = words.intersection(BULLISH_KEYWORDS)
        matched_bearish = words.intersection(BEARISH_KEYWORDS)

        bullish_count = len(matched_bullish)
        bearish_count = len(matched_bearish)

        total_matches = bullish_count + bearish_count
        if total_matches == 0:
            score = 0.0
            label = "NEUTRAL"
        else:
            score = round((bullish_count - bearish_count) / total_matches, 2)
            if score >= 0.2:
                label = "BULLISH"
            elif score <= -0.2:
                label = "BEARISH"
            else:
                label = "NEUTRAL"

        return {
            "score": score,
            "label": label,
            "bullish_words": list(matched_bullish),
            "bearish_words": list(matched_bearish),
        }

    def aggregate_sentiment(self, news_items: list[dict[str, Any]]) -> dict[str, Any]:
        """Calculates aggregated sentiment across multiple news articles."""
        if not news_items:
            return {
                "overall_label": "NEUTRAL",
                "average_score": 0.0,
                "article_count": 0,
            }

        scores = [item["sentiment"]["score"] for item in news_items if "sentiment" in item]
        if not scores:
            return {
                "overall_label": "NEUTRAL",
                "average_score": 0.0,
                "article_count": 0,
            }

        avg_score = round(sum(scores) / len(scores), 2)
        if avg_score >= 0.15:
            overall_label = "BULLISH"
        elif avg_score <= -0.15:
            overall_label = "BEARISH"
        else:
            overall_label = "NEUTRAL"

        return {
            "overall_label": overall_label,
            "average_score": avg_score,
            "article_count": len(news_items),
        }
