"""The savings goal and whether the plan gets there."""
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.models import SavingsGoal, TransactionInput
from investapp.services.profile import ProfileService
from investapp.services.savings_goal import future_value, monthly_needed, months_until, progress
from investapp.services.transactions import TransactionService
from investapp.storage import AppRepository, init_db

YEAR = datetime.now(UTC).year
PROFILE = ProfileService().default_profile().model_copy(update={"monthly_budget": 600})


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    init_db()
    repo = AppRepository()
    TransactionService().apply(add=[TransactionInput(
        symbol="VWCE.DE", kind="buy", quantity=100, price=100, currency="EUR")])
    repo.save_price_snapshot("VWCE.DE", 100, "EUR", None, "test")
    return repo


def test_growth_maths() -> None:
    assert future_value(1000, 0, 24, 0.1) == pytest.approx(1210)
    assert future_value(1000, 100, 12, 0.0) == pytest.approx(2200)
    need = monthly_needed(50_000, 10_000, 120, 0.03)
    assert future_value(10_000, need, 120, 0.03) == pytest.approx(50_000)
    assert monthly_needed(100, 1000, 12, 0.03) == 0
    assert months_until(date(2027, 1, 1), date(2026, 12, 31)) == 1
    assert months_until(date(2020, 1, 1), date(2026, 12, 31)) == 0


@pytest.mark.parametrize("amount, years, status", [
    (10_000, 10, "reached"), (60_000, 10, "ahead"), (95_000, 10, "on_track"),
    (300_000, 10, "behind"), (300_000, -1, "missed")])
def test_status(repo, amount, years, status) -> None:
    goal = SavingsGoal(name="House", amount=amount, target_date=date(YEAR + years, 12, 1))
    p = progress(repo, goal, PROFILE)
    assert p.status == status and p.value == 10_000
    assert p.cautious <= p.expected
    if status == "behind":
        assert p.monthly_needed > 600 and not p.soon


def test_soon(repo) -> None:
    goal = SavingsGoal(name="Car", amount=60_000, target_date=date(YEAR + 2, 12, 1))
    assert progress(repo, goal, PROFILE).soon


def test_endpoints_and_backup(repo, monkeypatch, tmp_path) -> None:
    client = TestClient(create_app())
    url = "/api/portfolio/goal"
    assert client.get(url).status_code == 404
    repo.save_profile(PROFILE)
    assert client.get(url).json() is None
    body = {"name": " House ", "amount": 60_000, "target_date": f"{YEAR + 10}-06-01"}
    assert client.put(url, json=body).json()["goal"]["name"] == "House"
    for bad in ({"name": " "}, {"amount": 0}, {"target_date": f"{YEAR - 1}-01-01"},
                {"target_date": "9999-01-01"}, {"target_date": "soon"}):
        assert client.put(url, json={**body, **bad}).status_code == 422
    assert client.get(url).json()["goal"]["amount"] == 60_000

    backup = repo.export_data()
    assert client.delete(url).status_code == 204 and client.get(url).json() is None
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "other.db"))
    get_settings.cache_clear()
    init_db()
    assert repo.import_data(backup)["savings_goals"] == 1
    assert repo.get_goal().name == "House"
