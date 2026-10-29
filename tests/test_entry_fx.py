"""D4: cost basis at the purchase-date exchange rate."""
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from investapp.config import get_settings
from investapp.models import UserProfile
from investapp.services import providers as providers_module
from investapp.services import fx as fx_module
from investapp.services.fx import FxService
from investapp.services.portfolio import PortfolioService, record_entry_fx
from investapp.services.providers import QuoteSnapshot, YahooQuoteProvider
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, init_db

_REAL_FETCH_RATES = FxService._fetch_rates  # captured before conftest stubs them
_REAL_FETCH_HISTORY = FxService._fetch_history


@pytest.fixture(autouse=True)
def _real_fx_fetches(monkeypatch):
    """conftest stubs both FX network calls; these tests drive them through fake providers."""
    monkeypatch.setattr(FxService, "_fetch_rates", _REAL_FETCH_RATES)
    monkeypatch.setattr(FxService, "_fetch_history", _REAL_FETCH_HISTORY)


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "entry_fx.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


class FakeQuotes:
    def __init__(self, rates: dict[str, float]):
        self.rates = rates

    def fetch_quotes(self, symbols):
        return {s: QuoteSnapshot(s, self.rates[s], None, "", "fake") for s in symbols if s in self.rates}


class FakeHistory:
    """{pair: {iso_date: close}}; records calls; raises when told to."""

    def __init__(self, closes: dict[str, dict[str, float]], fail: bool = False):
        self.closes = closes
        self.fail = fail
        self.calls: list[tuple[str, str, str]] = []

    def fetch_historical_prices(self, symbol, start_date, end_date):
        self.calls.append((symbol, start_date, end_date))
        if self.fail:
            raise RuntimeError("network down")
        return [
            {"recorded_at": d, "price": p}
            for d, p in sorted(self.closes.get(symbol, {}).items())
            if start_date <= d <= end_date
        ]


class _FxWithHistory(FxService):
    """FxService whose history network call is served by a FakeHistory (as conftest stubs it)."""

    def __init__(self, repo, today: dict[str, float], history: FakeHistory):
        super().__init__(repo, FakeQuotes(today))
        self._history = history

    def _fetch_history(self, pair, start, end):
        return self._history.fetch_historical_prices(pair, start, end)


def _service(today: dict[str, float], history: FakeHistory) -> PortfolioService:
    return PortfolioService(fx_service_factory=lambda r: _FxWithHistory(r, today, history))


def _add(repo, symbol, currency, entry_price, price, qty=10.0, purchase_date=None) -> int:
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID, symbol=symbol, name=symbol, asset_id=symbol,
        entry_price=entry_price, price_currency=currency,
    )
    repo.save_holding_metadata(
        entry_id=entry.entry_id, quantity=qty, purchase_date=purchase_date,
        is_external=True, asset_type="stock", regions=["Europe"], sectors=["diversified"],
    )
    repo.save_price_snapshot(symbol, price, currency, 0.0, "yahoo")
    return entry.entry_id


def _set_base(repo, base: str) -> None:
    repo.save_profile(UserProfile(
        display_name="T", age_range="30-39", base_currency=base,
        risk_tolerance="balanced", investment_horizon="long",
    ))


# --- the plan's four -----------------------------------------------------------------------


def test_usd_holding_bought_at_110_now_100_shows_currency_loss(repo):
    _add(repo, "BBB", "USD", 100.0, 100.0, purchase_date="2026-06-05")
    history = FakeHistory({"USDEUR=X": {"2026-06-05": 1.10}})
    service = _service({"USDEUR=X": 1.00}, history)
    assert service.fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 1

    summary = service.get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    h = summary.holdings[0]
    assert h.cost_basis == pytest.approx(1100.0)       # 100 USD x 10 x 1.10
    assert h.current_value == pytest.approx(1000.0)    # 100 USD x 10 x 1.00
    assert h.unrealized_pnl == pytest.approx(-100.0)   # price flat: pure currency loss
    assert h.entry_fx_rate == 1.10 and h.entry_fx_date == "2026-06-05"
    assert h.cost_at_today_fx is False
    assert summary.cost_at_today_fx_count == 0


def test_missing_entry_rate_falls_back_to_today_and_is_listed(repo):
    _add(repo, "AAA", "EUR", 100.0, 100.0)
    _add(repo, "BBB", "USD", 100.0, 120.0, purchase_date="2026-06-05")
    summary = _service({"USDEUR=X": 0.9}, FakeHistory({})).get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    by_symbol = {h.symbol: h for h in summary.holdings}
    assert by_symbol["BBB"].cost_basis == pytest.approx(900.0)   # today's 0.9
    assert by_symbol["BBB"].cost_at_today_fx is True
    assert by_symbol["AAA"].cost_at_today_fx is False            # base currency needs no rate
    assert summary.cost_at_today_fx_count == 1
    assert summary.cost_at_today_fx_symbols == ["BBB"]
    assert summary.unconverted_symbols == []


