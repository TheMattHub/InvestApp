"""Two checks on a company, from its published statements. Arithmetic only, no AI.

Earnings quality: do the profits arrive as cash, and is anything else in the statements odd?
Growth in the price: how fast would the company's spare cash have to grow for ten years to earn
someone who buys today `RETURN` a year (a discounted cash flow, solved for the growth)?

The statements come from Yahoo without the login token it sometimes refuses, when someone looks at
the company, and are kept for a week. `check` is pure. Neither check suits banks, insurers and
property companies, and the answer then says so instead of giving a figure.
"""
from __future__ import annotations

import json
import logging
import re
import statistics
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import httpx

from investapp.config import get_settings
from investapp.models import (
    CheckPoint,
    CompanyChecks,
    CompanyStatements,
    EarningsCheck,
    GrowthCheck,
    StatementYear,
)
from investapp.services import bonds, listings, yahoo_health
from investapp.services.fundamentals import _SEARCH_URL, _TIMESERIES_URL, _raw
from investapp.services.fx import FxService, normalize_currency, normalize_money
from investapp.services.providers import YahooAuth, _to_yahoo_symbol
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

RETURN = 0.08        # what the buyer wants to earn a year
_OTHER_RETURNS = (0.07, 0.09)
_YEARS = 10
_AFTERWARDS = 0.025  # growth after the ten years, about that of prices
_LOWEST, _HIGHEST = -0.20, 0.40  # beyond these only "more than" is said

# The sum uses one return for everyone, which makes no sense where prices rise fast.
_STEADY_CURRENCIES = {"USD", "EUR", "GBP", "CHF", "JPY", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "HKD", "SGD",
                      "TWD", "KRW", "CNY", "ILS", "CZK", "PLN"}
_FINANCE = re.compile(r"bank|insur|capital markets|asset management|mortgage|financial conglomerates", re.I)
_LISTS_ORDINARY_SHARES = (".HK", ".L", ".SW")

_KEEP = timedelta(days=7)
_TOO_OLD_DAYS = 550
_RETRY_S = 15 * 60

_FIELDS = {
    "OperatingRevenue": "revenue", "TotalRevenue": "revenue", "NetIncome": "net_income",
    "OperatingCashFlow": "operating_cash", "FreeCashFlow": "free_cash", "CapitalExpenditure": "investments",
    "StockBasedCompensation": "share_pay", "TotalAssets": "total_assets", "Receivables": "receivables", "AccountsReceivable": "receivables",
    "Inventory": "inventory", "OrdinarySharesNumber": "shares", "MinorityInterest": "minorities",
    "CapitalLeaseObligations": "leases",
}
_FLOWS = ("OperatingRevenue", "TotalRevenue", "NetIncome", "OperatingCashFlow", "FreeCashFlow",
          "CapitalExpenditure", "StockBasedCompensation")
_TYPES = ",".join(
    [f"annual{f}" for f in (*_FIELDS, "CurrentAssets")] + [f"trailing{f}" for f in _FLOWS]
    + [f"quarterly{f}" for f in ("OrdinarySharesNumber", "CommonStockEquity", "PbRatio", "PsRatio")])


# ── Reading Yahoo's answer ────────────────────────────────────────────

