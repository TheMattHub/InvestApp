"""This month's money divided towards the plan."""
import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.models import TransactionInput
from investapp.services.money_split import (
    BONDS,
    CASH,
    SHARES,
    _best,
    part_of_plan,
    split_amount,
    split_money,
)
from investapp.services.profile import ProfileService
from investapp.services.runtime import MonitoringWorkflow
from investapp.services.transactions import TransactionService
from investapp.services.universe_loader import load_universe
from investapp.storage import AppRepository

BALANCED = {SHARES: 0.55, BONDS: 0.30, CASH: 0.15}


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    client = TestClient(create_app())
    MonitoringWorkflow().prepare_first_start()
    repo = AppRepository()
    repo.client = client
    return repo


def own(repo, **values):
    for symbol, value in values.items():
        symbol = symbol.replace("_", ".")
        TransactionService().apply(add=[TransactionInput(
            symbol=symbol, kind="buy", quantity=1, price=value, currency="EUR")])
        repo.save_price_snapshot(symbol, value, "EUR", None, "test")


def split(repo, amount, monkeypatch):
    monkeypatch.setattr("investapp.services.money_split.ProfileService", _Balanced)
    profile = ProfileService().default_profile().model_copy(update={"country": "Italy"})
    result = split_money(repo, profile, amount)
    return result, {p.part: p for p in result.parts}


class _Balanced(ProfileService):
    def summarize_fit(self, profile):
        from investapp.services.profile import CORE_ALLOCATIONS
        fit = super().summarize_fit(profile)
        return fit.model_copy(update={"core_allocations": CORE_ALLOCATIONS["balanced"]})


@pytest.mark.parametrize("values, amount, expected", [
    ({SHARES: 0, BONDS: 0, CASH: 0}, 100, {SHARES: 55, BONDS: 30, CASH: 15}),
    ({SHARES: 550, BONDS: 300, CASH: 150}, 100, {SHARES: 55, BONDS: 30, CASH: 15}),
    ({SHARES: 900, BONDS: 0, CASH: 0}, 100, {SHARES: 0, BONDS: 200 / 3, CASH: 100 / 3}),
    ({SHARES: 1, BONDS: 1, CASH: 1}, 0, {SHARES: 0, BONDS: 0, CASH: 0})])
def test_split_amount(values, amount, expected) -> None:
    got = split_amount(amount, values, BALANCED)
    assert got == pytest.approx(expected)


def test_parts_of_the_built_in_lists() -> None:
    part = {a.symbol: part_of_plan(a) for a in load_universe()}
    assert part["VWCE.DE"] == part["AAPL.US"] == part["GDX.US"] == SHARES
    assert part["CSH2.L"] == CASH
    assert part["SGLD.L"] is part["GLD.US"] is None
    assert [s for s, p in part.items() if p is None and "." in s] and part["GS.US"] == SHARES


def test_bank_cash_is_unknown_so_it_takes_only_its_share(repo, monkeypatch) -> None:
    own(repo, VWCE_DE=7000, SGLD_L=500)
    result, parts = split(repo, 600, monkeypatch)
    assert result.cash_unknown and parts[CASH].current_pct is None
    assert parts[CASH].amount == 90 and parts[SHARES].amount == 0 and parts[BONDS].amount == 510
    assert result.left_out == {"SGLD.L": "not_in_plan"}
    assert sum(p.amount for p in result.parts) == 600


def test_ideas_prefer_broad_funds_already_held(repo, monkeypatch) -> None:
    repo.save_profile(ProfileService().default_profile().model_copy(update={"monthly_budget": 600}))
    MonitoringWorkflow().run_monitoring_cycle()
    own(repo, AAPL_US=100)
    _, parts = split(repo, 1000, monkeypatch)
    idea = parts[SHARES].idea
    assert not idea.owned and idea.symbol != "AAPL.US"  # one company is not "shares worldwide"
    assert not idea.symbol.endswith(".US")  # not sold to an Italian resident
    # Bonds are rarely in the ranking; the lists fill in, in the user's own currency.
    assert parts[BONDS].idea.currency == "EUR"
    own(repo, VWCE_DE=100)
    _, parts = split(repo, 1000, monkeypatch)
    idea = parts[SHARES].idea
    assert (idea.symbol, idea.owned) == ("VWCE.DE", True)
    assert idea.units == pytest.approx(parts[SHARES].amount / 100, abs=0.01)


def test_a_small_company_fund_never_stands_for_the_whole_market() -> None:
    lists = {a.symbol: a for a in load_universe()}
    profile = ProfileService().default_profile()
    best, _ = _best(SHARES, [], [lists["WSML.L"], lists["IWMO.L"]], profile, "EUR")
    assert "core" in best.themes and "Global" in best.regions


def test_endpoint(repo) -> None:
    assert repo.client.get("/api/portfolio/split").status_code == 404
    repo.save_profile(ProfileService().default_profile().model_copy(update={"monthly_budget": 600}))
    assert repo.client.get("/api/portfolio/split").json()["amount"] == 600
    assert repo.client.get("/api/portfolio/split?amount=50").json()["amount"] == 50
    for bad in ("-1", "nan", "inf"):
        assert repo.client.get(f"/api/portfolio/split?amount={bad}").status_code == 422
