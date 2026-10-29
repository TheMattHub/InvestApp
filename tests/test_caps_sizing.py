"""Caps store and deterministic sizing (Phase B Task 6, amended by B2/B8/B11/B17 and the
controller rulings: P = holdings + deployable, asset-class/style tags are not sectors)."""
import csv
import json
from pathlib import Path

import pytest

from investapp.config import PROJECT_ROOT, get_settings
from investapp.models import (
    AllocationBreakdown,
    AssetCandidate,
    BlendedView,
    EnrichedHolding,
    PortfolioSummary,
    UserProfile,
)
from investapp.services import caps as caps_mod
from investapp.services.app_settings import _KEY_MAP, AppSettingsService
from investapp.services.caps import BALANCED, OUTER_DEFAULT, asset_cap_key, current_caps
from investapp.services.fundamentals import parse_quote_summary
from investapp.services.sizing import MISSING_DATA_NOTE, RISK_FACTOR, _even_split, suggest
from investapp.storage import AppRepository, init_db

FIXTURES = Path(__file__).parent / "fixtures" / "yahoo"


# --- builders ---------------------------------------------------------------

def _asset(symbol="AAPL", asset_type="stock", regions=("United States",), sectors=("technology",),
           currency="EUR", price=100.0, name=None, categories=None, themes=()):
    return AssetCandidate(
        asset_id=symbol.lower(), symbol=symbol, name=name or symbol, asset_type=asset_type,
        regions=list(regions), sectors=list(sectors), risk_level="balanced", themes=list(themes),
        notes="", latest_price=price, price_currency=currency,
        asset_categories=list(categories or asset_type.split("|")),
    )


def _holding(symbol, value, regions=("Europe",), sectors=("industrials",), asset_type="stock",
             price=10.0):
    return EnrichedHolding(
        entry_id=1, profile_id="default", symbol=symbol, asset_id=symbol.lower(), name=symbol,
        entry_price=price, price_currency="EUR", notes="", added_at="2026-01-01", quantity=1,
        purchase_date=None, is_external=False, asset_type=asset_type, regions=list(regions),
        sectors=list(sectors), themes=[], current_price=price,
        current_value=None if price is None else value,
    )


def _portfolio(holdings, unconverted=()):
    total = sum(h.current_value or 0 for h in holdings)
    summary = PortfolioSummary(
        profile_id="default", generated_at="now", holdings_count=len(holdings),
        holdings_with_quantity=len(holdings), total_cost_basis=total, total_current_value=total,
        total_unrealized_pnl=0, total_unrealized_pnl_pct=0, holdings=list(holdings),
        price_data_coverage=len(holdings), base_currency="EUR", unconverted_symbols=list(unconverted),
    )
    allocation = AllocationBreakdown(
        profile_id="default", generated_at="now", total_market_value=total, by_asset_type=[],
        by_region=[], by_sector=[], by_theme=[], by_risk_level=[], base_currency="EUR",
        unconverted_symbols=list(unconverted),
    )
    return summary, allocation


def _profile(risk="balanced", lump=10_000.0, monthly=0.0):
    return UserProfile(display_name="T", age_range="30-39", risk_tolerance=risk,
                       investment_horizon="long", lump_sum_amount=lump, monthly_budget=monthly)


def _view(rating="Buy", symbol="AAPL"):
    return BlendedView(symbol=symbol, as_of="2026-10-30", rating=rating, conviction=0.6,
                       horizon_days=252)


def _run(asset, holdings, rating="Buy", risk="balanced", lump=10_000.0, monthly=0.0,
         caps=None, unconverted=(), fund_profiles=None):
    summary, allocation = _portfolio(holdings, unconverted)
    return suggest(_view(rating, asset.symbol), asset, summary, allocation,
                   _profile(risk, lump, monthly), caps or dict(BALANCED),
                   fund_profiles=fund_profiles)


EUROPE_100K = [_holding("ENI.MI", 50_000, sectors=("energy",)),
               _holding("SIE.DE", 50_000, sectors=("industrials",))]


# --- plan cases (amended) ---------------------------------------------------

def test_stock_buy_balanced_position_room():
    s = _run(_asset(), EUROPE_100K)
    # P = 100k + 10k; target 5% × 0.8 = 4% → 0.04·110k − 0 = 4400
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 4400.0, "single_stock")
    assert s.currency == "EUR" and s.horizon_days == 252
    assert s.resulting_weight_pct == 4.0