def parse(symbol: str, payload: dict, fetched_at: str) -> CompanyStatements | None:
    series: dict[str, dict[str, float]] = {}
    currencies: dict[str, dict[str, str]] = {}
    for result in ((payload.get("timeseries") or {}).get("result") or []):
        name = ((result.get("meta") or {}).get("type") or [""])[0]
        for point in result.get(name) or []:
            if point and point.get("asOfDate") and (value := _raw(point.get("reportedValue"))) is not None:
                series.setdefault(name, {})[point["asOfDate"]] = value
                if point.get("currencyCode"):
                    currencies.setdefault(name, {})[point["asOfDate"]] = point["currencyCode"]
    incomes = currencies.get("annualNetIncome") or {}
    if not incomes:
        return None
    currency = incomes[max(incomes)]

    def rows(period: str) -> list[StatementYear]:
        # A company that changed its reporting currency can't be compared across the change.
        usable = {f: {d: v for d, v in (series.get(period + f) or {}).items()
                      if currencies.get(period + f, {}).get(d, currency) == currency} for f in _FIELDS}
        lines: dict[str, dict[str, float]] = {}
        for field, attribute in _FIELDS.items():
            # Two names for one line are never mixed: the fuller one is used for every year.
            if len(usable[field]) >= len(lines.get(attribute, {})):
                lines[attribute] = usable[field]
        found: dict[str, StatementYear] = {}
        for attribute, values in lines.items():
            for day, value in values.items():
                setattr(found.setdefault(day, StatementYear(period_end=day)), attribute, value)
        for y in found.values():
            if y.operating_cash is None and y.free_cash is not None and y.investments is not None:
                y.operating_cash = y.free_cash - y.investments
        return [found[d] for d in sorted(found)]

    annual = [y for y in rows("annual") if y.net_income is not None or y.revenue is not None][-4:]
    if not annual:
        return None
    latest = next((y for y in reversed(rows("trailing")) if y.period_end > annual[-1].period_end), None)

    share_counts = (series.get("annualOrdinarySharesNumber") or {}) | (series.get("quarterlyOrdinarySharesNumber") or {})
    value_then = value_day = None
    ratios, equity = series.get("quarterlyPbRatio") or {}, series.get("quarterlyCommonStockEquity") or {}
    if days := [d for d in ratios if equity.get(d, 0) > 0 and ratios[d] > 0]:
        value_day = max(days)
        value_then = ratios[value_day] * equity[value_day]
    elif (sales := series.get("quarterlyPsRatio")) and (revenue := (latest or annual[-1]).revenue):
        value_day = max(sales)
        value_then = sales[value_day] * revenue
    return CompanyStatements(
        symbol=symbol, fetched_at=fetched_at, currency=currency,
        has_current_assets=bool(series.get("annualCurrentAssets")), annual=annual, latest=latest,
        shares=share_counts[max(share_counts)] if share_counts else None,
        value_then=value_then, value_day=value_day)


def fetch(symbol: str, transport: httpx.BaseTransport | None = None) -> CompanyStatements | None:
    """None when Yahoo has no statements. Raises YahooRefused, or httpx.HTTPError when it can't be reached."""
    now = int(time.time())
    yahoo = _to_yahoo_symbol(symbol)
    with httpx.Client(timeout=15.0, follow_redirects=True, transport=transport,
                      headers={"User-Agent": YahooAuth().user_agent}) as client:
        response = client.get(_TIMESERIES_URL.format(symbol=yahoo),
                              params={"type": _TYPES, "period1": now - 5 * 365 * 86400, "period2": now})
        if response.status_code in yahoo_health.REFUSAL_STATUS:
            raise yahoo_health.YahooRefused(response.status_code)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        found = parse(symbol, response.json(), datetime.now(UTC).isoformat(timespec="seconds"))
        if found is None:
            return None
        try:
            quotes = client.get(_SEARCH_URL, params={"q": yahoo, "quotesCount": 5, "newsCount": 0}).json()["quotes"]
            about = next((q for q in quotes if q.get("symbol") == yahoo), {})
            found.sector, found.industry = about.get("sector"), about.get("industry")
        except Exception:
            logger.debug("Yahoo search failed for %s", yahoo, exc_info=True)
    return found


# ── Earnings quality ──────────────────────────────────────────────────

# A weak answer to the first is enough for a weak verdict; of the next three it takes two, because a
# single year can be odd (Coca-Cola's tax deposit). How shares are handed out says nothing about profits.
_CASH_KEYS = ("operating_cash_as_share_of_profit", "latest_year_cash_as_share_of_profit")
_SALES_KEYS = ("customer_debts_growth_above_sales_growth", "unsold_stock_growth_above_sales_growth")

def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _moved(x: float) -> str:
    """'grew 4%', 'fell 3%' or 'stayed the same'."""
    n = round(x * 100)
    return "stayed the same" if n == 0 else f"{'grew' if n > 0 else 'fell'} {abs(n)}%"


def _year(y: StatementYear) -> str:
    return y.period_end[:4]


def _yearly(first: float, last: float, a: StatementYear, b: StatementYear) -> float:
    years = (date.fromisoformat(b.period_end) - date.fromisoformat(a.period_end)).days / 365.25
    return (last / first) ** (1 / years) - 1


