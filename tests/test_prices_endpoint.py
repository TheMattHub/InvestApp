"""Integration tests for the /api/prices/{symbol} endpoint.

Covers: stored-data fast path, on-demand Yahoo backfill, cooldown, error cases."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.routers import prices as prices_router
from investapp.storage import AppRepository


class _FakeYahoo:
    """Stand-in for YahooQuoteProvider in tests.

    Records calls and returns canned snapshot lists per symbol."""

    def __init__(
        self,
        responses: dict[str, list[dict]] | None = None,
        intraday_responses: dict[str, list[dict]] | None = None,
    ) -> None:
        self.responses = responses or {}
        self.intraday_responses = intraday_responses or {}
        self.calls: list[tuple[str, str, str]] = []
        self.intraday_calls: list[tuple[str, str]] = []

    def fetch_historical_prices(
        self, symbol: str, start_date: str, end_date: str
    ) -> list[dict]:
        self.calls.append((symbol, start_date, end_date))
        return list(self.responses.get(symbol, []))

    def fetch_intraday_prices(self, symbol: str, range_key: str) -> list[dict]:
        self.intraday_calls.append((symbol, range_key))
        return list(self.intraday_responses.get(symbol, []))


@pytest.fixture()
def client(monkeypatch, tmp_path: Path) -> TestClient:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "prices_test.db"))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()
    # Reset cooldown between tests to avoid cross-test pollution.
    prices_router._BACKFILL_COOLDOWN.clear()
    yield TestClient(create_app())
    get_settings.cache_clear()
    prices_router._BACKFILL_COOLDOWN.clear()


def _seed_history(symbol: str, days: int, base_price: float = 100.0) -> None:
    """Insert `days` consecutive daily snapshots ending today."""
    repo = AppRepository()
    today = datetime.now(timezone.utc).date()
    snapshots = []
    for i in range(days):
        recorded = (today - timedelta(days=days - 1 - i)).isoformat()
        snapshots.append(
            {
                "symbol": symbol,
                "recorded_at": recorded,
                "price": base_price + i,
                "price_currency": "USD",
                "change_percent": None,
                "data_source": "test",
            }
        )
    repo.bulk_save_price_snapshots(snapshots)


def test_returns_stored_data_without_calling_yahoo(client, monkeypatch) -> None:
    _seed_history("AAPL", days=200, base_price=100.0)
    fake = _FakeYahoo()
    monkeypatch.setattr(prices_router, "_yahoo", fake)

    response = client.get("/api/prices/AAPL?horizon=6m")

    assert response.status_code == 200
    body = response.json()
    assert body["symbol"] == "AAPL"
    assert body["horizon"] == "6m"
    assert body["currency"] == "USD"
    assert len(body["points"]) >= 100
    # Seeded with monotonically increasing prices — verify ordering preserved.
    prices = [p["price"] for p in body["points"]]
    assert prices == sorted(prices)
    assert body["change_percent"] > 0
    assert fake.calls == []  # no backfill needed


def test_backfill_triggers_when_stored_data_sparse(client, monkeypatch) -> None:
    # No stored history → backfill must run.
    today = datetime.now(timezone.utc).date()
    fake = _FakeYahoo(
        responses={
            "MSFT": [
                {
                    "symbol": "MSFT",
                    "recorded_at": (today - timedelta(days=i)).isoformat(),
                    "price": 300.0 + i,
                    "price_currency": "USD",
                    "change_percent": None,
                    "data_source": "yahoo_history",
                }
                for i in range(180, 0, -1)
            ]
        }
    )
    monkeypatch.setattr(prices_router, "_yahoo", fake)

    response = client.get("/api/prices/MSFT?horizon=6m")

    assert response.status_code == 200
    assert len(fake.calls) == 1
    assert fake.calls[0][0] == "MSFT"
    body = response.json()
    assert len(body["points"]) >= 100


def test_cooldown_prevents_repeated_backfill(client, monkeypatch) -> None:
    fake = _FakeYahoo(responses={"DEAD": []})  # Yahoo returns nothing
    monkeypatch.setattr(prices_router, "_yahoo", fake)

    first = client.get("/api/prices/DEAD?horizon=6m")
    assert first.status_code == 404
    assert len(fake.calls) == 1

    # Second request within cooldown window — should NOT call Yahoo again.
    second = client.get("/api/prices/DEAD?horizon=6m")
    assert second.status_code == 404
    assert len(fake.calls) == 1


def test_invalid_horizon_returns_400(client) -> None:
    response = client.get("/api/prices/AAPL?horizon=10y")
    assert response.status_code == 400


@pytest.mark.parametrize(
    "horizon, seeded_days, check",
    [
        ("1m", 2000, "shorter_than_long"),
        ("5a", 2000, "longer_than_short"),
        ("ytd", 400, "all_dates_in_current_year"),
        ("max", 800, "longer_than_short"),
        ("1y", 400, "200_ok"),
        ("5y", 400, "200_ok"),
    ],
)
def test_horizon_handling(client, monkeypatch, horizon, seeded_days, check) -> None:
    _seed_history("SYM", days=seeded_days, base_price=100.0)
    fake = _FakeYahoo()
    monkeypatch.setattr(prices_router, "_yahoo", fake)

    response = client.get(f"/api/prices/SYM?horizon={horizon}")
    assert response.status_code == 200
    body = response.json()
    assert body["horizon"] == horizon

    if check == "all_dates_in_current_year":
        from datetime import datetime, timezone
        this_year = str(datetime.now(timezone.utc).year)
        assert len(body["points"]) > 0
        for pt in body["points"]:
            assert pt["date"].startswith(this_year)
    elif check == "shorter_than_long":
        long_body = client.get("/api/prices/SYM?horizon=5a").json()
        assert len(body["points"]) < len(long_body["points"])
    elif check == "longer_than_short":
        short_body = client.get("/api/prices/SYM?horizon=1m").json()
        assert len(body["points"]) > len(short_body["points"])


def test_change_percent_math(client, monkeypatch) -> None:
    _seed_history("X", days=180, base_price=50.0)
    fake = _FakeYahoo()
    monkeypatch.setattr(prices_router, "_yahoo", fake)

    body = client.get("/api/prices/X?horizon=6m").json()

    expected = (body["last_price"] - body["first_price"]) / body["first_price"] * 100
    assert body["change_percent"] == pytest.approx(expected)


def test_intraday_horizons_call_fetch_intraday(client, monkeypatch) -> None:
    intraday_bars = [
        {"date": f"2025-05-14 {h:02d}:00", "price": 100.0 + h, "currency": "USD"}
        for h in range(9, 17)
    ]
    fake = _FakeYahoo(intraday_responses={"AAPL": intraday_bars})
    monkeypatch.setattr(prices_router, "_yahoo", fake)

    for horizon in ("1d", "5d"):
        response = client.get(f"/api/prices/AAPL?horizon={horizon}")
        assert response.status_code == 200
        body = response.json()
        assert body["horizon"] == horizon
        assert len(body["points"]) == len(intraday_bars)
        assert body["points"][0]["date"] == "2025-05-14 09:00"
        # Intraday never touches the historical path.
        assert fake.calls == []

    # Both horizons used fetch_intraday_prices, not fetch_historical_prices.
    assert len(fake.intraday_calls) == 2
    assert fake.intraday_calls[0] == ("AAPL", "1d")
    assert fake.intraday_calls[1] == ("AAPL", "5d")


def test_intraday_404_when_yahoo_returns_empty(client, monkeypatch) -> None:
    fake = _FakeYahoo(intraday_responses={"DEAD": []})
    monkeypatch.setattr(prices_router, "_yahoo", fake)

    assert client.get("/api/prices/DEAD?horizon=1d").status_code == 404
