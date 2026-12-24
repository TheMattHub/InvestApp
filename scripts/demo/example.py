"""Alex, who does not exist: the profile, holdings and practice portfolios the demo shows.

Every figure here is invented. Never replace them with real ones: the demo is public.
"""
import random
from datetime import UTC, date, datetime, time, timedelta

from engine import PASSWORD

from investapp.models import (
    EtfHoldings,
    EtfLine,
    FundamentalsSnapshot,
    SavingsGoal,
    SuitabilityProfile,
    TransactionInput,
    UserProfile,
)
from investapp.routers.transactions import save
from investapp.services.trading import agent, broker, controls, engine, ledger, practice, prices
from investapp.storage import AppRepository

# Last prices of what the demo talks about, so that they look familiar. The rest is drawn at random.
PRICES = {
    "VWCE.DE": 148.2, "SWDA.L": 121.5, "IWDA.L": 121.5, "CSPX.L": 712.0, "AGGH.MI": 4.89, "WSML.L": 8.35,
    "ASML.AS": 812.0, "MSFT.US": 487.0, "ALV.DE": 362.0, "NESN.SW": 84.6, "AAPL.US": 251.0, "SAP.DE": 238.0,
    "NOVO-B.CO": 412.0, "ENEL.MI": 8.35, "KO.US": 71.2, "JNJ.US": 188.0, "PG.US": 156.0, "SIE.DE": 224.0,
    "SAN.PA": 87.4, "ULVR.L": 46.8, "MC.PA": 604.0, "NVDA.US": 176.0, "AMZN.US": 231.0, "GOOGL.US": 268.0,
    "META.US": 655.0, "TSLA.US": 398.0,
}


def first_price(symbol: str) -> float:
    return PRICES.get(symbol) or float(f"{random.Random('price' + symbol).lognormvariate(4.2, 0.7):.4g}")


# symbol, days ago, shares, fee
_BUYS = [
    ("VWCE.DE", 1130, 40, 1), ("AGGH.MI", 1118, 400, 3), ("ALV.DE", 1010, 5, 1), ("VWCE.DE", 940, 22, 1),
    ("ASML.AS", 905, 4, 1), ("CSPX.L", 820, 7, 3), ("MSFT.US", 760, 3, 1), ("VWCE.DE", 700, 25, 1),
    ("NESN.SW", 655, 20, 5), ("AGGH.MI", 560, 400, 3), ("VWCE.DE", 420, 18, 1), ("MSFT.US", 330, 1, 1),
    ("VWCE.DE", 185, 16, 1), ("AGGH.MI", 95, 150, 3), ("VWCE.DE", 34, 10, 1),
]
_SALES = [("ASML.AS", 210, 2, 1)]
_DIVIDENDS = [("ALV.DE", 590, 63.5), ("ALV.DE", 226, 69.0), ("NESN.SW", 250, 61.0), ("MSFT.US", 280, 2.1),
              ("MSFT.US", 190, 2.8), ("MSFT.US", 98, 2.8), ("MSFT.US", 12, 3.0), ("ASML.AS", 230, 7.7)]
_WATCHED = [("SAP.DE", 240), ("NOVO-B.CO", 150), ("KO.US", 60)]


def profile() -> UserProfile:
    return UserProfile(
        display_name="Alex", age_range="35-44", country="Germany", base_currency="EUR",
        monthly_budget=500, risk_tolerance="growth", investment_horizon="long",
        objectives=["wealth_growth"], preferred_regions=["Global", "Europe", "United States"],
        preferred_sectors=["technology", "healthcare"], preferred_assets=["etf", "stock", "bond", "index"],
        trading_platforms=["interactive_brokers", "scalable_capital"], max_ter_pct=0.5,
        suitability_profile=SuitabilityProfile(emergency_fund_months=6),
    )


def _weekday(day: date) -> date:
    return day - timedelta(days=max(0, day.weekday() - 4))


