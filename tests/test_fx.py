"""Unit tests for FxService — cached FX rates into the base currency."""
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.services import fx as fx_module
from investapp.services.fx import FxService, normalize_currency
from investapp.services.providers import QuoteSnapshot
from investapp.storage import AppRepository, get_connection, init_db


_REAL_FETCH_RATES = FxService._fetch_rates  # captured before conftest stubs it


@pytest.fixture(autouse=True)
def _real_fetch_rates(monkeypatch):
    """conftest stubs _fetch_rates suite-wide; these tests exercise it via a fake provider."""
    monkeypatch.setattr(FxService, "_fetch_rates", _REAL_FETCH_RATES)


@pytest.fixture(autouse=True)
def _reset_cooldown(monkeypatch):
    monkeypatch.setattr(fx_module, "_last_failed_at", None)


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "fx.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


class FakeProvider:
    def __init__(self, rates: dict[str, float]):
        self.rates = rates
        self.calls: list[list[str]] = []

    def fetch_quotes(self, symbols):
        self.calls.append(list(symbols))
        return {
            s: QuoteSnapshot(s, self.rates[s], None, "", "fake")
            for s in symbols if s in self.rates
        }


def _age_rate(pair: str, hours: int) -> None:
    ts = (datetime.now(UTC) - timedelta(hours=hours)).replace(microsecond=0).isoformat()
    with get_connection() as conn:
        conn.execute("UPDATE fx_rates SET fetched_at = ? WHERE pair = ?", (ts, pair))


def test_base_currency_rate_is_one(repo):
    provider = FakeProvider({})
    assert FxService(repo, provider).rates_to("EUR", {"EUR"}) == {"EUR": 1.0}
    assert provider.calls == []


def test_fresh_cached_rate_used_without_fetch(repo):
    repo.upsert_fx_rates({"USDEUR=X": 0.9})
    provider = FakeProvider({})
    assert FxService(repo, provider).rates_to("EUR", {"USD"}) == {"USD": 0.9}
    assert provider.calls == []


def test_missing_rate_fetched_and_stored(repo):
    provider = FakeProvider({"USDEUR=X": 0.92})
    assert FxService(repo, provider).rates_to("EUR", {"USD"}) == {"USD": 0.92}
    assert repo.get_fx_rates(["USDEUR=X"])["USDEUR=X"][0] == 0.92


def test_stale_rate_refreshed(repo):
    repo.upsert_fx_rates({"USDEUR=X": 0.80})
    _age_rate("USDEUR=X", 25)
    provider = FakeProvider({"USDEUR=X": 0.93})
    assert FxService(repo, provider).rates_to("EUR", {"USD"}) == {"USD": 0.93}
    assert repo.get_fx_rates(["USDEUR=X"])["USDEUR=X"][0] == 0.93
    assert len(provider.calls) == 1


def test_fetch_failure_falls_back_to_stale_rate(repo):
    repo.upsert_fx_rates({"USDEUR=X": 0.88})
    _age_rate("USDEUR=X", 25)
    assert FxService(repo, FakeProvider({})).rates_to("EUR", {"USD"}) == {"USD": 0.88}


def test_unknown_currency_omitted(repo):
    assert FxService(repo, FakeProvider({})).rates_to("EUR", {"XYZ"}) == {}


def test_base_currency_other_than_eur(repo):
    provider = FakeProvider({"EURUSD=X": 1.08})
    assert FxService(repo, provider).rates_to("USD", {"EUR"}) == {"EUR": 1.08}
    assert provider.calls == [["EURUSD=X"]]


def test_normalize_currency():
    assert normalize_currency("usd") == "USD"
    assert normalize_currency("") is None
    assert normalize_currency(None) is None


def test_no_retry_within_cooldown_after_failure(repo, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(fx_module.time, "monotonic", lambda: clock[0])
    provider = FakeProvider({})  # returns nothing -> failed fetch
    svc = FxService(repo, provider)
    svc.rates_to("EUR", {"USD"})
    assert len(provider.calls) == 1
    clock[0] += 60
    svc.rates_to("EUR", {"USD"})
    assert len(provider.calls) == 1  # cooldown: no provider call


def test_fetch_retried_after_cooldown(repo, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(fx_module.time, "monotonic", lambda: clock[0])
    provider = FakeProvider({})
    svc = FxService(repo, provider)
    svc.rates_to("EUR", {"USD"})
    clock[0] += fx_module._FAILURE_COOLDOWN_S + 1
    svc.rates_to("EUR", {"USD"})
    assert len(provider.calls) == 2


def test_cooldown_serves_stale_rate(repo, monkeypatch):
    monkeypatch.setattr(fx_module, "_last_failed_at", fx_module.time.monotonic())
    repo.upsert_fx_rates({"USDEUR=X": 0.88})
    _age_rate("USDEUR=X", 100)
    provider = FakeProvider({"USDEUR=X": 0.99})
    assert FxService(repo, provider).rates_to("EUR", {"USD"}) == {"USD": 0.88}
    assert provider.calls == []