def _grade(value: float, watch: float, weak: float) -> str:
    return "weak" if value > weak else "watch" if value > watch else "good"


def _earnings(annual: list[StatementYear]) -> EarningsCheck:
    points: list[CheckPoint] = []

    def add(key: str, status: str, title: str, text: str, value: float) -> None:
        points.append(CheckPoint(key=key, status=status, title=title, text=text, value=_pct(value)))

    both = [y for y in annual if y.net_income is not None and y.operating_cash is not None]
    if len(both) < 3:
        return EarningsCheck(verdict="unknown", label="Not enough figures",
                             text="Fewer than three years of profit and cash figures are published.")
    span = f"from {_year(both[0])} to {_year(both[-1])}"
    profit, cash = sum(y.net_income for y in both), sum(y.operating_cash for y in both)
    if profit > 0:
        ratio = cash / profit
        text = (f"Far more cash came in {span} than was reported as profit." if ratio > 5 else
                f"The business used up cash {span}, although it reported profits." if ratio <= 0 else
                f"For every 100 of profit {span}, {ratio * 100:.0f} arrived as cash.")
        add(_CASH_KEYS[0], _grade(-ratio, -0.9, -0.6), "Profit and cash", text, ratio)

    last, before = annual[-1], annual[-2] if len(annual) > 1 else None
    loss = last.net_income is not None and last.net_income <= 0
    if last is both[-1]:
        gap = last.net_income - last.operating_cash
        if loss:
            points.append(CheckPoint(key="latest_year", status="watch", title="Latest year", value="loss",
                                     text=f"The company made a loss in {_year(last)}."))
        else:
            ratio = last.operating_cash / last.net_income
            small = bool(last.total_assets) and gap < 0.02 * last.total_assets
            add(_CASH_KEYS[1], "good" if small else _grade(-ratio, -0.9, -0.6), "Latest year",
                f"In {_year(last)} at least as much cash came in as was reported as profit." if gap <= 0 else
                f"In {_year(last)} the business used up cash, although it reported a profit." if ratio <= 0 else
                f"In {_year(last)}, {ratio * 100:.0f} arrived as cash for every 100 of profit.", ratio)

    if before is not None and last.revenue and before.revenue and before.revenue > 0 and last.revenue > 0:
        sales = last.revenue / before.revenue - 1
        for key, attribute, title, what in (
                (_SALES_KEYS[0], "receivables", "Unpaid customer bills", "What customers still owe"),
                (_SALES_KEYS[1], "inventory", "Unsold stock", "The stock of goods")):
            now, then = getattr(last, attribute), getattr(before, attribute)
            if not now or not then or then < 0.05 * before.revenue:
                continue  # too small to say anything
            growth = now / then - 1
            add(key, _grade(growth - sales, 0.10, 0.25), title,
                f"{what} {_moved(growth)} in {_year(last)}, and sales {_moved(sales)}.", growth - sales)

    counted = [y for y in annual if y.shares]
    if len(counted) >= 3:
        rate = _yearly(counted[0].shares, counted[-1].shares, counted[0], counted[-1])
        n = round(rate * 100)
        add("share_count_growth_a_year", _grade(rate, 0.01, 0.04), "Number of shares",
            f"The number of shares {'grew' if n > 0 else 'fell'} about {abs(n)}% a year from {_year(counted[0])} "
            f"to {_year(counted[-1])}" + (", so each share owns less of the company." if n > 1 else ".")
            if n else f"The number of shares hardly changed from {_year(counted[0])} to {_year(counted[-1])}.", rate)
    if last.share_pay and last.operating_cash and last.operating_cash > 0:
        part = last.share_pay / last.operating_cash
        if part >= 0.05:
            add("staff_pay_in_shares_as_share_of_cash", _grade(part, 0.15, 0.30), "Staff paid in shares",
                f"Pay in shares equals {_pct(part)} of the cash that came in during {_year(last)}. "
                "It costs no cash, but shareholders pay for it.", part)

    if profit <= 0:
        return EarningsCheck(
            verdict="losses", label="No profits to check", points=points,
            text=f"The company lost money overall {span}" + (
                ", although cash came in." if cash > 0 else ", and the business used up cash."))
    if len(points) < 3:
        return EarningsCheck(verdict="unknown", label="Not enough figures", points=points,
                             text="Too few figures are published for a verdict.")
    weak = [p.key for p in points if p.status == "weak"]
    if _CASH_KEYS[0] in weak or len(set(weak) & {_CASH_KEYS[1], *_SALES_KEYS}) > 1:
        return EarningsCheck(verdict="weak", label="Profits look weak", points=points)
    if loss or weak or sum(p.status == "watch" for p in points) > 1:
        return EarningsCheck(verdict="mixed", label="Some points to check", points=points)
    return EarningsCheck(verdict="solid", label="Profits look solid", points=points)