def test_stock_buy_balanced_empty_portfolio():
    s = _run(_asset(), [])  # 5% × 0.8 of (0 + 10,000)
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 400.0, "single_stock")
    assert s.resulting_weight_pct == 4.0


def test_region_cap_binding():
    holdings = [_holding("CSPX.L", 80_000, regions=("United States",), sectors=("diversified",),
                         asset_type="etf"),
                _holding("SIE.DE", 20_000)]
    s = _run(_asset(), holdings, risk="aggressive")
    # P = 110k: position 0.05·110k = 5500; region 0.75·110k − 80k = 2500
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 2500.0, "region")


def test_broad_etf_has_no_position_cap_and_is_limited_by_deployable():
    vwce = _asset("VWCE.DE", "etf", regions=("Global", "United States", "Europe"),
                  sectors=("diversified",))
    holdings = [_holding("SIE.DE", 50_000), _holding("MSFT", 50_000, regions=("United States",))]
    s = _run(vwce, holdings, lump=8_000, monthly=500)
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 8_500.0, None)
    assert "limited by the money to deploy" in s.notes


def test_sell_trims_whole_held_position():
    held = [_holding("AAPL", 2_000, regions=("United States",), sectors=("technology",)),
            _holding("SIE.DE", 8_000)]
    s = _run(_asset(), held, rating="Sell")
    assert (s.action, s.amount, s.resulting_weight_pct) == ("trim", 2_000.0, 0.0)


def test_underweight_trims_half():
    held = [_holding("AAPL", 2_000, regions=("United States",), sectors=("technology",)),
            _holding("SIE.DE", 8_000)]
    s = _run(_asset(), held, rating="Underweight")
    assert (s.action, s.amount) == ("trim", 1_000.0)
    assert s.resulting_weight_pct == 5.0  # 1,000 of P = 10k holdings + 10k deployable


def test_sell_on_asset_not_held_is_none():
    s = _run(_asset(), EUROPE_100K, rating="Sell")
    assert (s.action, s.amount) == ("none", None)


def test_hold_and_missing_rating():
    assert _run(_asset(), EUROPE_100K, rating="Hold").action == "hold"
    summary, allocation = _portfolio(EUROPE_100K)
    view = BlendedView(symbol="AAPL", as_of="2026-10-30")
    s = suggest(view, _asset(), summary, allocation, _profile(), dict(BALANCED))
    assert (s.action, s.amount) == ("none", None)


def test_unconverted_holding_gives_none():
    s = _run(_asset(), EUROPE_100K, unconverted=["7203.T"])
    assert (s.action, s.amount, s.notes[-1]) == ("none", None, MISSING_DATA_NOTE)


def test_holding_without_price_gives_none():
    holdings = EUROPE_100K + [_holding("NPN.JO", 3_000, price=None)]
    s = _run(_asset(), holdings)
    assert (s.action, s.amount, s.notes[-1]) == ("none", None, MISSING_DATA_NOTE)


def test_unpriced_asset_not_held_gives_none():
    s = _run(_asset(price=None), EUROPE_100K)
    assert s.action == "none" and MISSING_DATA_NOTE in s.notes


def test_usd_asset_with_eur_base_gets_currency_note():
    s = _run(_asset(currency="USD"), EUROPE_100K)
    assert "currency risk: USD" in s.notes
    assert not any(n.startswith("currency risk") for n in _run(_asset(), EUROPE_100K).notes)
    assert "currency risk: GBP" in _run(_asset("ULVR.L", currency="GBp"), EUROPE_100K).notes


def test_growth_risk_factor_is_0_9():
    assert RISK_FACTOR == {"conservative": 0.6, "balanced": 0.8, "growth": 0.9, "aggressive": 1.0}
    s = _run(_asset(), EUROPE_100K, risk="growth")
    assert s.amount == 4950.0  # 0.05 × 0.9 × 110k


def test_overweight_targets_sixty_percent_of_cap():
    s = _run(_asset(), EUROPE_100K, rating="Overweight", risk="aggressive")
    assert s.amount == 3300.0  # target 0.05 × 0.6 = 0.03 of 110k


