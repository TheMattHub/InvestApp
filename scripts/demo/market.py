"""An invented market that answers in place of every website InvestApp asks.

`install()` replaces httpx's network layer: the app runs unchanged, gets made-up prices, news and
rates, and can reach nothing outside. Prices come from a fixed seed per symbol, so two builds on the
same day are alike. They are not the assets' real prices and must never look like a source of them.
"""
import json
import math
import random
import zlib
from bisect import bisect_right
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from email.utils import format_datetime
from functools import cache

import httpx

YEARS = 6
# Chosen by looking at the result: ordinary years, some holdings up and some down, and no strategy that
# looks better than it should.
MARKET_SEED, ASSET_SEED = "market 559", "asset 78"
_SAME = {"IWDA.L": "SWDA.L"}  # two listings of one fund
# Euros for one unit, invented like everything else.
_IN_EUR = {"EUR": 1.0, "USD": 0.90, "GBP": 1.16, "GBp": 0.0116, "CHF": 1.05, "SEK": 0.09, "DKK": 0.134,
           "NOK": 0.086, "HKD": 0.115, "CAD": 0.65, "PLN": 0.235, "SGD": 0.68, "CNY": 0.125}
# Yearly growth and yearly swing by type.
_NATURE = {"etf": (0.07, 0.14), "fund": (0.06, 0.12), "bond": (0.015, 0.045), "stock": (0.08, 0.27)}
_TOPICS = {
    "Tobacco": "PM MO BATS.L IMB.L",
    "Aerospace & Defense": "LMT RTX NOC GD BA LHX HII TDG AIR.PA RHM.DE LDO.MI BA.L HO.PA SAF.PA MTX.DE SAAB-B.ST",
    "Gambling": "LVS MGM WYNN CZR FLTR ENT.L EVO.ST 0027.HK 1928.HK",
}
_INDUSTRY = {symbol: industry for industry, symbols in _TOPICS.items() for symbol in symbols.split()}
_HEADLINES = [
    ("reports quarterly results", "Revenue and margins are the numbers to watch in a report like this."),
    ("names a new finance chief", "A change at the top is worth noting, and rarely a reason to trade."),
    ("holds its investor day", "Management sets out its plan for the next three years."),
    ("shares gains with a higher dividend", "The payment rises for another year."),
    ("cuts its outlook for next year", "A weak quarter leads to a lower forecast."),
]
_MARKET_NEWS = [
    ("Shares end the week with small gains", "A quiet week, with technology ahead and energy behind."),
    ("Bond yields little changed before the central bank meets", "Few expect a move in rates this month."),
    ("Dollar weak against the euro for a third week", "For investors in euros this lowers the value of US shares."),
    ("Small companies lag the wider market", "The gap to large companies is the widest of the year."),
]
NEWS_LINK = "https://example.com/invented-headline"


