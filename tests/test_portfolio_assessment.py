"""Portfolio assessment: privacy gate, percent-only payload, caps routing, local amounts."""
import json
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.models import (
    AiResult, AllocationBreakdown, AllocationBucket, EnrichedHolding, InvestmentHorizon,
    PortfolioSummary, RiskTolerance, UserProfile,
)
from investapp.services import market_context
from investapp.services import portfolio_assessment as pa
from investapp.services.ai_privacy import PrivacyViolation, check_cloud_request
from investapp.services.analysis import slot
from investapp.services.app_settings import AppSettingsService
from investapp.services.caps import current_caps
from investapp.storage import AppRepository, init_db

# conftest replaces the module attribute with a no-op; keep the real one for the job tests.
_real_monthly_job = pa.run_monthly_job


class FakeClient:
    def __init__(self, reply: str = "", configured: bool = True):
        self.reply, self.configured = reply, configured
        self.requests: list = []

    def is_configured(self):
        return self.configured

    def estimate_cost(self, req, input_tokens=None):
        return 0.05

    def complete(self, req, input_tokens_estimate=None):
        self.requests.append(req)
        return AiResult(text=self.reply, provider="anthropic", model="fake-model", input_tokens=10,
                        output_tokens=5, cost_usd=0.07, stop_reason="end_turn")


def _holding(symbol, qty, value, currency, regions):
    return EnrichedHolding(
        entry_id=1, profile_id="default", symbol=symbol, asset_id=symbol.lower(), name=symbol,
        entry_price=None, price_currency=currency, notes="", added_at="x", quantity=qty,
        purchase_date=None, is_external=False, asset_type="etf", regions=regions, sectors=[],
        themes=[], current_value=value, cost_basis=value - 11.11)


def _bucket(label, pct, value):
    return AllocationBucket(label=label, allocation_pct=pct, market_value=value, cost_basis=0,
                            holdings_count=1)


class FakePortfolio:
    """Two ETFs: AAA (qty 75, worth 750, Europe, EUR) and BBB (qty 25, worth 250, US, USD)."""

    def get_portfolio_summary(self, profile_id, repo):
        return PortfolioSummary(
            profile_id=profile_id, generated_at="x", holdings_count=2, holdings_with_quantity=2,
            total_cost_basis=977.78, total_current_value=1000.0, total_unrealized_pnl=22.22,
            total_unrealized_pnl_pct=2.27, price_data_coverage=2, base_currency="EUR",
            holdings=[_holding("AAA", 75, 750.0, "EUR", ["Europe"]),
                      _holding("BBB", 25, 250.0, "USD", ["United States"])])

    def get_allocation_breakdown(self, profile_id, repo):
        return AllocationBreakdown(
            profile_id=profile_id, generated_at="x", total_market_value=1000.0,
            by_asset_type=[_bucket("etf", 100.0, 1000.0)],
            by_region=[_bucket("Europe", 75.0, 750.0), _bucket("United States", 25.0, 250.0)],
            by_sector=[_bucket("diversified", 100.0, 1000.0)], by_theme=[], by_risk_level=[],
            base_currency="EUR")


class NoMacro:
    def get_context(self):
        return []


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "pa.db"))
    get_settings.cache_clear()
    init_db()
    monkeypatch.setattr(market_context, "load_catalog", lambda: [])
    r = AppRepository()
    r.save_profile(UserProfile(
        display_name="Mario", age_range="35-44", risk_tolerance=RiskTolerance.balanced,
        investment_horizon=InvestmentHorizon.long, lump_sum_amount=900.0, monthly_budget=100.0))
    AppSettingsService(r).save({"ai_provider": "anthropic", "ai_share_portfolio_weights": "1"})
    yield r
    slot.release_ai_slot()
    get_settings.cache_clear()


def _service(repo, client):
    return pa.PortfolioAssessmentService(repo, client, AppSettingsService(repo),
                                         portfolio=FakePortfolio(), macro=NoMacro())


def _reply(proposed_caps=(), rebalancing=()) -> str:
    return json.dumps({
        "diagnosis": "Concentrated in Europe.",
        "scores": {k: 3 for k in pa.SCORE_KEYS},
        "proposed_caps": list(proposed_caps), "rebalancing": list(rebalancing)})


