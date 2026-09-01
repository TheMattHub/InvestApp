"""Build data/universes/bonds.csv — UCITS-first bond ETF universe.

Uses direct symbol verification via YahooBatchedQuoteProvider (crumb-backed).
All entries are bond ETFs, tagged asset_type="bond|etf". UCITS instruments
listed on LSE (.L), Xetra (.DE), or Borsa Italiana (.MI) are preferred;
US-listed fallbacks are included only where there is no UCITS equivalent.

Run from the repo root:
    python scripts/build_bonds_csv.py
"""
from __future__ import annotations

import csv
import sys
import time
from pathlib import Path

import httpx

from investapp.services.providers import YahooBatchedQuoteProvider


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"


# (symbol, name, regions, sectors, risk_level, themes, ter_pct, currency, notes)
# asset_type is always "bond|etf" (written by main()).
CANDIDATES: list[tuple[str, str, str, str, str, str, str, str, str]] = [
    # ── EUR Government bonds by duration ──────────────────────────────────────
    ("IBGS.L",  "iShares EUR Govt Bond 1-3yr UCITS ETF",          "Europe",        "fixed-income|government", "conservative", "income|stability|capital-preservation",      "0.15", "EUR", "UCITS; short duration EUR govt"),
    ("IBGM.L",  "iShares EUR Govt Bond 3-5yr UCITS ETF",          "Europe",        "fixed-income|government", "conservative", "income|stability",                           "0.15", "EUR", "UCITS; intermediate duration EUR govt"),
    ("IBGL.L",  "iShares EUR Govt Bond 7-10yr UCITS ETF",         "Europe",        "fixed-income|government", "conservative", "income|stability",                           "0.15", "EUR", "UCITS; 7-10yr duration EUR govt"),
    ("IBGZ.L",  "iShares EUR Govt Bond 15-30yr UCITS ETF",        "Europe",        "fixed-income|government", "balanced",     "income|duration-risk",                       "0.15", "EUR", "UCITS; long duration EUR govt"),
    ("VETY.L",  "Vanguard EUR Eurozone Government Bond UCITS ETF","Europe",        "fixed-income|government", "conservative", "income|stability|capital-preservation",      "0.07", "EUR", "UCITS; Vanguard EUR govt broad"),
    # ── EUR Aggregate ──────────────────────────────────────────────────────────
    ("IEGA.L",  "iShares Core EUR Govt Bond UCITS ETF",           "Europe",        "fixed-income|government", "conservative", "income|stability",                           "0.09", "EUR", "UCITS; broad EUR government"),
    ("IEAG.L",  "iShares Core EUR Aggregate Bond UCITS ETF",      "Europe",        "fixed-income|corporate",  "conservative", "income|stability|diversification",           "0.10", "EUR", "UCITS; EUR aggregate (govt + corp)"),
    # ── EUR Corporate bonds ────────────────────────────────────────────────────
    ("IEAC.L",  "iShares Core EUR Corporate Bond UCITS ETF",      "Europe",        "fixed-income|corporate",  "balanced",     "income|cash-flow",                           "0.20", "EUR", "UCITS; EUR IG corporate"),
    ("XBLC.L",  "Xtrackers iBoxx EUR Liquid Corporate Bond ETF",  "Europe",        "fixed-income|corporate",  "balanced",     "income|cash-flow",                           "0.12", "EUR", "UCITS; EUR liquid corporate bond"),
    ("SUAG.L",  "iShares EUR Corp Bond ESG UCITS ETF",            "Europe",        "fixed-income|corporate",  "balanced",     "income|esg|cash-flow",                       "0.15", "EUR", "UCITS; EUR ESG corporate"),
    # ── EUR High Yield ─────────────────────────────────────────────────────────
    ("IHYG.L",  "iShares EUR High Yield Corp Bond UCITS ETF",     "Europe",        "fixed-income|corporate",  "balanced",     "income|cash-flow|high-yield",                "0.50", "EUR", "UCITS; EUR high yield corporate"),
    ("HYLD.L",  "SPDR Bloomberg Euro High Yield Bond UCITS ETF",  "Europe",        "fixed-income|corporate",  "balanced",     "income|cash-flow|high-yield",                "0.40", "EUR", "UCITS; EUR HY alternative"),
    # ── EUR Inflation-linked ───────────────────────────────────────────────────
    ("IBCI.L",  "iShares EUR Inflation Linked Govt Bond UCITS ETF","Europe",       "fixed-income|government", "conservative", "income|inflation-protection",                "0.09", "EUR", "UCITS; EUR inflation-linked"),
    # ── Italian BTPs ──────────────────────────────────────────────────────────
    ("XBTP.MI", "Lyxor BTP Government Bond UCITS ETF",            "Europe",        "fixed-income|government", "balanced",     "income|italy|government",                    "0.07", "EUR", "UCITS; Italian BTP ETF - Borsa Italiana"),
    ("BTPE.MI", "iShares BTP UCITS ETF EUR (Acc)",                "Europe",        "fixed-income|government", "balanced",     "income|italy|government",                    "0.07", "EUR", "UCITS; Italian BTP - Borsa Italiana"),
    # ── Global Aggregate UCITS ────────────────────────────────────────────────
    ("AGGG.L",  "iShares Core Global Aggregate Bond UCITS ETF",   "Global",        "fixed-income|government", "conservative", "income|diversification|capital-preservation","0.10", "USD", "UCITS; global aggregate"),
    ("VAGS.L",  "Vanguard Global Aggregate Bond UCITS ETF",        "Global",        "fixed-income|government", "conservative", "income|diversification|capital-preservation","0.10", "USD", "UCITS; Vanguard global aggregate"),
    ("IGLH.L",  "iShares Global Govt Bond UCITS ETF USD Hedged",   "Global",        "fixed-income|government", "conservative", "income|diversification",                     "0.25", "USD", "UCITS; global government hedged"),
    # ── Emerging Markets ──────────────────────────────────────────────────────
    ("SEMB.L",  "iShares J.P. Morgan EM Bond UCITS ETF",          "Emerging Markets","fixed-income|government","balanced",    "income|international|emerging-markets",      "0.45", "USD", "UCITS; EM hard-currency bonds"),
    ("SEML.L",  "iShares J.P. Morgan EM Local Govt Bond UCITS ETF","Emerging Markets","fixed-income|government","balanced",   "income|international|emerging-markets",      "0.50", "USD", "UCITS; EM local-currency bonds"),
    ("EMBE.L",  "iShares J.P. Morgan EM Corporate Bond UCITS ETF","Emerging Markets","fixed-income|corporate", "balanced",    "income|international|emerging-markets|cash-flow","0.50","USD","UCITS; EM corporate"),
    # ── Short duration / cash-like ────────────────────────────────────────────
    ("XEOD.DE", "Xtrackers II EUR Overnight Rate Swap UCITS ETF", "Europe",        "fixed-income|government", "conservative", "income|stability|cash-equivalent",           "0.10", "EUR", "UCITS; EUR overnight rate — cash proxy"),
    ("CSH2.L",  "iShares EUR Ultrashort Bond UCITS ETF",          "Europe",        "fixed-income|government", "conservative", "income|stability|cash-equivalent",           "0.09", "EUR", "UCITS; ultra-short EUR"),
    # ── US-listed fallbacks (no UCITS equivalent) ──────────────────────────────
    ("ICVT",    "iShares Convertible Bond ETF",                   "United States", "fixed-income|corporate",  "balanced",     "income|growth|convertible",                  "0.20", "USD", "US-listed; convertible bonds"),
    ("VMBS",    "Vanguard Mortgage-Backed Securities ETF",         "United States", "fixed-income|government", "conservative", "income|stability",                           "0.04", "USD", "US-listed; agency MBS"),
    ("BKLN",    "Invesco Senior Loan ETF",                         "United States", "fixed-income|corporate",  "balanced",     "income|cash-flow|floating-rate",             "0.65", "USD", "US-listed; floating-rate senior loans"),
    ("FALN",    "iShares Fallen Angels USD Bond ETF",              "United States", "fixed-income|corporate",  "balanced",     "income|cash-flow|high-yield",                "0.25", "USD", "US-listed; fallen angels"),
    ("TIPS",    "iShares TIPS Bond ETF",                           "United States", "fixed-income|government", "conservative", "income|inflation-protection",                "0.19", "USD", "US-listed; US TIPS inflation-linked"),
]