def records(repo: AppRepository, today: date) -> None:
    """The watchlist, goal, reminder, and the trades as the person would have entered them."""
    def ago(days: int) -> str:
        return _weekday(today - timedelta(days=days)).isoformat()

    def close(symbol: str, day: str) -> tuple[float, str]:
        row = repo.get_price_history(symbol, day, day)[0]
        return round(row.price, 2), row.price_currency

    def trade(kind: str, symbol: str, days: int, shares: float, fee: float) -> TransactionInput:
        price, currency = close(symbol, ago(days))
        return TransactionInput(symbol=symbol, kind=kind, traded_at=ago(days), quantity=shares, price=price,
                                currency=currency, fee=fee, name=repo.get_catalog_entry(symbol)["name"])

    save(add=[trade("buy", *b) for b in _BUYS] + [trade("sell", *s) for s in _SALES] + [
        TransactionInput(symbol=s, kind="dividend", traded_at=ago(d), amount=a, currency=close(s, ago(d))[1])
        for s, d, a in _DIVIDENDS])
    for symbol, days in _WATCHED:
        asset = repo.get_catalog_entry(symbol)
        price, currency = close(symbol, ago(days))
        repo.add_to_watchlist("default", symbol, asset["name"], asset["asset_id"], price, currency)
    repo.save_goal(SavingsGoal(name="House deposit", amount=80_000, target_date=date(today.year + 5, 6, 1)))
    first = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    repo.add_reminder("Invest this month's 500 euros", first.isoformat(), "month", 1)


def fundamentals(repo: AppRepository) -> None:
    """Company figures drawn at random, so that the ranking has all its parts."""
    now = datetime.now(UTC).isoformat()
    for asset in repo.load_active_catalog():
        if asset.asset_type != "stock":
            continue
        rng = random.Random("figures" + asset.symbol)
        repo.upsert_fundamentals(FundamentalsSnapshot(
            symbol=asset.symbol, fetched_at=now, kind="stock", sector=asset.sectors[0].title(),
            currency=asset.price_currency, metrics={
                "pe_forward": round(rng.lognormvariate(2.9, 0.4), 1), "roe": round(rng.uniform(0.02, 0.35), 3),
                "operating_margin": round(rng.uniform(0.03, 0.4), 3),
                "debt_to_equity": round(rng.uniform(10, 190), 1)}))


def fund_contents(repo: AppRepository, today: date) -> None:
    """What the share ETFs hold: real company names, invented weights."""
    big = ["NVDA.US", "AAPL.US", "MSFT.US", "AMZN.US", "GOOGL.US", "META.US", "TSLA.US", "JNJ.US", "PG.US", "KO.US"]
    listed = {a.symbol: a for a in repo.load_active_catalog() if a.asset_type == "stock"}
    us = big + sorted(s for s in listed if s.endswith(".US") and s not in big)
    europe = ["ASML.AS", "SAP.DE", "NESN.SW", "NOVO-B.CO", "ALV.DE", "SIE.DE", "MC.PA", "SAN.PA", "ULVR.L"]
    world = [s for pair in zip(us, europe + us[-1:] * len(us)) for s in pair]
    for symbol, members in (("CSPX.L", us), ("VWCE.DE", list(dict.fromkeys(world)))):
        fund = repo.get_catalog_entry(symbol)
        parts = [1 / (i + 6) ** 1.15 for i in range(len(members))]
        repo.save_etf_holdings(EtfHoldings(
            isin=fund["isin"], issuer="vanguard" if symbol == "VWCE.DE" else "ishares",
            as_of=(today - timedelta(days=9)).isoformat(), fetched_at=datetime.now(UTC).isoformat(),
            lines=[EtfLine(name=listed[m].name, isin=listed[m].isin, ticker=m.split(".")[0], weight=p / sum(parts) * 99.6)
                   for m, p in zip(members, parts)]))


# ── Practice portfolios, with a past ──────────────────────────────────

class _Clock(datetime):
    """The time as the trading modules see it."""
    at: datetime = None

    @classmethod
    def now(cls, tz=None):
        return cls.at