def _idea(dimension, label, direction, target):
    return {"area": {"dimension": dimension, "label": label}, "direction": direction,
            "target_pct": target, "reason": "r"}


def test_refuses_when_sharing_off_with_cloud_provider(repo) -> None:
    AppSettingsService(repo).save({"ai_share_portfolio_weights": "0"})
    fake = FakeClient(_reply())
    with pytest.raises(PrivacyViolation) as exc:
        _service(repo, fake).run()
    assert str(exc.value) == ("Portfolio assessment needs 'Share portfolio weights' turned on in "
                              "Settings, or a local model.")
    assert fake.requests == [] and repo.latest_portfolio_assessment() is None


def test_local_provider_runs_with_sharing_off(repo) -> None:
    AppSettingsService(repo).save({"ai_provider": "local", "ai_share_portfolio_weights": "0"})
    assert _service(repo, FakeClient(_reply())).run().status == "done"


def test_payload_has_percentages_and_no_personal_values(repo) -> None:
    fake = FakeClient(_reply())
    _service(repo, fake).run()
    req = fake.requests[0]
    assert req.uses_portfolio_weights and req.tier == 2 and req.effort == "low"
    payload = json.loads(req.prompt)
    assert payload["weights_pct_of_holdings"]["by_asset"] == {"AAA": "75.0%", "BBB": "25.0%"}
    assert payload["weights_pct_of_holdings"]["by_currency"] == {"EUR": "75.0%", "USD": "25.0%"}
    for secret in ("750", "1000", "977", "22.22", "900", "Mario", "notification"):
        assert secret not in req.prompt


def test_weights_near_held_symbols_do_not_trip_backstop(repo) -> None:
    """AAA holds 75 units and weighs 75.0%: the % sign keeps the backstop quiet."""
    fake = FakeClient(_reply())
    _service(repo, fake).run()
    forbidden = {75.0, 25.0, 750.0, 250.0, 1000.0, 977.78, 22.22, 900.0, 100.0}
    check_cloud_request(fake.requests[0], True, forbidden, {"AAA", "BBB"})  # does not raise


def test_proposals_routed_to_apply_proposals(repo) -> None:
    fake = FakeClient(_reply(proposed_caps=[
        {"cap_key": "single_stock", "value": 0.04, "reason": "tighten"},
        {"cap_key": "region", "value": 80, "reason": "loosen, given in percent"},
        {"cap_key": "bogus", "value": 0.1, "reason": "unknown"},
    ]))
    result = _service(repo, fake).run()
    statuses = {(c["cap_key"], c["status"], c["source"]) for c in result.cap_changes}
    assert statuses == {("single_stock", "applied", "ai_assessment"),
                        ("region", "pending", "ai_assessment")}
    caps = current_caps(repo, AppSettingsService(repo))
    assert caps["single_stock"] == pytest.approx(0.04) and caps["region"] == pytest.approx(0.75)


def test_rebalancing_amounts_computed_locally(repo) -> None:
    # target_pct is a percent of holdings (1000); increases are capped by deployable (500)
    repo.save_profile(UserProfile(
        display_name="Mario", age_range="35-44", risk_tolerance=RiskTolerance.balanced,
        investment_horizon=InvestmentHorizon.long, lump_sum_amount=500.0, monthly_budget=0.0))
    fake = FakeClient(_reply(rebalancing=[
        _idea("region", "United States", "increase", 40),   # 400 - 250 = 150
        _idea("region", "Europe", "decrease", 30),          # 750 - 300 = 450
        _idea("currency", "USD", "increase", 90),           # 900 - 250 = 650 -> capped at 500
    ]))
    result = _service(repo, fake).run()
    rows = [(r["area"]["label"], r["direction"], r["amount"], r["currency"])
            for r in result.rebalancing_amounts]
    assert rows == [("United States", "increase", 150.0, "EUR"),
                    ("Europe", "decrease", 450.0, "EUR"), ("USD", "increase", 500.0, "EUR")]
    assert result.rebalancing_amounts[1]["current_pct"] == 75.0