# ── Growth in the price ───────────────────────────────────────────────

def _worth(cash: float, growth: float, wanted: float) -> float:
    """Value today of spare cash growing at `growth` for ten years and slowly afterwards."""
    total, factor = 0.0, 1.0
    for _ in range(_YEARS):
        factor *= (1 + growth) / (1 + wanted)
        total += cash * factor
    return total + cash * factor * (1 + _AFTERWARDS) / (wanted - _AFTERWARDS)


def assumed_growth(value: float, cash: float, wanted: float = RETURN) -> float:
    """The growth that makes the company worth `value`, held between _LOWEST and _HIGHEST."""
    low, high = _LOWEST, _HIGHEST
    for _ in range(50):
        middle = (low + high) / 2
        low, high = (middle, high) if _worth(cash, middle, wanted) < value else (low, middle)
    return (low + high) / 2


def _a_year(growth: float) -> str:
    n = round(growth * 100)
    if n >= round(_HIGHEST * 100):
        return f"grow more than {n}% a year"
    if n <= round(_LOWEST * 100):
        return f"shrink more than {-n}% a year"
    return "stay the same" if n == 0 else f"{'grow' if n > 0 else 'shrink'} about {abs(n)}% a year"


def _unknown_growth(text: str, sales: float | None = None) -> GrowthCheck:
    return GrowthCheck(level="unknown", label="Can't be worked out", text=text, sales_growth_pct=sales)


def _growth(s: CompanyStatements, value: float | None, no_value: str) -> GrowthCheck:
    sold = [y for y in s.annual if y.revenue and y.revenue > 0]
    past = _yearly(sold[0].revenue, sold[-1].revenue, sold[0], sold[-1]) if len(sold) >= 3 else None
    past_pct = None if past is None else past * 100
    if s.sector == "Utilities":
        return _unknown_growth("Utilities keep investing in networks and plants that earn a regulated or slow return, "
                               "so their spare cash says little about the price.", past_pct)
    if s.currency not in _STEADY_CURRENCIES:
        return _unknown_growth(f"The company reports in {s.currency}, where prices or interest rates move too "
                               "fast for this sum.", past_pct)
    periods = sold + ([s.latest] if s.latest and s.latest.revenue and s.latest.revenue > 0 else [])
    # Pay in shares is a cost to the owners that the cash figure leaves out.
    margins = [(y.free_cash - (y.share_pay or 0)) / y.revenue for y in periods if y.free_cash is not None]
    if len(margins) < 3:
        return _unknown_growth("Fewer than three years of cash figures are published.", past_pct)
    usual = statistics.median(margins)
    if usual <= 0:
        return _unknown_growth("In a usual year no cash is left after investments and pay in shares. That can mean "
                               "heavy investment for later, or a business that doesn't pay for itself.", past_pct)
    if value is None:
        return _unknown_growth(no_value, past_pct)

    # Part of the cash belongs to the minority owners of subsidiaries, so their share counts as price.
    value += max(s.annual[-1].minorities or 0, 0)
    cash = usual * periods[-1].revenue
    growth = assumed_growth(value, cash)
    lower, higher = (assumed_growth(value, cash, r) for r in _OTHER_RETURNS)
    text = [f"For someone who buys today to earn {_pct(RETURN)} a year, the company's spare cash has to "
            f"{_a_year(growth)} for ten years."]
    if past is not None:
        gap = growth - past
        text.append(f"Sales {_moved(past)}{' a year' if round(past * 100) else ''} from {_year(sold[0])} to "
                    f"{_year(sold[-1])}.")
        if gap > 0.05:
            text.append("So the price counts on more than the company has shown lately.")
        elif gap < -0.05:
            text.append("So the price counts on less than the company has shown lately.")
    if growth >= 0.15:
        text.append("Few companies keep up growth like that for ten years.")
    elif growth < 0.02:
        text.append("A price this low is not a bargain by itself: others may expect trouble.")
    if _LOWEST + 0.005 < growth < _HIGHEST - 0.005:
        text.append(f"To earn 7% a year it has to {_a_year(lower)}, and to earn 9% it has to {_a_year(higher)}.")

    caveats = []
    if min(margins) <= 0 or max(margins) > 2.5 * usual:
        caveats.append("Its spare cash changes a lot from year to year, so this is a rough figure.")
    if s.currency != "USD" and (s.annual[-1].leases or 0) > cash:
        # IFRS books most of the rent as repayment of debt, outside this cash figure.
        caveats.append("It rents a lot, and most of that rent is not taken off its cash here. The real figure is higher.")
    level = "extreme" if growth >= 0.20 else "high" if growth >= 0.12 else "medium" if growth >= 0.05 else "low"
    return GrowthCheck(
        level=level, label={"extreme": "Very high growth assumed", "high": "High growth assumed",
                            "medium": "Clear growth assumed", "low": "Little growth assumed"}[level],
        text=" ".join(text), caveats=caveats, assumed_pct=round(growth * 100, 1), sales_growth_pct=past_pct)