def test_ignored_tags_carry_no_cap():
    # "Unknown"/"multi-sector" sectors and a "Global" region never bind, even at 100% share,
    # and a fund with no real sector is broad (no position cap).
    fund = _asset("MIXF", "fund", regions=("Global",), sectors=("Unknown", "multi-sector"))
    holdings = [_holding("GLOB", 100_000, regions=("Global",), sectors=("multi-sector",),
                         asset_type="fund")]
    s = _run(fund, holdings, lump=50_000)
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 50_000.0, None)


def test_conservative_bond_etf_buy_not_blocked_by_sector_cap():
    aggh = _asset("AGGH.L", "bond|etf", regions=("Global", "United States", "Europe"),
                  sectors=("fixed-income", "government", "corporate"), currency="GBP")
    holdings = [_holding("IEAG.L", 60_000, sectors=("fixed-income", "government"), asset_type="bond"),
                _holding("VWCE.DE", 40_000, regions=("Global", "United States", "Europe"),
                         sectors=("diversified",), asset_type="etf")]
    s = _run(aggh, holdings, risk="conservative")
    # P = 110k; bonds keep the 15% fund cap: 0.15 × 0.6 × 110k = 9900. Bond tags are not sectors.
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 9_900.0, "sector_fund")


# --- the "never over a cap" invariant ---------------------------------------

def _weights_after(asset, holdings, amount, deployable, fund_profiles=None):
    """Recompute look-through exposure from scratch after buying `amount` of `asset` with cash:
    P = holdings + deployable is unchanged by the purchase."""
    from investapp.services.sizing import _sector_shares
    funds = fund_profiles or {}
    items = [(h.symbol, h.current_value, h.sectors, h.regions) for h in holdings]
    items.append((asset.symbol, amount, asset.sectors, asset.regions))
    total = sum(h.current_value for h in holdings) + deployable
    sector, region, position = {}, {}, 0.0
    for sym, value, sectors, regions in items:
        for t, sh in _sector_shares(sym, sectors, funds).items():
            sector[t] = sector.get(t, 0.0) + value * sh
        for t, sh in _even_split(regions).items():
            region[t] = region.get(t, 0.0) + value * sh
        if sym == asset.symbol:
            position += value
    return ({t: v / total for t, v in sector.items()}, {t: v / total for t, v in region.items()},
            position / total)


@pytest.mark.parametrize("case", ["stock", "sector_etf", "region"])
def test_resulting_exposure_never_exceeds_cap(case):
    caps = dict(BALANCED)
    if case == "stock":
        asset = _asset()
        holdings = [_holding("MSFT", 20_000, regions=("United States",), sectors=("technology",)),
                    _holding("SIE.DE", 60_000)]
    elif case == "sector_etf":
        asset = _asset("IUIT.L", "etf", regions=("United States",), sectors=("technology",))
        holdings = [_holding("MSFT", 25_000, regions=("United States",), sectors=("technology",)),
                    _holding("SIE.DE", 75_000)]
    else:
        asset = _asset("SAN.MC", regions=("Europe",), sectors=("financials",))
        holdings = [_holding("SIE.DE", 128_000), _holding("AAPL", 2_000, regions=("United States",))]
    s = _run(asset, holdings, risk="aggressive", lump=50_000, caps=caps)
    assert s.action == "buy" and s.amount > 0
    sector, region, position = _weights_after(asset, holdings, s.amount, 50_000)
    before_sector, before_region, _ = _weights_after(asset, holdings, 0.0, 50_000)
    own_sectors, own_regions = set(asset.sectors), set(asset.regions)
    key = asset_cap_key(asset)
    eps = 1e-12
    assert position <= caps[key] + eps
    # Tags the asset carries end at or under the cap; other tags do not move.
    for weights, before, own, cap in ((sector, before_sector, own_sectors, caps["sector"]),
                                      (region, before_region, own_regions, caps["region"])):
        for tag, w in weights.items():
            limit = cap if tag in {t.lower() for t in own} else max(cap, before[tag])
            assert w <= limit + eps, (tag, w)
    # Tight: one more unit would cross the binding cap.
    sector2, region2, position2 = _weights_after(asset, holdings, s.amount + 1, 50_000)
    over = {"single_stock": position2 > caps["single_stock"],
            "sector_fund": position2 > caps["sector_fund"],
            "sector": max(sector2[t.lower()] for t in own_sectors) > caps["sector"],
            "region": max(region2[t.lower()] for t in own_regions) > caps["region"]}
    assert over[s.limiting_cap], s
    assert s.limiting_cap == {"stock": "single_stock", "sector_etf": "sector", "region": "region"}[case]