def test_target_pct_clamped_to_current_caps(repo) -> None:
    fake = FakeClient(_reply(rebalancing=[_idea("region", "Europe", "increase", 95)]))
    result = _service(repo, fake).run()
    assert result.rebalancing[0].target_pct == 75.0  # region cap 0.75
    assert result.rebalancing_amounts[0]["amount"] == 0.0  # 0.75 * 1000 - 750


def test_unknown_rebalancing_label_dropped(repo) -> None:
    fake = FakeClient(_reply(rebalancing=[
        _idea("region", "Japan", "increase", 10),
        {"area": "Europe", "direction": "increase", "target_pct": 10, "reason": "old shape"},
        _idea("sector", "Europe", "increase", 10),  # a region label under the wrong dimension
        _idea("asset_type", "etf", "decrease", 80),
    ]))
    result = _service(repo, fake).run()
    assert [(i.area.dimension, i.area.label) for i in result.rebalancing] == [("asset_type", "etf")]


def test_unparseable_reply_stored_without_cap_changes(repo) -> None:
    fake = FakeClient("I think your portfolio is fine. {not json")
    result = _service(repo, fake).run()
    assert result.status == "unparseable" and result.cost_usd == 0.07
    assert repo.list_cap_changes() == []
    stored = pa.latest(repo)
    assert stored.status == "unparseable" and stored.assessment_id == result.assessment_id


def test_latest_round_trips_a_done_assessment(repo) -> None:
    fake = FakeClient(_reply(rebalancing=[_idea("region", "Europe", "decrease", 50)]))
    result = _service(repo, fake).run()
    stored = pa.latest(repo)
    assert stored == result


def test_monthly_job_skips_when_not_configured_sharing_off_or_busy(repo, monkeypatch) -> None:
    fake = FakeClient(_reply())
    monkeypatch.setattr(pa, "PortfolioService", FakePortfolio)

    fake.configured = False
    assert _real_monthly_job(repo, fake) is None
    fake.configured = True

    AppSettingsService(repo).save({"ai_share_portfolio_weights": "0"})
    assert _real_monthly_job(repo, fake) is None
    AppSettingsService(repo).save({"ai_share_portfolio_weights": "1"})

    assert slot.try_acquire_ai_slot("segment_analysis")
    assert _real_monthly_job(repo, fake) is None
    slot.release_ai_slot()
    assert fake.requests == []

    assert _real_monthly_job(repo, fake).status == "done"
    assert slot.current_job() is None


class FakePortfolio50k(FakePortfolio):
    """Holdings 50k: US 35k (70%), Europe 15k (30%)."""

    def get_portfolio_summary(self, profile_id, repo):
        return super().get_portfolio_summary(profile_id, repo).model_copy(update={
            "total_current_value": 50000.0,
            "holdings": [_holding("AAA", 150, 15000.0, "EUR", ["Europe"]),
                         _holding("BBB", 350, 35000.0, "EUR", ["United States"])]})

    def get_allocation_breakdown(self, profile_id, repo):
        return super().get_allocation_breakdown(profile_id, repo).model_copy(update={
            "total_market_value": 50000.0,
            "by_region": [_bucket("Europe", 30.0, 15000.0),
                          _bucket("United States", 70.0, 35000.0)]})


def test_r3_target_pct_and_amounts_share_the_holdings_base(repo) -> None:
    """R3: weights are sent as % of holdings, so target_pct is read the same way."""
    repo.save_profile(UserProfile(
        display_name="Mario", age_range="35-44", risk_tolerance=RiskTolerance.balanced,
        investment_horizon=InvestmentHorizon.long, lump_sum_amount=50000.0, monthly_budget=0.0))
    fake = FakeClient(_reply(rebalancing=[_idea("region", "United States", "decrease", 60)]))
    service = pa.PortfolioAssessmentService(repo, fake, AppSettingsService(repo),
                                            portfolio=FakePortfolio50k(), macro=NoMacro())
    result = service.run()
    row = result.rebalancing_amounts[0]
    assert (row["current_pct"], row["target_pct"], row["amount"]) == (70.0, 60.0, 5000.0)
