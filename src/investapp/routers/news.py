from datetime import UTC, datetime

from fastapi import APIRouter

from investapp.models import CategorizedNewsResponse, NewsCategory, NewsItem
from investapp.services.news import NewsService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

router = APIRouter(prefix="/api/news", tags=["news"])
_news_service = NewsService()


def _sort_by_sentiment(items: list[NewsItem]) -> list[NewsItem]:
    order = {"negative": 0, "positive": 1, "neutral": 2}
    return sorted(items, key=lambda i: order.get(i.sentiment, 2))


def _filter_by_symbols(
    news_items: list[NewsItem],
    symbol_set: set[str],
) -> list[NewsItem]:
    seen: set[str] = set()
    result: list[NewsItem] = []
    for item in news_items:
        if item.url in seen:
            continue
        if symbol_set & {s.upper() for s in item.symbols}:
            seen.add(item.url)
            result.append(item)
    return _sort_by_sentiment(result)


@router.get("/", response_model=CategorizedNewsResponse)
def get_news(profile_id: str = DEFAULT_PROFILE_ID) -> CategorizedNewsResponse:
    repo = AppRepository()

    watchlist = repo.get_watchlist(profile_id)
    watchlist_symbols = [e.symbol for e in watchlist]

    all_metadata = repo.get_all_holding_metadata(profile_id)
    owned_ids = {eid for eid, m in all_metadata.items() if m.quantity > 0}
    holding_symbols = [e.symbol for e in watchlist if e.entry_id in owned_ids]

    snapshots = repo.list_recommendation_snapshots(profile_id=profile_id, limit=1)
    pick_symbols: list[str] = []
    if snapshots:
        pick_symbols = [r.candidate.symbol for r in snapshots[0].recommendations[:6]]

    # Fetch news once for all unique symbols (holdings prioritised in the cap).
    priority = list(dict.fromkeys(holding_symbols + pick_symbols + watchlist_symbols))
    symbol_news = _news_service.fetch_news_for_symbols(priority, max_symbols=12)
    market_news = _sort_by_sentiment(_news_service.fetch_market_news())

    holding_set   = {s.upper() for s in holding_symbols}
    watchlist_set = {s.upper() for s in watchlist_symbols}
    picks_set     = {s.upper() for s in pick_symbols}

    categories = [
        NewsCategory(
            id="holdings", label="My Holdings", icon="💼",
            items=_filter_by_symbols(symbol_news, holding_set),
        ),
        NewsCategory(
            id="watchlist", label="Watchlist", icon="👁",
            items=_filter_by_symbols(symbol_news, watchlist_set),
        ),
        NewsCategory(
            id="picks", label="Top Picks", icon="⭐",
            items=_filter_by_symbols(symbol_news, picks_set),
        ),
        NewsCategory(
            id="market", label="Markets", icon="📈",
            items=market_news,
        ),
    ]

    return CategorizedNewsResponse(
        categories=categories,
        unavailable=_news_service.unavailable(),
        generated_at=datetime.now(UTC).isoformat(),
        total_count=sum(len(c.items) for c in categories),
    )