# --- realistic example: 60k portfolio, VWCE 45k -----------------------------

def _csv_asset(symbol: str) -> AssetCandidate:
    with open(PROJECT_ROOT / "data" / "universes" / "etfs_ucits.csv", encoding="utf-8") as f:
        row = next(r for r in csv.DictReader(f) if r["symbol"] == symbol)
    split = lambda v: [t for t in v.split("|") if t]  # noqa: E731
    return AssetCandidate(
        asset_id=symbol.lower(), symbol=symbol, name=row["name"], asset_type=row["asset_type"],
        regions=split(row["regions"]), sectors=split(row["sectors"]), risk_level=row["risk_level"],
        themes=split(row["themes"]), notes="", latest_price=120.0,
        price_currency=row["price_currency"], asset_categories=split(row["asset_type"]),
    )


def _realistic_holdings(vwce: AssetCandidate):
    return [
        _holding("VWCE.DE", 45_000, regions=vwce.regions, sectors=vwce.sectors, asset_type="etf"),
        _holding("AAPL", 3_000, regions=("United States",), sectors=("technology",)),
        _holding("ENI.MI", 2_000, sectors=("energy",)),
        _holding("AGGH.L", 10_000, regions=("Global", "United States", "Europe"),
                 sectors=("fixed-income", "government", "corporate"), asset_type="bond"),
    ]


def test_realistic_broad_etf_buy_not_blocked_by_sector_cap():
    vwce = _csv_asset("VWCE.DE")
    assert vwce.sectors == ["diversified"] and vwce.regions[0] == "Global"
    assert asset_cap_key(vwce) is None
    holdings = _realistic_holdings(vwce)
    s = _run(vwce, holdings, lump=10_000, monthly=500)
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 10_500.0, None)
    assert s.resulting_weight_pct == round(55_500 / 70_500 * 100, 2)  # 78.72 of P = 60k + 10.5k


def test_realistic_with_fund_sector_weights_look_through():
    vwce = _csv_asset("VWCE.DE")
    payload = json.loads((FIXTURES / "SWDA.L_summary.json").read_text(encoding="utf-8"))
    fund = parse_quote_summary("SWDA.L", payload)["fund"]
    assert fund.sector_weights  # technology is the largest, under 30%
    profiles = {"VWCE.DE": fund}
    s = _run(vwce, _realistic_holdings(vwce), lump=10_000, monthly=500, fund_profiles=profiles)
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 10_500.0, None)
    sector, _, _ = _weights_after(vwce, _realistic_holdings(vwce), s.amount, 10_500, profiles)
    assert max(sector.values()) <= BALANCED["sector"]


def test_sector_weights_can_bind_a_fund_tagged_diversified():
    # A "diversified" fund whose look-through is 60% technology is capped like a tech fund.
    from investapp.models import FundProfile
    tech_heavy = FundProfile(sector_weights={"technology": 0.6, "healthcare": 0.4})
    etf = _asset("QQQM", "etf", sectors=("diversified",))
    holdings = [_holding("MSFT", 25_000, regions=("United States",), sectors=("technology",)),
                _holding("SIE.DE", 75_000)]
    s = _run(etf, holdings, lump=50_000, fund_profiles={"qqqm": tech_heavy})
    # P = 150k: (0.30·150k − 25k)/0.6 = 33,333.33
    assert (s.action, s.amount, s.limiting_cap) == ("buy", 33_333.0, "sector")


# --- asset_cap_key ----------------------------------------------------------

@pytest.mark.parametrize("asset,expected", [
    (_asset(), "single_stock"),
    (_asset("IUIT.L", "etf", sectors=("technology",)), "sector_fund"),
    (_asset("VWCE.DE", "etf", sectors=("diversified",)), None),
    (_asset("BROAD", "fund", sectors=()), None),
    (_asset("VHYL.L", "etf", regions=("Global", "United States", "Europe", "Asia"),
            sectors=("dividend",)), None),
    (_asset("IWQU.L", "etf", sectors=("diversified", "quality-factor")), None),
    (_asset("SCHD.US", "etf", sectors=("diversified", "dividend")), None),
    (_asset("TECHMIX", "etf", sectors=("diversified", "technology")), "sector_fund"),
    (_asset("AGGH.L", "bond|etf", sectors=("fixed-income", "government")), "sector_fund"),
    (_asset("IBGS.L", "bond", sectors=("fixed-income",)), "sector_fund"),
    (_asset("XEON.DE", "etf", sectors=("money-market",)), None),
    (_asset("CSH2.PA", "etf", sectors=("fixed-income",), name="Smart Money Market ETF"), None),
])
def test_asset_cap_key(asset, expected):
    assert asset_cap_key(asset) == expected


