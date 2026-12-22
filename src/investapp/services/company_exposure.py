"""What the portfolio really holds: each company's weight through ETFs and direct shares, and how
much the ETFs overlap. Math only; no AI, no network, results as percentages.

Issuers name the same company differently and not all give an ISIN, so lines are joined when they
share an ISIN, a cleaned-up name, or a ticker plus the first word of the name.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from itertools import combinations
from typing import Any

from investapp.models import EtfLine
from investapp.services.etf_holdings import EtfHoldingsService, clean_isin, issuer_of
from investapp.services.portfolio import PortfolioService, _catalog_by_symbol
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

_FUND_TYPES = {"etf", "fund"}
# Overlap needs (nearly) complete lists on both sides.
_COMPLETE = 80.0
_TOP_COMPANIES = 20
_WEEKLY_MAX_AGE = timedelta(days=6)

_SHARE_CLASS = re.compile(r"\b(?:class|cl|series|ser) [a-z]\b")
_PAR_VALUE = re.compile(r"\b[a-z]{3}\d+(?:\.\d+)?\b|\bnpv\b")
# "co" stays: it tells Merck & Co (US) from Merck (Germany).
_LEGAL_FORMS = {"inc", "corp", "corporation", "plc", "ag", "sa", "nv", "se", "spa", "ltd",
                "limited", "ab", "asa", "oyj", "holding", "holdings", "reg", "registered",
                "shares", "common", "stock", "ord", "adr", "gdr", "usd"}


def company_name_key(name: str) -> str:
    """`ALPHABET INC-CL A USD0.001`, `Alphabet Inc` and `ALPHABET CLASS A` all give `alphabet`."""
    text = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()
    text = _PAR_VALUE.sub(" ", text).replace(".", "").replace("'", "")
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())
    words = [w for w in _SHARE_CLASS.sub(" ", text).split() if w != "the"]
    while len(words) > 1 and words[-1] in _LEGAL_FORMS:
        words.pop()
    return " ".join(words)


@dataclass
class _Entry:
    """One company line of one position."""

    position: int
    line: EtfLine
    us_listed: bool | None  # None when unknown; keeps equal tickers of two markets apart


def _split_symbol(symbol: str) -> tuple[str, bool]:
    """(ticker, listed in the US) of an app or Yahoo symbol: `MMM.US`, `AAPL`, `ASML.AS`."""
    base, dot, suffix = symbol.rpartition(".")
    return (base, suffix.upper() == "US") if dot else (symbol, True)


def _join(entries: list[_Entry]) -> list[int]:
    """A company number per entry (union-find over the shared keys)."""
    # A name one fund uses for companies in two countries identifies neither.
    seen: dict[tuple[int, str], set[str]] = defaultdict(set)
    names = [company_name_key(e.line.name) for e in entries]
    for entry, name in zip(entries, names, strict=True):
        if entry.line.country:
            seen[entry.position, name].add(entry.line.country)
    ambiguous = {name for (_, name), countries in seen.items() if len(countries) > 1}

    parent = list(range(len(entries)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[tuple, int] = {}
    for i, (entry, name) in enumerate(zip(entries, names, strict=True)):
        line, keys = entry.line, []
        if line.isin:
            keys.append(("isin", line.isin))
        if name and name not in ambiguous:
            keys.append(("name", name))
        if line.ticker and name and entry.us_listed is not None:
            ticker = re.sub(r"[^A-Z0-9]", "", line.ticker.upper()).lstrip("0")
            keys.append(("ticker", ticker, name.split(" ")[0], entry.us_listed))
        for key in keys:
            parent[find(i)] = find(first.setdefault(key, i))
    return [find(i) for i in range(len(entries))]


def _display_name(entries: list[_Entry], direct: set[int]) -> str:
    """The user's own name for a share they hold, else the most readable one."""
    best = max(entries, key=lambda e: (e.position in direct, not e.line.name.isupper(),
                                       e.line.weight))
    return best.line.name