def _search_one(client: httpx.Client, query: str) -> str | None:
    try:
        r = client.get(
            SEARCH_URL,
            params={"q": query, "quotesCount": 5, "newsCount": 0},
            headers={"User-Agent": USER_AGENT},
        )
        if r.status_code != 200:
            return None
        quotes = r.json().get("quotes", []) or []
    except Exception:
        return None
    for prefer in ("ETF", "ETP"):
        for q in quotes:
            if q.get("quoteType") == prefer and q.get("symbol"):
                return q["symbol"]
    return None


def main(dst: Path) -> int:
    candidate_symbols = [sym for sym, *_ in CANDIDATES]
    print(f"Verifying {len(candidate_symbols)} bond ETF symbols via Yahoo v7 (with crumb)…")
    provider = YahooBatchedQuoteProvider()
    quotes = provider.fetch_quotes(candidate_symbols)
    print(f"  {len(quotes)} / {len(candidate_symbols)} returned live prices.")

    # For misses, attempt a name-based search then re-verify
    misses = [c for c in CANDIDATES if c[0] not in quotes]
    if misses:
        print(f"\nAttempting search for {len(misses)} unverified symbols…")
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            client.get("https://fc.yahoo.com", headers={"User-Agent": USER_AGENT})
            for sym, name, *rest in misses:
                time.sleep(0.4)
                found = _search_one(client, name)
                if found and found != sym:
                    print(f"  {sym} -> {found} (via search for '{name}')")
                    extra = provider.fetch_quotes([found])
                    if extra:
                        quotes.update(extra)

    rows_out: list[list[str]] = [[
        "symbol", "name", "asset_type", "regions", "sectors", "risk_level",
        "themes", "isin", "ter_pct", "price_currency", "supported_platforms", "notes",
    ]]

    seen: set[str] = set()
    for sym, name, regions, sectors, risk, themes, ter, currency, notes in CANDIDATES:
        live_sym = sym if sym in quotes else None
        if live_sym is None:
            continue
        if live_sym in seen:
            continue
        seen.add(live_sym)
        yahoo_currency = quotes[live_sym].price_currency or currency
        rows_out.append([
            live_sym, name, "bond|etf", regions, sectors, risk, themes, "", ter,
            yahoo_currency, "", notes,
        ])

    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(rows_out)

    verified = len(rows_out) - 1
    print(f"\nWrote {verified} verified bond ETFs to {dst}")

    dropped = [sym for sym, *_ in CANDIDATES if sym not in seen]
    if dropped:
        print("\nDropped (no live price):")
        for s in dropped:
            print(f"  - {s}")

    return verified


if __name__ == "__main__":
    dst = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/universes/bonds.csv")
    main(dst)
