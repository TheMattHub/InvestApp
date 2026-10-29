"""ai_payload: fail-closed profile allow-list, snapshot trimming, percent-only weights."""
from investapp.models import (
    AllocationBreakdown, AllocationBucket, EnrichedHolding, FundamentalsSnapshot,
    InvestmentHorizon, PortfolioSummary, RiskTolerance, UserProfile,
)
from investapp.services.ai_payload import profile_view, render, snapshot_view, weights_view


def _profile() -> UserProfile:
    return UserProfile(
        display_name="Mario Rossi", age_range="25-34", country="Italy",
        risk_tolerance=RiskTolerance.growth, investment_horizon=InvestmentHorizon.long,
        lump_sum_amount=12345.0, monthly_budget=250.0, trading_platforms=["Fineco"],
        preferred_regions=["Europe"],
    )


def test_profile_view_exposes_only_allow_list() -> None:
    view = profile_view(_profile())
    assert set(view) == {
        "risk_tolerance", "investment_horizon", "objectives", "trading_style", "preferred_regions",
        "preferred_sectors", "excluded_sectors", "preferred_assets", "dividend_preference",
        "esg_preference", "base_currency", "suitability_profile",
    }
    text = render(view)
    for secret in ("Mario", "12345", "250", "Fineco", "25-34", "notification"):
        assert secret not in text
    assert view["risk_tolerance"] == "growth"


def test_profile_view_is_fail_closed_for_new_fields() -> None:
    class Extended(UserProfile):
        iban: str = "IT60X0542811101000000123456"

    assert "iban" not in profile_view(Extended(**_profile().model_dump()))


def test_snapshot_view_drops_volatile_fields() -> None:
    snap = FundamentalsSnapshot(
        symbol="ENI.MI", fetched_at="2026-10-29T00:00:00Z", kind="stock", sector="Energy",
        metrics={"roe": 0.1}, data_gaps=["no_quarterly"], content_hash="abc",
    )
    view = snapshot_view(snap)
    assert "fetched_at" not in view and "content_hash" not in view and "data_gaps" not in view
    assert view["symbol"] == "ENI.MI" and view["metrics"] == {"roe": 0.1}


def test_render_is_deterministic() -> None:
    assert render({"b": 1, "a": [2, {"d": 1, "c": 2}]}) == render({"a": [2, {"c": 2, "d": 1}], "b": 1})


def _holding(symbol: str, value: float | None, currency: str | None) -> EnrichedHolding:
    return EnrichedHolding(
        entry_id=1, profile_id="p", symbol=symbol, asset_id=symbol, name=symbol, entry_price=None,
        price_currency=currency, notes="", added_at="x", quantity=3.0, purchase_date=None,
        is_external=False, asset_type="etf", regions=[], sectors=[], themes=[], current_value=value,
    )


def _bucket(label: str, pct: float) -> AllocationBucket:
    return AllocationBucket(
        label=label, allocation_pct=pct, market_value=777.77, cost_basis=555.55, holdings_count=1)


def test_weights_view_percentages_only_and_excludes_unconverted() -> None:
    summary = PortfolioSummary(
        profile_id="p", generated_at="x", holdings_count=4, holdings_with_quantity=4,
        total_cost_basis=0, total_current_value=1000, total_unrealized_pnl=0,
        total_unrealized_pnl_pct=0, price_data_coverage=4, base_currency="EUR",
        holdings=[_holding("AAA", 750.0, "EUR"), _holding("BBB", 250.0, "USD"),
                  _holding("CCC", None, "ZAR"), _holding("DDD", 999.0, "JPY")],
        unconverted_symbols=["DDD"],
    )
    allocation = AllocationBreakdown(
        profile_id="p", generated_at="x", total_market_value=1000,
        by_asset_type=[_bucket("etf", 100.0)], by_region=[_bucket("Europe", 66.666)],
        by_sector=[_bucket("tech", 33.333)], by_theme=[], by_risk_level=[],
    )
    view = weights_view(summary, allocation)
    assert view["by_asset"] == {"AAA": 75.0, "BBB": 25.0}
    assert view["by_currency"] == {"EUR": 75.0, "USD": 25.0}
    assert view["by_region"] == {"Europe": 66.7}
    assert view["by_sector"] == {"tech": 33.3}
    assert view["by_asset_type"] == {"etf": 100.0}
    text = render(view)
    for amount in ("777", "555", "1000", "750", "999"):
        assert amount not in text