# days ago, portfolio, who, side, symbol, size, why
_PRACTICE = [
    (118, "World ETF and small companies", "me", "buy", "VWCE.DE", {"amount": 7000}, "The calm part."),
    (118, "World ETF and small companies", "me", "buy", "WSML.L", {"amount": 2500}, "More small companies than the index has."),
    (117, "Dividend shares", "me", "buy", "ALV.DE", {"amount": 3000}, "I know this company."),
    (116, "Dividend shares", "ai", "buy", "JNJ.US", {"percent_of_cash": 15}, "Steady payer in healthcare; the portfolio holds only one insurer so far."),
    (112, "Dividend shares", "ai", "buy", "KO.US", {"percent_of_cash": 15}, "Adds consumer goods, which move less with the economy."),
    (95, "Dividend shares", "ai", "buy", "SAN.PA", {"percent_of_cash": 20}, "Second healthcare name, in euros, to lower the share of dollars."),
    (71, "Dividend shares", "me", "buy", "NESN.SW", {"amount": 2000}, ""),
    (52, "Dividend shares", "ai", "sell", "KO.US", {"percent_of_position": 40}, "Trims the position after the rise, to keep the parts even."),
    (30, "World ETF and small companies", "me", "sell", "WSML.L", {"percent_of_position": 30}, "Too much swing for me."),
    (24, "Dividend shares", "ai", "buy", "ULVR.L", {"percent_of_cash": 25}, "Puts part of the cash to work in another steady payer."),
]


def practice_portfolios(repo: AppRepository, market) -> None:
    """Replays four months of practice day by day, through the app's own trading rules."""
    now, password = market.now, PASSWORD
    modules = (agent, broker, controls, engine, ledger, practice, prices)
    before = {m: m.datetime for m in modules if hasattr(m, "datetime")}
    for m in before:
        m.datetime = _Clock

    def move(days: int) -> None:
        day = now.date() - timedelta(days=days)
        market.now = _Clock.at = _Clock.combine(day, time(14, 30), tzinfo=UTC)

    ids: dict[str, str] = {}
    try:
        for days in range(120, 0, -1):  # 118 may be a Sunday, moved to its Friday
            move(days)
            if _Clock.at.weekday() > 4:
                continue
            trading = engine.TradingEngine(repo)
            if not ids:
                controls.set_password(password, None)
                practice.create(trading, "World ETF and small companies", "Beat the world index by a little, with few trades.",
                                10_000, False, "me", None)
                practice.create(trading, "Dividend shares", "Companies that pay steadily. No more than a quarter in one.",
                                15_000, False, "both", password)
                ids = {p["name"]: p["account_id"] for p in practice.overview(trading)["portfolios"]}
                controls.change({"budget": 12_000, "small_trade": 1500, "max_trade": 2500, "max_asset": 4000,
                                 "max_day_value": 4000, "max_day_trades": 4, "max_day_loss": 600,
                                 "max_total_loss": 1500, "level": 5}, password)
            for i, (when, name, who, side, symbol, size, why) in enumerate(_PRACTICE):
                if _weekday(now.date() - timedelta(days=when)) != _Clock.at.date():
                    continue
                if who == "ai":
                    done = agent.request_trade(f"past-{i}", symbol, side, why, portfolio=ids[name], **size)
                else:
                    seen = practice.trade(trading, ids[name], f"past-{i}", symbol, side, size, why, None)["review"]
                    done = practice.trade(trading, ids[name], f"past-{i}", symbol, side, size, why, seen["unit_value"])
                if done["status"] != "filled":
                    raise RuntimeError(f"The example trade in {symbol} was not made: {done}")
            practice.record_values(trading)
        # Today the AI asks first, and one request waits.
        market.now = _Clock.at = _Clock.fromtimestamp(now.timestamp(), UTC)
        controls.change({"level": 2}, None)
        agent.request_trade("waiting", "PG.US", "buy", "Household goods sell in weak years too, and would be a new sector here.",
                            portfolio=ids["Dividend shares"], percent_of_cash=20)
    finally:
        market.now = now
        for m, original in before.items():
            m.datetime = original
