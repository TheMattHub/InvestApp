"""Full company lists of ETFs, read from the fund issuers' own websites.

The request formats and field paths for iShares, Vanguard and Invesco are adapted from
https://github.com/DylanMerigaud/ucits-etf-issuer-holdings (MIT, see THIRD_PARTY_NOTICES.md).
These are the files behind the issuers' public fund pages, not documented APIs, so any of them may
change or stop answering. A failed refresh keeps the previous list and records the reason.

Only shares are kept: bonds, cash and derivatives are left out of the list.
"""
from __future__ import annotations

import html
import json
import logging
import math
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from investapp.models import EtfHoldings, EtfLine
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "etf-holdings-reader/1.0", "Accept": "application/json, text/html"}
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}[0-9]")

_ISHARES_INDEX = ("https://www.ishares.com/varnish-api/blk-product-screener-server/api/v1/"
                  "product-screener/product-data")
_ISHARES_HOLDINGS = ("https://www.ishares.com/varnish-api/uk-retail01-product-data/product-data/"
                     "api/v2/get-product-data")
_VANGUARD_PRODUCTS = "https://www.de.vanguard/professionell/anlageprodukte"
_VANGUARD_GRAPHQL = "https://www.de.vanguard/gpx/graphql"
_VANGUARD_STATE = re.compile(r'<script id="serverApp-state"[^>]*>(.*?)</script>', re.S)
# Kept word for word as the source project tested them.
_VANGUARD_FUNDS_QUERY = (
    "query FundsQuery($portIds: [String!]!) { funds(portIds: $portIds) { portId profile "
    '{ portId fundFullName fundCurrency identifiers(altIds: ["ISIN"]) '
    "{ altId altIdCode altIdValue } } } }"
)
_VANGUARD_HOLDINGS_QUERY = """query FundsHoldingsQuery($portIds: [String!], $securityTypes: [String!], $lastItemKey: String) {
    funds(portIds: $portIds) {
      profile {
        fundFullName
        fundCurrency
        primarySectorEquityClassification
      }
    }
    borHoldings(portIds: $portIds) {
      holdings(limit: 1500, securityTypes: $securityTypes, lastItemKey: $lastItemKey) {
        items {
          issuerName
          securityLongDescription
          gicsSectorDescription
          icbSectorDescription
          icbIndustryDescription
          marketValuePercentage
          sedol1
          quantity
          ticker
          securityType
          finalMaturity
          effectiveDate
          marketValueBaseCurrency
          bloombergIsoCountry
          couponRate
        }
        totalHoldings
        lastItemKey
      }
    }
  }"""  # noqa: E501
_VANGUARD_MAX_PAGES = 20
_INVESCO_HOLDINGS = "https://dng-api.invesco.com/cache/v1/accounts/en_GB/shareclasses/{isin}/holdings/fund"

# A list adding up to more than this is not a list of percentages.
_MAX_TOTAL_WEIGHT = 120.0


class HoldingsUnavailable(Exception):
    """No usable list; the message is shown to the user."""