# --- caps store -------------------------------------------------------------

@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "caps.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def test_outer_defaults_live_in_key_map():
    for key, value in OUTER_DEFAULT.items():
        assert float(_KEY_MAP[f"cap_outer_{key}"][1]) == value


def test_current_caps_default_is_balanced(repo):
    assert current_caps(repo, AppSettingsService(repo)) == BALANCED


def test_current_caps_applied_row_and_outer_clamp(repo):
    settings = AppSettingsService(repo)
    repo.insert_cap_change("single_stock", 0.05, 0.04, "applied", "ai_assessment", "tighten")
    assert current_caps(repo, settings)["single_stock"] == 0.04
    settings.save({"cap_outer_single_stock": "0.03"})
    assert current_caps(repo, settings)["single_stock"] == 0.03


def test_current_caps_floor_and_outer_precedence(repo):
    settings = AppSettingsService(repo)
    repo.insert_cap_change("sector", 0.30, 0.05, "applied", "ai_assessment", "too tight")
    assert current_caps(repo, settings)["sector"] == 0.15  # floor 0.5 × 0.30
    settings.save({"cap_outer_sector": "0.10"})
    assert current_caps(repo, settings)["sector"] == 0.10  # the user's bound wins over the floor
    settings.save({"cap_outer_sector": "garbage"})
    assert current_caps(repo, settings)["sector"] == 0.15


def test_pending_needs_approval_and_supersede_closes_it(repo):
    settings = AppSettingsService(repo)
    first = repo.insert_cap_change("region", 0.75, 0.80, "pending", "ai_assessment", "loosen")
    assert current_caps(repo, settings)["region"] == 0.75
    assert repo.open_pending_cap_changes()["region"]["change_id"] == first
    # a newer proposal first supersedes the open one (Task 10 logic; the table supports it)
    repo.insert_cap_change("region", 0.75, 0.80, "superseded", "ai_assessment",
                           f"superseded by a newer proposal (change {first})", ref_change_id=first)
    second = repo.insert_cap_change("region", 0.75, 0.82, "pending", "ai_assessment", "loosen more")
    assert repo.open_pending_cap_changes()["region"]["change_id"] == second
    repo.insert_cap_change("region", 0.75, 0.82, "approved", "user", f"approved change {second}",
                           ref_change_id=second)
    assert repo.open_pending_cap_changes() == {}
    assert current_caps(repo, settings)["region"] == 0.82
    statuses = [r["status"] for r in repo.list_cap_changes("region")]
    assert statuses == ["pending", "superseded", "pending", "approved"]


def test_cap_changes_rejects_unknown_status(repo):
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        repo.insert_cap_change("region", 0.75, 0.8, "decided", "user", "x")


def test_module_exports():
    assert caps_mod.CAP_KEYS == ("single_stock", "sector_fund", "sector", "region")


def test_r6_later_tightening_supersedes_the_pending_loosening(repo):
    """A tightening proposed after a pending loosening supersedes it, so the old loosening can
    no longer be approved (this is what makes a separate 'later tightening' check unneeded)."""
    settings = AppSettingsService(repo)
    loosen = caps_mod.apply_proposals(
        repo, settings, [caps_mod.CapProposal(cap_key="region", value=0.80, reason="l")], "ai_assessment")
    pending_id = loosen[-1]["change_id"]
    tight = caps_mod.apply_proposals(
        repo, settings, [caps_mod.CapProposal(cap_key="region", value=0.70, reason="t")], "ai_assessment")
    assert [r["status"] for r in tight] == ["superseded", "applied"]
    with pytest.raises(caps_mod.CapDecisionError):
        caps_mod.decide(repo, pending_id, True, settings)
    assert current_caps(repo, settings)["region"] == pytest.approx(0.70)