# ── The whole check ───────────────────────────────────────────────────

def _not_suited(s: CompanyStatements) -> str | None:
    if s.sector == "Real Estate":
        return ("These checks don't suit property companies. They are judged by the value of their buildings and by "
                "their rents.")
    if s.sector == "Financial Services" and (not s.has_current_assets or _FINANCE.search(s.industry or "")):
        return ("These checks don't suit banks, insurers and other finance companies, because money is what they "
                "trade in. Look at their capital and their return on equity instead.")
    if not s.has_current_assets and s.sector in (None, "Financial Services"):
        return ("Its statements look like those of a bank, an insurer or a property company, which these checks "
                "don't suit.")
    return None


def check(s: CompanyStatements, value: float | None, no_value: str = "No price is known.",
          today: date | None = None) -> CompanyChecks:
    """`value` is the market value of the whole company in the currency of its statements."""
    figures_to = (s.latest or s.annual[-1]).period_end
    if reason := _not_suited(s):
        return CompanyChecks(symbol=s.symbol, status="not_suited", reason=reason, figures_to=figures_to)
    if ((today or date.today()) - date.fromisoformat(figures_to)).days > _TOO_OLD_DAYS:
        return CompanyChecks(symbol=s.symbol, status="no_figures", figures_to=figures_to,
                             reason=f"The newest figures are from {figures_to[:4]}, too old for these checks.")
    return CompanyChecks(symbol=s.symbol, status="ok", figures_to=figures_to, earnings=_earnings(s.annual),
                         growth=_growth(s, value, no_value))


def ai_view(checks: CompanyChecks) -> dict:
    """For prompts: percentages and words, never a bare number that could equal one of the user's."""
    if checks.status != "ok":
        return {"not_done": checks.reason}
    earnings, growth = checks.earnings, checks.growth
    out: dict = {"figures_to": checks.figures_to, "earnings_quality": {
        "verdict": earnings.label, **{p.key: f"{p.value} ({p.status})" for p in earnings.points}}}
    if growth.assumed_pct is None:
        out["growth_in_the_price"] = growth.text
    else:
        out["growth_in_the_price"] = {
            "spare_cash_growth_needed_a_year_for_ten_years": f"{growth.assumed_pct:.0f}%",
            "searched_between": f"{_pct(_LOWEST)} and {_pct(_HIGHEST)}",
            "for_a_buyer_who_wants_a_year": _pct(RETURN), "caveats": growth.caveats}
    if growth.sales_growth_pct is not None:
        out["sales_growth_a_year"] = f"{growth.sales_growth_pct:.0f}%"
    return out


