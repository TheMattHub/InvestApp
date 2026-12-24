"""Live-API smoke tests — opt-in via `pytest -m integration`.

These tests hit real upstream services to detect contract breakage (changed
response shape, retired endpoint, etc.) before users do. They are excluded
from the default `pytest` invocation by pyproject.toml's addopts. They share
no fixtures with the rest of the suite and bypass the autouse stubs that the
fast suite relies on (see conftest.py).

Each test fetches a single well-known item so the whole file finishes in a few
seconds. If one of these fails locally it's worth checking the relevant
service's status page before assuming a regression — flakiness due to a brief
upstream outage is expected from time to time.
"""
from datetime import date, timedelta

import pytest


pytestmark = pytest.mark.integration


def test_yahoo_batched_returns_quote_for_aapl() -> None:
    """The default 'multi' provider stack uses this — its v7 endpoint is load-bearing."""
    from investapp.services.providers import YahooBatchedQuoteProvider

    quotes = YahooBatchedQuoteProvider().fetch_quotes(["AAPL"])

    assert "AAPL" in quotes
    quote = quotes["AAPL"]
    assert quote.latest_price is not None and quote.latest_price > 0
    assert quote.price_currency  # any non-empty currency code is fine
    assert quote.source == "yahoo"


def test_yahoo_chart_api_returns_history_for_aapl() -> None:
    """fetch_historical_prices is the backfill path — chart API v8."""
    from investapp.services.providers import YahooQuoteProvider

    end = date.today()
    start = end - timedelta(days=30)
    rows = YahooQuoteProvider().fetch_historical_prices(
        "AAPL", start.isoformat(), end.isoformat()
    )

    assert len(rows) >= 5  # at least a week of trading days
    row = rows[-1]
    assert row["symbol"] == "AAPL"
    assert "recorded_at" in row
    assert row["price"] > 0
    assert row["data_source"] == "yahoo_history"


def test_fred_returns_fedfunds_series() -> None:
    """FRED CSV graph endpoint feeds MacroService.get_context — used on every cycle."""
    from investapp.services.macro import FREDMacroProvider

    points = FREDMacroProvider().fetch()

    assert len(points) >= 1
    fedfunds = next((p for p in points if "Fed Funds" in p.name), None)
    assert fedfunds is not None
    assert fedfunds.value  # non-empty string
    assert fedfunds.source == "FRED"


def test_yahoo_rss_returns_market_news() -> None:
    """NewsService.fetch_market_news pulls Yahoo Finance's top-news RSS feed."""
    from investapp.services.news import NewsService

    items = NewsService().fetch_market_news()

    assert len(items) >= 1
    item = items[0]
    assert item.title
    assert item.url.startswith("http")


def test_yahoo_fundamentals_live() -> None:
    """quoteSummary + timeseries feed the AI-tier quant signals."""
    from investapp.services.fundamentals import YahooFundamentalsProvider

    snap = YahooFundamentalsProvider().fetch("ASML.AS")

    assert snap is not None and snap.kind == "stock"
    assert sum(v is not None for v in snap.metrics.values()) >= 10


def test_anthropic_price_page_still_reads_as_a_price_list() -> None:
    import httpx

    from investapp.services import ai_prices

    page = httpx.get(ai_prices.PRICES_URL, timeout=20, follow_redirects=True).text
    prices, wrong = ai_prices.parse(page)
    assert not wrong and "claude-sonnet-5-6" in prices