class Market:
    def __init__(self, now: datetime) -> None:
        self.now = now  # moved back while the practice portfolios' past is made
        self._last = now.date()
        while self._last.weekday() > 4:
            self._last -= timedelta(days=1)
        first = self._last - timedelta(days=365 * YEARS + 1)
        self.days = [d for i in range((self._last - first).days + 1)
                     if (d := first + timedelta(days=i)).weekday() < 5]
        rng = random.Random(MARKET_SEED)
        self._common = [rng.gauss(0, 1) for _ in self.days]
        self._assets: dict[str, tuple[str, str, float]] = {}  # Yahoo symbol: type, currency, last price
        self._names: dict[str, str] = {}
        self.banks: set[str] = set()  # finance companies, whose statements have other lines

    def unknown(self, symbol: str) -> None:
        """Asked for a symbol it doesn't have; engine.py may add it here."""

    def add(self, symbol: str, name: str, asset_type: str, currency: str, price: float) -> None:
        self._assets[symbol] = (asset_type, currency, price)
        self._names[symbol] = name

    @cache  # noqa: B019  one market per build
    def closes(self, symbol: str) -> list[float]:
        """One close per day in `days`, ending at the asset's price today."""
        kind, _, last = self._assets[symbol]
        rng = random.Random(f"{ASSET_SEED} {_SAME.get(symbol, symbol)}")
        growth, swing = _NATURE.get(kind, _NATURE["stock"])
        if kind == "stock":
            growth, swing = rng.gauss(0.07, 0.05), rng.uniform(0.17, 0.3)
        shared = {"stock": 0.5, "bond": 0.2}.get(kind, 0.93)
        step = swing / math.sqrt(260)
        logs, at = [], 0.0
        for common in self._common:
            logs.append(at)
            at += growth / 260 + step * (shared * common + math.sqrt(1 - shared**2) * rng.gauss(0, 1))
        return [float(f"{last * math.exp(x - logs[-1]):.5g}") for x in logs]

    def rates(self, pair: str) -> list[float] | None:
        """Closes of a currency pair such as USDEUR=X."""
        name = pair.removesuffix("=X")
        name = "USD" + name if len(name) == 3 else name
        one, other = name[:3], name[3:]
        if one not in _IN_EUR or other not in _IN_EUR:
            return None
        rng = random.Random("".join(sorted((one, other))))
        logs, at = [], 0.0
        for _ in self.days:
            logs.append(at)
            at += rng.gauss(0, 0.0035) - 0.01 * at  # wanders around its level
        sign = 1 if one < other else -1
        return [_IN_EUR[one] / _IN_EUR[other] * math.exp(sign * (x - logs[-1])) for x in logs]

    def series(self, symbol: str) -> tuple[str, list[float]] | None:
        """(currency, closes up to `now`)."""
        if not symbol.endswith("=X") and symbol not in self._assets:
            self.unknown(symbol)
        if symbol.endswith("=X"):
            closes, currency = self.rates(symbol), symbol[-5:-2]
        elif symbol in self._assets:
            closes, currency = self.closes(symbol), self._assets[symbol][1]
        else:
            return None
        return (currency, closes[:bisect_right(self.days, self.now.date())]) if closes else None

    def history(self, symbol: str, name: str, since: date) -> Iterable[dict]:
        """Rows for the app's price table, under the app's own symbol."""
        currency, closes = self.series(symbol)
        for i, close in enumerate(closes):
            if i and self.days[i] >= since:
                yield {"symbol": name, "recorded_at": self.days[i].isoformat(), "price": close,
                       "price_currency": currency, "change_percent": (close / closes[i - 1] - 1) * 100,
                       "data_source": "yahoo_history"}

    # ── What the websites would answer ────────────────────────────────

    def answer(self, request: httpx.Request) -> httpx.Response:
        host, path, query = request.url.host, request.url.path, request.url.params
        if host == "fc.yahoo.com":
            return httpx.Response(404, headers={"set-cookie": "A3=demo; Domain=.yahoo.com; Path=/"})
        if path.endswith("/getcrumb"):
            return httpx.Response(200, text="demo")
        if path == "/v7/finance/quote":
            found = [self._quote(s) for s in query.get("symbols", "").split(",")]
            return httpx.Response(200, json={"quoteResponse": {"result": [q for q in found if q]}})
        if path.startswith("/v8/finance/chart/"):
            return self._chart(path.rsplit("/", 1)[1], query)
        if "/fundamentals-timeseries/" in path:
            return self._statements(path.rsplit("/", 1)[1])
        if path == "/v1/finance/search":
            symbol = query.get("q", "")
            if symbol not in self._assets:  # a name typed by a visitor: the app then says Yahoo didn't answer
                return httpx.Response(503)
            return httpx.Response(200, json={"quotes": [
                {"symbol": symbol, "industry": self.industry(symbol)}]})
        if path == "/rss/headline":
            return self._rss(query.get("s", ""))
        if path == "/rss/topfinancenews":
            return self._rss(None)
        if host == "fred.stlouisfed.org":
            value = {"FEDFUNDS": 3.5, "DGS10": 4.1, "DGS2": 3.6, "CPIAUCSL": 330.2, "VIXCLS": 16.4}[query["id"]]
            return httpx.Response(200, text=f"observation_date,{query['id']}\n{self._last},{value}\n")
        if host == "data-api.ecb.europa.eu":
            value = 2.15 if "MRR" in path else 1 / _IN_EUR["USD"] if "USD" in path else 2.05
            return httpx.Response(200, text=f"TIME_PERIOD,OBS_VALUE\n{self._last},{value:.4f}\n")
        return httpx.Response(404)  # nothing else exists in the demo

    def industry(self, symbol: str) -> str:
        return _INDUSTRY.get(symbol, "Other")

    def _quote(self, symbol: str) -> dict | None:
        found = self.series(symbol)
        if not found:
            return None
        currency, closes = found
        return {"symbol": symbol, "regularMarketPrice": closes[-1], "currency": currency,
                "regularMarketChangePercent": (closes[-1] / closes[-2] - 1) * 100}

    def _chart(self, symbol: str, query: httpx.QueryParams) -> httpx.Response:
        found = self.series(symbol)
        if not found:
            return httpx.Response(404)
        currency, closes = found
        days = self.days[:len(closes)]
        if "period1" in query:
            low, high = (datetime.fromtimestamp(int(query[k]), UTC).date() for k in ("period1", "period2"))
        else:
            low, high = days[-5], days[-1]
        rows = [(datetime.combine(d, time(15), tzinfo=UTC), c) for d, c in zip(days, closes) if low <= d <= high]
        if query.get("interval") == "60m":
            rows = [hour for day in range(len(closes) - max(1, (high - low).days), len(closes))
                    for hour in _hours(days[day], closes[day - 1], closes[day])]
        body = {"meta": {"currency": currency, "regularMarketPrice": closes[-1],
                         "regularMarketTime": int(self.now.timestamp())},
                "timestamp": [int(at.timestamp()) for at, _ in rows],
                "indicators": {"quote": [{"close": [c for _, c in rows]}]}}
        return httpx.Response(200, json={"chart": {"result": [body]}})

    def _statements(self, symbol: str) -> httpx.Response:
        """Four invented years, in proportion to the invented price."""
        found = self.series(symbol)
        if not found or self._assets[symbol][0] != "stock":
            return httpx.Response(404)
        currency, closes = found
        rng = random.Random("statements" + symbol)
        shares, issued = 1e9, rng.choice((-0.02, -0.01, 0.0, 0.0, 0.01, 0.03))
        sales, growth = closes[-1] * shares / rng.uniform(1.2, 5), rng.uniform(-0.02, 0.14)
        margin, turned = rng.uniform(0.06, 0.2), rng.uniform(0.85, 1.6)
        lines: dict[str, list[dict]] = {}
        for back in range(3, -1, -1):
            revenue = sales / (1 + growth) ** back
            profit = revenue * margin * rng.uniform(0.85, 1.15)
            cash = profit * turned * rng.uniform(0.9, 1.1)
            for name, value in {
                "OperatingRevenue": revenue, "NetIncome": profit, "OperatingCashFlow": cash,
                "FreeCashFlow": cash * 0.7, "CapitalExpenditure": cash * -0.3, "TotalAssets": revenue * 1.3,
                "AccountsReceivable": revenue * 0.14 * rng.uniform(0.93, 1.07),
                "Inventory": revenue * 0.11 * rng.uniform(0.9, 1.1),
                "OrdinarySharesNumber": shares / (1 + issued) ** back,
                **({} if symbol in self.banks else {"CurrentAssets": revenue * 0.5}),
            }.items():
                lines.setdefault(f"annual{name}", []).append({
                    "asOfDate": f"{self.now.year - 1 - back}-12-31", "currencyCode": currency,
                    "reportedValue": {"raw": round(value)}})
        return httpx.Response(200, json={"timeseries": {"result": [
            {"meta": {"type": [name]}, name: points} for name, points in lines.items()]}})

    def _rss(self, symbol: str | None) -> httpx.Response:
        if symbol is None:
            stories = _MARKET_NEWS
        elif symbol not in self._names:
            stories = []
        else:
            i = zlib.crc32(symbol.encode()) % len(_HEADLINES)
            stories = [(f"Example: {self._names[symbol]} {text}", more)
                       for text, more in (_HEADLINES[i], _HEADLINES[(i + 2) % len(_HEADLINES)])]
        items = "".join(
            f"<item><title>{_xml(title)}</title><description>{_xml(more + ' Invented for this demo.')}</description>"
            f"<link>{NEWS_LINK}?{zlib.crc32(title.encode())}</link>"
            f"<pubDate>{format_datetime(self.now - timedelta(hours=3 + 7 * i))}</pubDate></item>"
            for i, (title, more) in enumerate(stories))
        return httpx.Response(200, text=f"<rss><channel>{items}</channel></rss>")


def _hours(day: date, before: float, close: float) -> list[tuple[datetime, float]]:
    """A day's hours: a line from the last close to this one with a small swing."""
    return [(datetime.combine(day, time(8 + h), tzinfo=UTC), float(
        f"{before + (close - before) * h / 8 + before * 0.003 * math.sin(h * 1.9 + before) * math.sin(math.pi * h / 8):.5g}"))
        for h in range(9)]


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def install(market: Market) -> None:
    """From here on, no request of this process leaves the computer."""
    def handle(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        return market.answer(request)

    httpx.HTTPTransport.handle_request = handle
    # Without a network there is nothing to open or close, and preparing for one is most of the build's time.
    httpx.HTTPTransport.__init__ = lambda self, *args, **kwargs: None
    httpx.HTTPTransport.__enter__ = lambda self: self
    httpx.HTTPTransport.__exit__ = lambda self, *args: None
    httpx.HTTPTransport.close = lambda self: None


def dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