def test_migration_on_existing_db_keeps_rows(monkeypatch, tmp_path):
    db = tmp_path / "old.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(db))
    get_settings.cache_clear()
    with sqlite3.connect(db) as conn:  # holding_metadata as it was before D4
        conn.execute("""CREATE TABLE holding_metadata (
            entry_id INTEGER PRIMARY KEY, quantity REAL NOT NULL DEFAULT 0, purchase_date TEXT,
            is_external INTEGER NOT NULL DEFAULT 0, asset_type TEXT NOT NULL DEFAULT '',
            regions_json TEXT NOT NULL DEFAULT '[]', sectors_json TEXT NOT NULL DEFAULT '[]',
            themes_json TEXT NOT NULL DEFAULT '[]')""")
        conn.execute("INSERT INTO holding_metadata (entry_id, quantity, purchase_date) "
                     "VALUES (7, 3.5, '2024-01-02')")
    init_db()
    init_db()  # re-running the migration is harmless
    meta = AppRepository().get_holding_metadata(7)
    assert meta.quantity == 3.5 and meta.purchase_date == "2024-01-02"
    assert meta.entry_fx_rate is None and meta.entry_fx_date is None and meta.entry_fx_pair is None
    get_settings.cache_clear()


def test_backfill_fills_the_rate_from_nearest_earlier_trading_day(repo):
    # 2026-06-07 is a Sunday: the Friday close applies.
    entry_id = _add(repo, "BBB", "USD", 100.0, 100.0, purchase_date="2026-06-07")
    history = FakeHistory({"USDEUR=X": {"2026-06-04": 1.07, "2026-06-05": 1.08, "2026-06-08": 1.20}})
    assert _service({}, history).fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 1
    meta = repo.get_holding_metadata(entry_id)
    assert (meta.entry_fx_rate, meta.entry_fx_date, meta.entry_fx_pair) == (1.08, "2026-06-07", "USDEUR=X")
    assert history.calls == [("USDEUR=X", "2026-05-28", "2026-06-07")]
    # A second run has nothing to do.
    assert _service({}, history).fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 0
    assert len(history.calls) == 1


# --- edge cases ----------------------------------------------------------------------------


def test_same_currency_holding_needs_no_rate(repo):
    _add(repo, "AAA", "EUR", 100.0, 110.0, purchase_date="2026-06-05")
    history = FakeHistory({})
    service = _service({}, history)
    assert service.fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 0
    assert history.calls == []
    h = service.get_portfolio_summary(DEFAULT_PROFILE_ID, repo).holdings[0]
    assert h.cost_basis == pytest.approx(1000.0) and h.cost_at_today_fx is False


def test_base_change_invalidates_stored_rate_until_refilled(repo):
    _add(repo, "BBB", "USD", 100.0, 100.0, purchase_date="2026-06-05")
    history = FakeHistory({"USDEUR=X": {"2026-06-05": 0.9}, "USDGBP=X": {"2026-06-05": 0.8}})
    _service({}, history).fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo)

    _set_base(repo, "GBP")
    service = _service({"USDGBP=X": 0.75}, history)
    summary = service.get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.holdings[0].cost_basis == pytest.approx(750.0)  # not the EUR-based 0.9
    assert summary.cost_at_today_fx_symbols == ["BBB"]

    assert service.fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 1
    summary = service.get_portfolio_summary(DEFAULT_PROFILE_ID, repo)
    assert summary.holdings[0].cost_basis == pytest.approx(800.0)
    assert summary.cost_at_today_fx_count == 0


def test_new_purchase_date_clears_stored_rate(repo):
    entry_id = _add(repo, "BBB", "USD", 100.0, 100.0, purchase_date="2026-06-05")
    repo.set_entry_fx(entry_id, 1.1, "2026-06-05", "USDEUR=X")
    repo.save_holding_metadata(entry_id=entry_id, quantity=20.0, purchase_date="2026-06-05")
    assert repo.get_holding_metadata(entry_id).entry_fx_rate == 1.1  # same date: kept
    repo.save_holding_metadata(entry_id=entry_id, quantity=20.0, purchase_date="2026-03-02")
    assert repo.get_holding_metadata(entry_id).entry_fx_rate is None


def test_failure_stores_nothing_stops_the_batch_and_starts_cooldown(repo):
    _add(repo, "BBB", "USD", 100.0, 100.0, purchase_date="2026-06-05")
    _add(repo, "CCC", "USD", 50.0, 50.0, purchase_date="2026-06-05")
    history = FakeHistory({}, fail=True)
    assert _service({}, history).fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 0
    assert len(history.calls) == 1        # stopped at the first failure
    assert _service({}, history).fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 0
    assert len(history.calls) == 1        # cooldown: no new network call
    assert all(m.entry_fx_rate is None for m in repo.get_all_holding_metadata(DEFAULT_PROFILE_ID).values())