def clean_isin(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    return text if _ISIN.fullmatch(text) else None


def issuer_of(fund_name: str) -> str | None:
    """The supported issuer a fund name starts with. Swap-based funds are left out: what they
    publish can be their collateral instead of the index."""
    first = fund_name.strip().split(" ")[0].lower()
    return first if first in _FETCHERS and "swap" not in fund_name.lower() else None


def _dig(node: Any, *path: str | int) -> Any:
    """Follow keys and list positions; None as soon as one is missing."""
    for key in path:
        if isinstance(node, dict):
            node = node.get(key)
        elif isinstance(node, list) and isinstance(key, int) and key < len(node):
            node = node[key]
        else:
            return None
    return node


def _number(value: Any) -> float | None:
    try:
        number = None if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        return None
    # A stored NaN would break the look-through answer until the next good download.
    return number if number is not None and math.isfinite(number) else None


def _line(name: Any, weight: Any, *, isin: Any = None, ticker: Any = None,
          country: Any = None) -> EtfLine | None:
    number = _number(weight)
    if not name or number is None or number <= 0:
        return None
    return EtfLine(name=html.unescape(str(name)).strip(), weight=number, isin=clean_isin(isin),
                   ticker=str(ticker).strip() if ticker else None,
                   country=str(country).strip() if country else None)


class IssuerSites:
    """One refresh's connection; fund indexes are downloaded once and reused."""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(timeout=30, follow_redirects=True, headers=_HEADERS,
                                    transport=transport)
        self._indexes: dict[str, dict[str, str]] = {}

    def close(self) -> None:
        self._client.close()

    def _request(self, issuer: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise HoldingsUnavailable(f"{issuer} did not answer") from exc
        if response.status_code == 403:
            raise HoldingsUnavailable(f"{issuer} refused this network address")
        if response.status_code != 200:
            raise HoldingsUnavailable(f"{issuer} answered with error {response.status_code}")
        return response

    def _json(self, issuer: str, method: str, url: str, **kwargs: Any) -> Any:
        try:
            return self._request(issuer, method, url, **kwargs).json()
        except ValueError as exc:
            raise HoldingsUnavailable(f"{issuer} changed its format") from exc

    def _fund_id(self, issuer: str, isin: str, load: Callable[[], dict[str, str]]) -> str:
        if issuer not in self._indexes:
            index = load()
            if not index:
                raise HoldingsUnavailable(f"{issuer} changed its format")
            self._indexes[issuer] = index
        fund_id = self._indexes[issuer].get(isin)
        if fund_id is None:
            raise HoldingsUnavailable(f"{issuer} does not list this fund")
        return fund_id

    # -- iShares ---------------------------------------------------------
    def _ishares_index(self) -> dict[str, str]:
        data = self._json("iShares", "GET", _ISHARES_INDEX, params={
            "country": "de", "language": "de", "siteName": "de-ishares-v2",
            "userType": "individual"})

        def raw(value: Any) -> Any:  # some values come as {"r": raw, "d": display}
            return value.get("r") if isinstance(value, dict) else value

        funds = data.values() if isinstance(data, dict) else []
        return {str(raw(f.get("isin"))): str(raw(f.get("portfolioId")))
                for f in funds if isinstance(f, dict) and raw(f.get("portfolioId"))}

    def ishares(self, isin: str) -> tuple[str | None, list[EtfLine]]:
        portfolio_id = self._fund_id("iShares", isin, self._ishares_index)
        data = self._json("iShares", "GET", _ISHARES_HOLDINGS, params={
            "appSubType": "ISHARES", "appType": "PRODUCT_PAGE", "component": "holdings",
            "locale": "en_GB", "portfolioId": portfolio_id, "targetSite": "ishares-uk",
            "userType": "individual", "excludeContent": "true", "includeConfig": "false"})
        points = _dig(data, "componentsByNameMap", "holdings", "containersByNameMap", "all",
                      "dataPointsByNameMap")
        names = _dig(points, "issueName", "value")
        if not isinstance(names, list):
            raise HoldingsUnavailable("iShares changed its format")

        def column(key: str) -> list[Any]:
            values = _dig(points, key, "value")
            values = values if isinstance(values, list) else []
            return values + [None] * (len(names) - len(values))

        lines = [
            _line(name, weight, isin=code, ticker=ticker, country=country)
            for name, weight, code, ticker, country, kind in zip(
                names, column("holdingPercent"), column("isin"), column("ticker"),
                column("countryOfRisk"), column("assetClass"), strict=False)
            if kind in ("Equity", "Real Estate")
        ]
        day = str(_dig(points, "asOfDate", "value") or "")
        as_of = f"{day[:4]}-{day[4:6]}-{day[6:]}" if re.fullmatch(r"\d{8}", day) else None
        return as_of, [line for line in lines if line]

    # -- Vanguard --------------------------------------------------------
    def _vanguard_query(self, operation: str, query: str, variables: dict[str, Any]) -> Any:
        data = self._json("Vanguard", "POST", _VANGUARD_GRAPHQL,
                          headers={"X-Consumer-ID": "de7"},
                          json={"operationName": operation, "variables": variables, "query": query})
        if not isinstance(data, dict) or data.get("errors") or not data.get("data"):
            raise HoldingsUnavailable("Vanguard changed its format")
        return data["data"]

    def _vanguard_index(self) -> dict[str, str]:
        match = _VANGUARD_STATE.search(self._request("Vanguard", "GET", _VANGUARD_PRODUCTS).text)
        try:
            state = json.loads(match.group(1)) if match else None
        except ValueError:
            state = None
        ids = _dig(state, "_angular_initial_state", ":items", "root", ":items", "site-config",
                   "portIds")
        if not isinstance(ids, str):
            raise HoldingsUnavailable("Vanguard changed its format")
        funds = _dig(self._vanguard_query("FundsQuery", _VANGUARD_FUNDS_QUERY,
                                          {"portIds": [i.strip() for i in ids.split(",") if i.strip()]}),
                     "funds")
        return {code["altIdValue"]: str(fund["portId"]) for fund in funds or []
                for code in _dig(fund, "profile", "identifiers") or []
                if fund.get("portId") and code.get("altIdValue")}

    def vanguard(self, isin: str) -> tuple[str | None, list[EtfLine]]:
        fund_id = self._fund_id("Vanguard", isin, self._vanguard_index)
        lines: list[EtfLine | None] = []
        as_of: str | None = None
        key: Any = None  # sent back exactly as the previous page returned it
        for _ in range(_VANGUARD_MAX_PAGES):
            page = _dig(self._vanguard_query("FundsHoldingsQuery", _VANGUARD_HOLDINGS_QUERY,
                                             {"portIds": [fund_id], "lastItemKey": key}),
                        "borHoldings", 0, "holdings")
            items = _dig(page, "items")
            if not isinstance(items, list):
                raise HoldingsUnavailable("Vanguard changed its format")
            for item in items:
                kind = str(item.get("securityType") or "")
                if not kind.startswith("EQ.") or kind == "EQ.ETF":
                    continue
                as_of = max(as_of or "", str(item.get("effectiveDate") or "")[:10]) or None
                lines.append(_line(item.get("issuerName") or item.get("securityLongDescription"),
                                   item.get("marketValuePercentage"), ticker=item.get("ticker"),
                                   country=item.get("bloombergIsoCountry")))
            key = page.get("lastItemKey")
            if not key:
                return as_of, [line for line in lines if line]
        raise HoldingsUnavailable("Vanguard sent more pages than expected")

    # -- Invesco ---------------------------------------------------------
    def invesco(self, isin: str) -> tuple[str | None, list[EtfLine]]:
        # Without the Origin header the site answers 406.
        data = self._json("Invesco", "GET", _INVESCO_HOLDINGS.format(isin=isin),
                          params={"idType": "isin"}, headers={"Origin": "https://www.invesco.com"})
        rows = _dig(data, "holdings")
        if not isinstance(rows, list):
            raise HoldingsUnavailable("Invesco does not list this fund")
        # No asset class is given; cash and derivatives have no ISIN.
        lines = [_line(r.get("name"), r.get("weight"), isin=r.get("isin")) for r in rows
                 if clean_isin(r.get("isin"))]
        return str(data.get("effectiveDate") or "")[:10] or None, [line for line in lines if line]


_FETCHERS: dict[str, Callable[[IssuerSites, str], tuple[str | None, list[EtfLine]]]] = {
    "ishares": IssuerSites.ishares,
    "vanguard": IssuerSites.vanguard,
    "invesco": IssuerSites.invesco,
}


class EtfHoldingsService:
    _lock = threading.Lock()  # one refresh at a time, whoever starts it

    def __init__(self, repo: AppRepository, transport: httpx.BaseTransport | None = None) -> None:
        self._repo = repo
        self._transport = transport

    def refresh(self, funds: dict[str, str], max_age: timedelta) -> dict[str, int] | None:
        """Download the lists of `funds` ({ISIN: fund name}) that are missing or older than
        `max_age`. None when another refresh is running."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            return self._refresh(funds, max_age)
        finally:
            self._lock.release()

    def _refresh(self, funds: dict[str, str], max_age: timedelta) -> dict[str, int]:
        counts = {"updated": 0, "failed": 0, "fresh": 0}
        stored = self._repo.get_etf_holdings(list(funds))
        oldest = (datetime.now(UTC) - max_age).isoformat()
        sites = IssuerSites(self._transport)
        try:
            for isin, name in funds.items():
                issuer = issuer_of(name)
                if issuer is None:
                    continue
                have = stored.get(isin)
                if have and have.fetched_at and not have.error and have.fetched_at > oldest:
                    counts["fresh"] += 1
                    continue
                try:
                    as_of, lines = _FETCHERS[issuer](sites, isin)
                    if not lines:
                        raise HoldingsUnavailable("The issuer lists no shares for this fund")
                    if sum(line.weight for line in lines) > _MAX_TOTAL_WEIGHT:
                        raise HoldingsUnavailable("The weights do not add up")
                except HoldingsUnavailable as exc:
                    self._fail(isin, issuer, str(exc), counts)
                except Exception:  # one malformed answer must not stop the other funds
                    logger.exception("etf holdings: unexpected answer for %s", isin)
                    self._fail(isin, issuer, "The issuer's answer could not be read", counts)
                else:
                    self._repo.save_etf_holdings(EtfHoldings(
                        isin=isin, issuer=issuer, as_of=as_of, lines=lines,
                        fetched_at=datetime.now(UTC).replace(microsecond=0).isoformat()))
                    counts["updated"] += 1
        finally:
            sites.close()
        logger.info("etf holdings: %s", counts)
        return counts

    def _fail(self, isin: str, issuer: str, reason: str, counts: dict[str, int]) -> None:
        logger.warning("etf holdings: %s: %s", isin, reason)
        self._repo.save_etf_holdings_error(isin, issuer, reason)
        counts["failed"] += 1
