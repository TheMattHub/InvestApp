"""Privacy guard: cloud AI payloads must never carry amounts or quantities."""
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import AiRequest, InvestmentHorizon, RiskTolerance, UserProfile
from investapp.services.ai_privacy import (
    PrivacyViolation, check_cloud_request, forbidden_numbers, held_symbols,
)
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, get_connection, init_db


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
        check_cloud_request(_req("I hold 137 shares"), False, {137.0})


def test_forbidden_integer_in_system_raises() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req(system="qty 137"), False, {137.0})


def test_number_match_is_token_based() -> None:
    check_cloud_request(_req("value 1370 and 13"), False, {137.0})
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


def test_plain_decimals_are_not_thousands_groups() -> None:
    check_cloud_request(_req("P/E 3.7, yield 0.37%"), False, {37.0, 370.0 / 10})
    check_cloud_request(_req("ROE 12.50"), False, {1250.0})


def test_small_integers_are_not_matched_without_context() -> None:
    check_cloud_request(_req("date 2026-10-29, 10 of 12"), False, {10.0, 37.0}, {"VWCE.DE"})


def test_small_quantity_near_symbol_blocked() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("VWCE.DE: 7 units"), False, {7.0}, {"VWCE.DE"})
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("vwce.de has 7"), False, {7.0}, {"VWCE.DE"})


def test_small_number_elsewhere_allowed() -> None:
    check_cloud_request(_req("Q3 margin 7 pts"), False, {7.0}, {"VWCE.DE"})


def test_small_number_near_unit_word_blocked() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("I own 7 shares"), False, {7.0}, set())


def test_short_symbol_matches_whole_token_only() -> None:
    check_cloud_request(_req("TOTAL 7 margin"), False, {7.0}, {"T"})


def test_percent_suffixed_numbers_ignored() -> None:
    check_cloud_request(_req("weight 34.5% and 1250%"), False, {34.5, 1250.0})
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("weight 34.5 total"), False, {34.5})


def test_small_fractional_still_matched() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("cost 12.37"), False, {12.37})


@pytest.mark.parametrize("text", ["1 250,50", "1 250,50", "1'250.50", "1.250,50"])
def test_space_nbsp_apostrophe_thousands(text: str) -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req(f"worth {text}"), False, {1250.5})


def test_forbidden_numbers_includes_current_value(repo: AppRepository) -> None:
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID, symbol="VWCE", name="x", asset_id="VWCE",
        entry_price=None, price_currency="EUR",
    )
    repo.save_holding_metadata(entry_id=entry.entry_id, quantity=4.0, is_external=True,
                               asset_type="etf", regions=["Europe"], sectors=["diversified"])
    with get_connection() as c:
        c.execute(
            "INSERT INTO asset_price_snapshots (symbol, recorded_at, price, price_currency, data_source)"
            " VALUES ('VWCE', '2026-10-29T00:00:00+00:00', 120.5, 'EUR', 'test')")
    assert 482.0 in forbidden_numbers(repo)


def test_space_separated_numbers_also_read_individually() -> None:
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("10 250 shares"), False, {250.0})
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("top 5 500"), False, {500.0})
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req("1 250,50"), False, {1250.5})


def test_nbsp_test_string_uses_real_nbsp() -> None:
    text = "1" + chr(0xA0) + "250,50"
    assert " " in text and " " not in text
    with pytest.raises(PrivacyViolation):
        check_cloud_request(_req(text), False, {1250.5})


def _holding(repo, symbol, qty, entry_price=None, currency="EUR"):
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID, symbol=symbol, name="x", asset_id=symbol,
        entry_price=entry_price, price_currency=currency,
    )
    repo.save_holding_metadata(entry_id=entry.entry_id, quantity=qty, is_external=True,
                               asset_type="etf", regions=["Europe"], sectors=["diversified"])


def _price(symbol, price, currency="EUR"):
    with get_connection() as c:
        c.execute(
            "INSERT INTO asset_price_snapshots (symbol, recorded_at, price, price_currency, data_source)"
            " VALUES (?, '2026-10-29T00:00:00+00:00', ?, ?, 'test')", (symbol, price, currency))


def test_held_symbols(repo: AppRepository) -> None:
    _holding(repo, "vwce.de", 3.0)
    repo.add_to_watchlist(profile_id=DEFAULT_PROFILE_ID, symbol="NOHOLD", name="x",
                          asset_id="NOHOLD", entry_price=None, price_currency="EUR")
    assert held_symbols(repo) == {"VWCE.DE"}


def test_forbidden_numbers_covers_totals_cost_and_pnl(repo: AppRepository) -> None:
    _holding(repo, "AAA", 10.0, entry_price=50.0)
    _price("AAA", 60.0)
    got = forbidden_numbers(repo)
    assert {10.0, 500.0, 600.0, 100.0} <= got  # qty, cost, value, pnl (also the totals)


def test_forbidden_numbers_minor_unit_normalised(repo: AppRepository) -> None:
    _holding(repo, "BBB.L", 20.0, entry_price=1500.0, currency="GBp")
    _price("BBB.L", 1600.0, "GBp")
    got = forbidden_numbers(repo)
    assert {300.0, 320.0} <= got  # 15 GBP x 20 and 16 GBP x 20, not the pence figures


def test_negative_pnl_blocks_both_signs(repo: AppRepository) -> None:
    _holding(repo, "LOSS", 10.0, entry_price=50.0)
    _price("LOSS", 30.0)  # value 300, P&L = -200
    got = forbidden_numbers(repo)
    for text in ("lost -200.00", "lost 200.00", "lost (200.00)"):
        with pytest.raises(PrivacyViolation):
            check_cloud_request(_req(text), False, got)


def test_gbp_pence_holding_blocks_raw_and_pound_amounts(repo: AppRepository) -> None:
    _holding(repo, "BBB.L", 20.0, entry_price=1500.0, currency="GBp")
    _price("BBB.L", 1600.0, "GBp")
    got = forbidden_numbers(repo)
    assert {30000.0, 32000.0, 300.0, 320.0} <= got  # raw pence and pound products


def test_watchlist_quantity_without_metadata_is_covered(repo: AppRepository, monkeypatch) -> None:
    entry = repo.add_to_watchlist(
        profile_id=DEFAULT_PROFILE_ID, symbol="ZZZ", name="x", asset_id="ZZZ",
        entry_price=None, price_currency="EUR",
    )
    patched = entry.model_copy(update={"quantity": 37.5})
    monkeypatch.setattr(repo, "get_watchlist", lambda profile_id=DEFAULT_PROFILE_ID: [patched])
    _price("ZZZ", 10.0)
    assert {37.5, 375.0} <= forbidden_numbers(repo)
    assert "ZZZ" in held_symbols(repo)