def test_no_data_for_one_holding_skips_it_without_cooldown(repo):
    first = _add(repo, "BBB", "USD", 100.0, 100.0, purchase_date="2026-06-05")
    second = _add(repo, "CCC", "GBP", 50.0, 50.0, purchase_date="2026-06-05")
    history = FakeHistory({"GBPEUR=X": {"2026-06-05": 1.17}})  # nothing for USDEUR=X
    assert _service({}, history).fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 1
    assert len(history.calls) == 2  # went on past the holding with no data
    assert repo.get_holding_metadata(first).entry_fx_rate is None
    assert repo.get_holding_metadata(second).entry_fx_rate == 1.17
    assert not fx_module.cooling_down()


def test_no_purchase_date_uses_the_day_it_was_added(repo):
    entry_id = _add(repo, "BBB", "USD", 100.0, 100.0)
    today = datetime.now(UTC).date().isoformat()
    history = FakeHistory({"USDEUR=X": {today: 0.95}})
    assert _service({}, history).fill_entry_fx_rates(DEFAULT_PROFILE_ID, repo) == 1
    meta = repo.get_holding_metadata(entry_id)
    assert meta.entry_fx_rate == 0.95 and meta.entry_fx_date == today


def test_record_entry_fx_never_raises(repo, monkeypatch):
    entry_id = _add(repo, "BBB", "USD", 100.0, 100.0, purchase_date="2026-06-05")

    def boom(self, *a, **k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(PortfolioService, "fill_entry_fx_rates", boom)
    record_entry_fx(repo, entry_id)  # logs, does not raise
    assert repo.get_holding_metadata(entry_id).entry_fx_rate is None


def test_save_holding_via_api_succeeds_without_fx(monkeypatch, tmp_path):
    from investapp.app import create_app

    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "api.db"))
    get_settings.cache_clear()

    def down(self, pair, start, end):
        raise RuntimeError("network down")

    monkeypatch.setattr(FxService, "_fetch_history", down)
    client = TestClient(create_app())
    response = client.post("/api/watchlist/", json={
        "symbol": "BBB", "name": "B", "asset_id": "bbb", "entry_price": 100.0,
        "price_currency": "USD", "quantity": 10, "purchase_date": "2026-06-05",
    })
    assert response.status_code == 201
    meta = AppRepository().get_holding_metadata(response.json()["entry_id"])
    assert meta.quantity == 10 and meta.entry_fx_rate is None
    get_settings.cache_clear()


def test_save_holding_via_api_stores_purchase_date_rate(monkeypatch, tmp_path):
    from investapp.app import create_app

    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "api.db"))
    get_settings.cache_clear()
    monkeypatch.setattr(FxService, "_fetch_history",
                        lambda self, pair, start, end: [{"recorded_at": "2026-06-05", "price": 0.88}])
    client = TestClient(create_app())
    response = client.post("/api/watchlist/", json={
        "symbol": "BBB", "name": "B", "asset_id": "bbb", "entry_price": 100.0,
        "price_currency": "USD", "quantity": 10, "purchase_date": "2026-06-05",
    })
    assert response.status_code == 201
    meta = AppRepository().get_holding_metadata(response.json()["entry_id"])
    assert (meta.entry_fx_rate, meta.entry_fx_pair) == (0.88, "USDEUR=X")
    get_settings.cache_clear()


def test_history_bars_use_exchange_dates(monkeypatch):
    """Yahoo FX bars start at 23:00 UTC the day before in summer; label them with London dates."""
    payload = {"chart": {"result": [{
        "meta": {"currency": "EUR", "exchangeTimezoneName": "Europe/London"},
        "timestamp": [1780786800, 1781046000],  # 2026-06-06T23:00Z, 2026-06-09T23:00Z
        "indicators": {"quote": [{"close": [0.91, 0.92]}]},
    }]}}

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return payload

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **k):
            return FakeResponse()

    monkeypatch.setattr(providers_module.httpx, "Client", FakeClient)
    yahoo = YahooQuoteProvider()
    local = yahoo.fetch_historical_prices("USDEUR=X", "2026-06-01", "2026-06-10", exchange_dates=True)
    assert [r["recorded_at"] for r in local] == ["2026-06-07", "2026-06-10"]
    utc = yahoo.fetch_historical_prices("USDEUR=X", "2026-06-01", "2026-06-10")
    assert [r["recorded_at"] for r in utc] == ["2026-06-06", "2026-06-09"]  # default unchanged
