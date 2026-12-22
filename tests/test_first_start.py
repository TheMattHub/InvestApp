"""A new installation: search works, typed tickers are recognised, a new holding has its value."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.catalog import canonical_symbol
from investapp.config import get_settings
from investapp.routers import prices
from investapp.services.profile import ProfileService
from investapp.services.providers import QuoteSnapshot
from investapp.services.runtime import MonitoringWorkflow
from investapp.storage import AppRepository


class _Quotes:
    def __init__(self) -> None:
        self.asked: list[list[str]] = []

    def fetch_quotes(self, symbols):
        self.asked.append(list(symbols))
        return {s: QuoteSnapshot(symbol=s, latest_price=10.0, price_change_percent=1.0,
                                 price_currency="USD", source="test")
                for s in symbols if s != "MSFT.US"}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "first.db"))
    get_settings.cache_clear()
    return TestClient(create_app())


def _workflow_with(quotes: _Quotes, monkeypatch) -> MonitoringWorkflow:
    workflow = MonitoringWorkflow()
    registry = workflow.discovery_service.provider_registry
    real = registry.resolve
    monkeypatch.setattr(registry, "resolve", lambda name: _with_quotes(real(name), quotes))
    return workflow


def _with_quotes(stack, quotes):
    import dataclasses
    return dataclasses.replace(stack, quote_provider=quotes)


def test_first_start_fills_search_and_prices(client, monkeypatch) -> None:
    def hits(q):
        return [r["symbol"] for r in client.get(f"/api/universe/search?q={q}").json()["results"]]

    assert hits("apple") == []
    quotes = _Quotes()
    workflow = _workflow_with(quotes, monkeypatch)
    workflow.prepare_first_start()
    assert "AAPL.US" in hits("apple")
    assert "AAPL.US" in hits("AAPL")
    repo = AppRepository()
    assert repo.get_latest_price_snapshot("AAPL.US").price == 10.0

    # The next start asks only for what still has no price, and does not load the lists again.
    monkeypatch.setattr(workflow, "_seed_built_in_lists", lambda: pytest.fail("seeded twice"))
    workflow.prepare_first_start()
    assert len(quotes.asked) == 2
    assert quotes.asked[1] == ["MSFT.US"]


def test_first_start_survives_a_price_outage(client, monkeypatch) -> None:
    class Down:
        def fetch_quotes(self, symbols):
            raise RuntimeError("offline")

    _workflow_with(Down(), monkeypatch).prepare_first_start()
    assert AppRepository().catalog_size()[0] > 1000


def test_first_ranking_fills_the_hot_tier(client, monkeypatch) -> None:
    repo = AppRepository()
    workflow = _workflow_with(_Quotes(), monkeypatch)
    workflow.prepare_first_start()
    assert repo.load_active_catalog("hot") == []
    repo.save_profile(ProfileService().default_profile())
    assert workflow.run_monitoring_cycle().status == "completed"
    assert len(repo.load_active_catalog("hot")) > 100


def test_typed_us_ticker_is_the_listed_asset(client) -> None:
    assert canonical_symbol("aapl") == "AAPL.US"
    assert canonical_symbol("VWCE.DE") == "VWCE.DE"
    assert canonical_symbol("NOTLISTED") == "NOTLISTED"

    body = {"symbol": "AAPL", "name": "Apple", "quantity": 2, "entry_price": 100, "price_currency": "USD"}
    assert client.post("/api/watchlist/", json=body).json()["symbol"] == "AAPL.US"
    assert client.post("/api/watchlist/", json=body).status_code == 409
    holding = client.get("/api/portfolio/summary").json()["holdings"][0]
    assert holding["regions"] == ["United States"]
    client.post("/dashboard/watchlist/add", data={"symbol": "msft", "name": "Microsoft"})
    assert "MSFT.US" in {e.symbol for e in AppRepository().get_watchlist()}


def test_holding_saved_earlier_under_the_plain_ticker(client) -> None:
    repo = AppRepository()
    entry = repo.add_to_watchlist("default", "AAPL", "Apple", entry_price=100, price_currency="USD")
    repo.save_holding_metadata(entry.entry_id, 1)
    assert client.get("/api/portfolio/summary").json()["holdings"][0]["sectors"] == ["technology"]
    body = {"symbol": "AAPL", "name": "Apple", "quantity": 1}
    assert client.post("/api/watchlist/", json=body).status_code == 409
    assert len(repo.get_watchlist()) == 1


@pytest.mark.parametrize("path", ["api", "form"])
def test_new_holding_has_its_value_at_once(client, monkeypatch, path) -> None:
    today = datetime.now(UTC).date().isoformat()

    class Yahoo:
        def fetch_historical_prices(self, symbol, start, end):
            return [{"symbol": symbol, "recorded_at": today, "price": 150.0, "price_currency": "EUR",
                     "change_percent": None, "data_source": "yahoo"}]

    monkeypatch.setattr(prices, "_yahoo", Yahoo())
    body = {"symbol": "VWCE.DE", "name": "World", "quantity": 2, "entry_price": 100, "price_currency": "EUR"}
    if path == "api":
        client.post("/api/watchlist/", json=body)
    else:
        client.post("/dashboard/watchlist/add", data=body)
    summary = client.get("/api/portfolio/summary").json()
    assert summary["total_current_value"] == 300
    assert summary["total_unrealized_pnl_pct"] == 50
    assert summary["price_data_coverage"] == 1


def test_search_is_there_before_the_first_ranking(client) -> None:
    page = client.get("/").text
    assert 'id="market-no-ranking"' in page
    assert 'id="explorer-catalog-results"' in page
    assert 'id="explorer-region-chips"' in page