class CompanyCheckService:
    _retry_at: dict[str, float] = {}  # symbol -> when Yahoo may be asked again
    _lock = threading.Lock()

    def __init__(self, repo: AppRepository, fetcher: Callable[[str], CompanyStatements | None] | None = None,
                 fx: FxService | None = None) -> None:
        self._repo, self._fetch, self._fx = repo, fetcher or fetch, fx or FxService(repo)

    def stored(self, symbol: str) -> CompanyChecks | None:
        """From what is stored, without the network. None when nothing is."""
        statements = self._repo.get_company_statements(symbol)
        return self._check(statements, ask_rates=False) if statements else None

    def run(self, symbol: str) -> CompanyChecks:
        """Fetches the statements first when they are missing or a week old."""
        if not self.is_company(symbol):
            return CompanyChecks(symbol=symbol, status="not_a_company", reason="These checks are for companies only.")
        statements = self._repo.get_company_statements(symbol)
        problem = "Yahoo has no yearly figures for this company."
        if not get_settings().fundamentals_enabled:
            problem = "Company figures are turned off in this installation."
        elif statements is None or datetime.fromisoformat(statements.fetched_at) < datetime.now(UTC) - _KEEP:
            with self._lock:
                wait = self._retry_at.get(symbol, 0) > time.monotonic()
            if wait:
                problem = "The figures could not be fetched just now. Try again in a quarter of an hour."
            else:
                try:
                    if fresh := self._fetch(symbol):
                        self._repo.save_company_statements([fresh])
                        statements = fresh
                except Exception as exc:  # refused or unreachable: older figures are better than none
                    logger.warning("No statements for %s: %s", symbol, exc)
                    problem = "The figures could not be fetched just now. Try again in a quarter of an hour."
                    with self._lock:
                        self._retry_at[symbol] = time.monotonic() + _RETRY_S
        if statements is None:
            return CompanyChecks(symbol=symbol, status="no_figures", reason=problem)
        return self._check(statements)

    def is_company(self, symbol: str) -> bool:
        if bonds.in_percent(symbol):
            return False
        if known := self._repo.get_catalog_entry(symbol):
            return known["asset_type"] == "stock"
        return ((listings.get(symbol) or {}).get("type") or "stock") == "stock"

    def _check(self, statements: CompanyStatements, ask_rates: bool = True) -> CompanyChecks:
        if statements.sector is None:  # Yahoo's search gave none; the built-in lists may know
            entry = self._repo.get_catalog_entry(statements.symbol) or {}
            main = next(iter(json.loads(entry.get("sectors_json") or "[]")), None)
            statements.sector = {"financials": "Financial Services", "real-estate": "Real Estate",
                                 "utilities": "Utilities"}.get(main)
        value, problem = self._value(statements, ask_rates)
        return check(statements, value, problem)

    def _value(self, s: CompanyStatements, ask_rates: bool) -> tuple[float | None, str]:
        """(market value in the currency of the statements, why there is none)."""
        last = self._repo.get_latest_price_snapshot(s.symbol)
        if last is None or (date.today() - date.fromisoformat(last.recorded_at[:10])).days > 14:
            return None, "No recent price is stored for this company."
        price, currency = normalize_money(last.price, last.price_currency)
        currency = normalize_currency(currency)

        then = s.value_then
        if then is not None:
            day = date.fromisoformat(s.value_day)
            closes = self._repo.get_price_history_bulk(
                [s.symbol], (day - timedelta(days=7)).isoformat(), s.value_day).get(s.symbol) or []
            if closes and closes[-1].price > 0 and 0.4 < last.price / closes[-1].price < 2.5:
                then *= last.price / closes[-1].price
        if not s.shares:
            return then, "The number of shares is not published."
        rate = 1.0
        if currency != s.currency:
            pair = f"{currency}{s.currency}=X"
            rate = (self._fx.rates_to(s.currency, {currency}).get(currency) if ask_rates
                    else (self._repo.get_fx_rates([pair]).get(pair) or (None,))[0])
            if rate is None:
                return then, f"No exchange rate from {currency} to {s.currency} is known."
        value = price * rate * s.shares
        if then is not None:
            # Far apart: one listed unit is not one share (TSMC in New York is five), or a share split since.
            return (value if 0.55 < value / then < 1.8 else then), ""
        if currency != s.currency and not s.symbol.upper().endswith(_LISTS_ORDINARY_SHARES):
            return None, ("This listing trades in another currency than the company reports in, and it is not known "
                          "how many shares one unit stands for.")
        return value, ""