class CompanyExposureService:
    def __init__(self, repo: AppRepository, portfolio: PortfolioService | None = None) -> None:
        self._repo = repo
        self._portfolio = portfolio or PortfolioService()

    def _positions(self, profile_id: str) -> list[dict[str, Any]]:
        """Holdings with their share of the portfolio; the same fund on two exchanges is one."""
        merged: dict[str, dict[str, Any]] = {}
        for h in self._portfolio.get_portfolio_summary(profile_id, self._repo).holdings:
            # Like the portfolio total: a holding without a price counts at its cost.
            value = h.current_value if h.current_value is not None else h.cost_basis
            if not value or value <= 0:
                continue
            asset = _catalog_by_symbol().get(h.symbol.upper())
            isin = clean_isin(asset.isin if asset else None) or clean_isin(h.symbol)
            # A fund is recognised by its name, and one saved earlier may be out of date.
            name = asset.name if asset and h.asset_type in _FUND_TYPES else h.name
            p = merged.setdefault(isin or h.symbol.upper(), {
                "symbol": h.symbol, "name": name, "type": h.asset_type, "isin": isin,
                "value": 0.0})
            p["value"] += value
        total = sum(p["value"] for p in merged.values())
        for p in merged.values():
            p["pct"] = 100 * p.pop("value") / total
        return sorted(merged.values(), key=lambda p: -p["pct"])

    def fund_isins(self, profile_id: str = DEFAULT_PROFILE_ID) -> dict[str, str]:
        """{ISIN: name} of the held funds whose issuer publishes a list we can read."""
        return {p["isin"]: p["name"] for p in self._positions(profile_id)
                if p["type"] in _FUND_TYPES and p["isin"] and issuer_of(p["name"])}

    def _fund_lines(self, p: dict[str, Any], stored: dict, profiles: dict
                    ) -> tuple[list[tuple[EtfLine, bool | None]], dict[str, Any]]:
        """The fund's company lines and where they come from."""
        full = stored.get(p["isin"])
        supported = bool(p["isin"] and issuer_of(p["name"]))
        note = full.error if full else ("Not downloaded yet" if supported else
                                        "No full list available for this fund")
        if full and full.lines:
            return ([(line, line.country in ("US", "United States") if line.country else None)
                     for line in full.lines],
                    {"source": "issuer", "as_of": full.as_of, "note": full.error})
        profile = profiles.get(p["symbol"])
        lines = []
        for h in (profile.fund.top_holdings if profile and profile.fund else []):
            if h.get("name") and (h.get("weight") or 0) > 0:
                ticker, us_listed = _split_symbol(str(h.get("symbol") or ""))
                lines.append((EtfLine(name=h["name"], weight=100 * h["weight"],
                                      ticker=ticker or None), us_listed))
        if lines:
            return lines, {"source": "top_holdings", "as_of": profile.fetched_at[:10], "note": note}
        return [], {"source": None, "as_of": None, "note": note}

    def build(self, profile_id: str = DEFAULT_PROFILE_ID) -> dict[str, Any]:
        positions = self._positions(profile_id)
        fund_rows = [p for p in positions if p["type"] in _FUND_TYPES]
        stored = self._repo.get_etf_holdings([p["isin"] for p in fund_rows if p["isin"]])
        profiles = self._repo.get_fundamentals([p["symbol"] for p in fund_rows])

        entries: list[_Entry] = []
        funds: list[dict[str, Any]] = []
        direct: set[int] = set()
        fund_of: dict[int, dict[str, Any]] = {}
        for i, p in enumerate(positions):
            if p["type"] == "stock":
                ticker, us_listed = _split_symbol(p["symbol"])
                direct.add(i)
                entries.append(_Entry(i, EtfLine(name=p["name"], weight=100.0, isin=p["isin"],
                                                 ticker=ticker), us_listed))
            elif p["type"] in _FUND_TYPES:
                lines, info = self._fund_lines(p, stored, profiles)
                entries += [_Entry(i, line, us_listed) for line, us_listed in lines]
                fund_of[i] = {"symbol": p["symbol"], "name": p["name"], "portfolio_pct": p["pct"],
                              "listed_pct": min(100.0, sum(line.weight for line, _ in lines)),
                              "companies": len(lines), **info}
                funds.append(fund_of[i])

        groups: dict[int, list[_Entry]] = defaultdict(list)
        for entry, company in zip(entries, _join(entries), strict=True):
            groups[company].append(entry)

        companies = []
        weights: dict[int, dict[int, float]] = defaultdict(dict)  # position -> company -> % of it
        for company, members in groups.items():
            via: dict[int, float] = defaultdict(float)
            for m in members:
                via[m.position] += m.line.weight
            for position, weight in via.items():
                weights[position][company] = weight
            parts = {i: positions[i]["pct"] * w / 100 for i, w in via.items()}
            companies.append({
                "name": _display_name(members, direct),
                "portfolio_pct": sum(parts.values()),
                "direct_pct": sum(v for i, v in parts.items() if i in direct),
                "via": [{"symbol": positions[i]["symbol"], "portfolio_pct": v}
                        for i, v in sorted(parts.items(), key=lambda t: -t[1]) if i not in direct],
            })
        companies.sort(key=lambda c: -c["portfolio_pct"])

        complete = [i for i, f in fund_of.items()
                    if f["source"] == "issuer" and f["listed_pct"] >= _COMPLETE]
        overlaps = [{"a": positions[a]["symbol"], "b": positions[b]["symbol"],
                     "overlap_pct": sum(min(w, weights[b].get(c, 0.0))
                                        for c, w in weights[a].items())}
                    for a, b in combinations(complete, 2)]
        overlaps.sort(key=lambda o: -o["overlap_pct"])
        return {
            "companies": companies[:_TOP_COMPANIES],
            "company_count": len(companies),
            "seen_pct": min(100.0, sum(c["portfolio_pct"] for c in companies)),
            "funds": funds,
            "overlaps": overlaps,
            "can_refresh": any(p["isin"] and issuer_of(p["name"]) for p in fund_rows),
        }


def refresh_held_funds(repo: AppRepository | None = None,
                       max_age: timedelta = _WEEKLY_MAX_AGE) -> dict[str, int] | None:
    """Update the lists of the ETFs in the portfolio; None when a refresh is already running."""
    repo = repo or AppRepository()
    return EtfHoldingsService(repo).refresh(CompanyExposureService(repo).fund_isins(), max_age)
