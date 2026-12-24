"""Financial news fetcher using Yahoo Finance RSS — free, no API key required.

Fetches symbol-specific headlines and general market news, classifies
sentiment with a keyword heuristic, and caches results in-memory for
4 hours so the feed is not hammered on every page load or monitoring cycle.
"""
import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import httpx

from investapp.models import NewsItem
from investapp.services.providers import _to_yahoo_symbol

logger = logging.getLogger(__name__)

_POSITIVE_WORDS = frozenset({
    "rises", "surges", "gains", "beats", "record", "upgrade", "rallies",
    "soars", "outperforms", "exceeds", "profit", "growth", "strong",
    "bullish", "recovery", "dividend", "acquisition", "buy", "positive",
    "rebound", "revenue", "boosted", "lifted", "climbs", "optimism",
})

_NEGATIVE_WORDS = frozenset({
    "falls", "drops", "plunges", "crashes", "misses", "downgrade", "sells",
    "bearish", "recession", "layoffs", "recall", "fine", "investigation",
    "fraud", "cuts", "warning", "concern", "weak", "decline", "loss",
    "deficit", "default", "sell-off", "tumbles", "slumps", "disappoints",
    "lowered", "suspended", "halted", "probe", "sued", "charges",
})

_CACHE_TTL_SECONDS = 4 * 3600  # 4 hours
_RETRY_SECONDS = 5 * 60  # after a request that failed

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _classify_sentiment(text: str) -> str:
    words = set(text.lower().split())
    pos = len(words & _POSITIVE_WORDS)
    neg = len(words & _NEGATIVE_WORDS)
    if pos > neg:
        return "positive"
    if neg > pos:
        return "negative"
    return "neutral"


def _parse_rss(xml_text: str, symbol: str | None = None) -> list[NewsItem]:
    items: list[NewsItem] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    channel = root.find("channel")
    if channel is None:
        return items

    for elem in channel.findall("item"):
        title = (elem.findtext("title") or "").strip()
        link = (elem.findtext("link") or "").strip()
        description = (elem.findtext("description") or "").strip()
        pub_date = (elem.findtext("pubDate") or "").strip()

        if not title:
            continue

        sentiment = _classify_sentiment(f"{title} {description}")
        items.append(
            NewsItem(
                title=title,
                summary=description[:200] if description else "",
                url=link,
                published_at=pub_date,
                symbols=[symbol] if symbol else [],
                sentiment=sentiment,
                source="yahoo_rss",
            )
        )

    return items[:5]  # cap per symbol to avoid clutter


@dataclass
class _CacheEntry:
    items: list[NewsItem]
    fetched_at: float = field(default_factory=time.time)
    failed: bool = False

    def is_fresh(self) -> bool:
        return (time.time() - self.fetched_at) < (_RETRY_SECONDS if self.failed else _CACHE_TTL_SECONDS)


class NewsService:
    """Fetches and caches financial news from Yahoo Finance RSS feeds."""

    def __init__(self) -> None:
        self._cache: dict[str, _CacheEntry] = {}

    def unavailable(self) -> bool:
        """Whether every recent request failed, so that no headlines does not mean no news."""
        recent = [e for e in self._cache.values() if e.is_fresh()]
        return bool(recent) and all(e.failed for e in recent)

    def fetch_news_for_symbols(self, symbols: list[str], max_symbols: int = 6) -> list[NewsItem]:
        """Fetch recent news headlines for up to `max_symbols` tickers."""
        results: list[NewsItem] = []
        seen_titles: set[str] = set()

        with httpx.Client(timeout=8.0, follow_redirects=True, headers=_BROWSER_HEADERS) as client:
            for symbol in symbols[:max_symbols]:
                items = self._fetch_symbol_cached(client, symbol)
                for item in items:
                    if item.title not in seen_titles:
                        seen_titles.add(item.title)
                        results.append(item)

        return results

    def fetch_market_news(self) -> list[NewsItem]:
        """Fetch general market headlines (top finance news)."""
        cache_key = "__market__"
        entry = self._cache.get(cache_key)
        if entry and entry.is_fresh():
            return entry.items

        items: list[NewsItem] = []
        failed = False
        try:
            with httpx.Client(timeout=8.0, follow_redirects=True, headers=_BROWSER_HEADERS) as client:
                response = client.get("https://finance.yahoo.com/rss/topfinancenews")
                response.raise_for_status()
                items = _parse_rss(response.text)
        except Exception as exc:
            logger.warning("Yahoo's news did not answer: %s", exc)
            failed = True

        self._cache[cache_key] = _CacheEntry(items=items, failed=failed)
        return items

    def fetch_all(self, symbols: list[str]) -> list[NewsItem]:
        """Fetch both symbol-specific and general market news, deduped by title."""
        symbol_news = self.fetch_news_for_symbols(symbols)
        market_news = self.fetch_market_news()

        seen = {item.title for item in symbol_news}
        combined = list(symbol_news)
        for item in market_news:
            if item.title not in seen:
                seen.add(item.title)
                combined.append(item)

        return combined

    def impactful(self, news_items: list[NewsItem]) -> list[NewsItem]:
        """Return only non-neutral items, sorted negative-first (most actionable)."""
        non_neutral = [i for i in news_items if i.sentiment != "neutral"]
        non_neutral.sort(key=lambda i: (i.sentiment != "negative", i.published_at), reverse=False)
        return non_neutral

    def news_for_symbol(self, symbol: str, news_items: list[NewsItem]) -> list[NewsItem]:
        return [i for i in news_items if symbol.upper() in [s.upper() for s in i.symbols]]

    def _fetch_symbol_cached(
        self,
        client: httpx.Client,
        symbol: str,
    ) -> list[NewsItem]:
        key = symbol.upper()
        entry = self._cache.get(key)
        if entry and entry.is_fresh():
            return entry.items

        items: list[NewsItem] = []
        failed = False
        try:
            response = client.get(
                "https://finance.yahoo.com/rss/headline",
                params={"s": _to_yahoo_symbol(symbol)},
            )
            response.raise_for_status()
            items = _parse_rss(response.text, symbol=key)
        except Exception as exc:
            logger.warning("Yahoo's news did not answer: %s", exc)
            failed = True

        self._cache[key] = _CacheEntry(items=items, failed=failed)
        return items
