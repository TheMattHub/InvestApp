"""Privacy guard: cloud AI payloads must never carry amounts or quantities."""
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import AiRequest, InvestmentHorizon, RiskTolerance, UserProfile
from investapp.services.ai_privacy import PrivacyViolation, check_cloud_request, forbidden_numbers
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "privacy.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _req(prompt: str = "hello", system: str = "sys", **kw) -> AiRequest:
    return AiRequest(tier=2, job_type="t", system=system, prompt=prompt, **kw)


def test_personal_data_flag_raises() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req(uses_personal_data=True), True, set())


def test_weights_need_sharing_enabled() -> None:
    req = _req(uses_portfolio_weights=True)
    with pytest.raises(PrivacyViolation):
        check_cloud_request(req, False, set())
    check_cloud_request(req, True, set())


def test_forbidden_integer_in_prompt_raises() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("I hold 37 shares"), False, {37.0})


def test_forbidden_integer_in_system_raises() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req(system="qty 37"), False, {37.0})


def test_number_match_is_token_based() -> None:
    check_cloud_request(_req("value 370 and 1370"), False, {37.0})
    check_cloud_request(_req("value 1000"), False, {100.0})


def test_fractional_value_matches_two_decimal_string() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("worth 1250.50 total"), False, {1250.5})


def test_thousands_separators_and_comma_decimal() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("worth 1,250.50"), False, {1250.5})
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("worth 1.250,50"), False, {1250.5})
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("worth 12,000"), False, {12000.0})


def test_empty_forbidden_passes() -> None:
    check_cloud_request(_req("anything 1 2 3"), False, set())


def test_forbidden_numbers_collects_amounts(repo: AppRepository) -> None:
    repo.save_profile(UserProfile(
        display_name="T", age_range="25-34", risk_tolerance=RiskTolerance.growth,
        investment_horizon=InvestmentHorizon.long, lump_sum_amount=5000.0, monthly_budget=250.0,
    ))
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID, symbol="CSPX", name="x", asset_id="CSPX",
        entry_price=500.0, price_currency="EUR",
    )
    repo.save_holding_metadata(entry_id=entry.entry_id, quantity=10.0, is_external=True,
                               asset_type="etf", regions=["Europe"], sectors=["diversified"])
    got = forbidden_numbers(repo)
    assert {10.0, 5000.0, 250.0}.issubset(got)  # quantity, entry cost 500*10, budgets
    assert 0.0 not in got


def test_forbidden_numbers_empty_db(repo: AppRepository) -> None:
    assert forbidden_numbers(repo) == set()
