"""Build data/universes/funds.csv via Yahoo Finance search-then-verify.

For each fund-query in CANDIDATES we hit Yahoo's search API to find the canonical
symbol, then verify it returns a live price via the v7 quote endpoint (with the
crumb dance). Only verified funds make it into the CSV — no dead entries.

The candidate list mixes:
  * UCITS funds (Pictet, JPM, BlackRock, Fidelity, Carmignac, Schroders, MS,
    Allianz, Amundi, Robeco, Nordea, Aberdeen, Comgest, T. Rowe Price,
    Janus Henderson, Anima, Eurizon, Mediolanum, Arca, Templeton, M&G)
  * A handful of US mutual funds for benchmark comparison (Vanguard, Fidelity,
    American Funds, Dodge & Cox).
"""
from __future__ import annotations

import csv
import sys
import time
from pathlib import Path

import httpx

from investapp.services.providers import YahooBatchedQuoteProvider


SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


# (query, name, asset_type, regions, sectors, risk_level, themes, ter_pct, fallback_currency, notes)
CANDIDATES: list[tuple[str, str, str, str, str, str, str, str, str, str]] = [
    # ── Pictet (popular Italian retail distribution) ──────────────────────────
    ("Pictet Global Megatrend Selection R EUR",  "Pictet-Global Megatrend Selection R EUR",  "fund", "Global",     "diversified",            "growth",       "growth|innovation|trend",    "1.94", "EUR", ""),
    ("Pictet Robotics R EUR",                     "Pictet-Robotics R EUR",                     "fund", "Global",     "technology|industrials", "growth",       "growth|innovation|ai|trend", "2.27", "EUR", ""),
    ("Pictet Water R EUR",                        "Pictet-Water R EUR",                        "fund", "Global",     "utilities|industrials",  "balanced",     "esg|trend|diversification",  "2.07", "EUR", ""),
    ("Pictet Security R EUR",                     "Pictet-Security R EUR",                     "fund", "Global",     "technology",             "growth",       "growth|innovation|trend",    "2.07", "EUR", ""),
    ("Pictet Health R EUR",                       "Pictet-Health R EUR",                       "fund", "Global",     "healthcare",             "growth",       "growth|innovation",          "2.07", "EUR", ""),
    ("Pictet Nutrition R EUR",                    "Pictet-Nutrition R EUR",                    "fund", "Global",     "consumer|healthcare",    "balanced",     "trend|esg",                  "2.07", "EUR", ""),
    ("Pictet Clean Energy Transition R EUR",      "Pictet-Clean Energy Transition R EUR",      "fund", "Global",     "energy|clean-tech",      "growth",       "esg|energy-transition|trend","2.07", "EUR", ""),
    ("Pictet Digital R EUR",                      "Pictet-Digital R EUR",                      "fund", "Global",     "technology",             "growth",       "growth|innovation|ai|trend", "2.07", "EUR", ""),
    ("Pictet Premium Brands R EUR",               "Pictet-Premium Brands R EUR",               "fund", "Global",     "consumer",               "growth",       "growth|quality",             "2.07", "EUR", ""),
    ("Pictet Biotech R EUR",                      "Pictet-Biotech R EUR",                      "fund", "Global",     "healthcare",             "growth",       "growth|innovation",          "2.27", "EUR", ""),
    ("Pictet Timber R EUR",                       "Pictet-Timber R EUR",                       "fund", "Global",     "materials",              "balanced",     "esg|diversification",        "2.07", "EUR", ""),
    # ── JPMorgan ──────────────────────────────────────────────────────────────
    ("JPM Global Income A acc EUR",               "JPM Global Income Fund A (acc) - EUR",      "fund", "Global",     "diversified",            "balanced",     "income|cash-flow|diversification", "1.45", "EUR", ""),
    ("JPM Global Income Conservative",            "JPM Global Income Conservative A acc EUR",  "fund", "Global",     "diversified",            "conservative", "income|cash-flow|defensive", "1.30", "EUR", ""),
    ("JPM US Select Equity A acc USD",            "JPM US Select Equity Plus A (acc) USD",     "fund", "United States","diversified",          "growth",       "growth|core",                "1.80", "USD", ""),
    ("JPM Europe Equity Plus A EUR",              "JPM Europe Equity Plus A (perf) (acc) EUR", "fund", "Europe",     "diversified",            "growth",       "international|diversification","1.80", "EUR", ""),
    ("JPM Global Macro Opportunities A acc EUR",  "JPM Global Macro Opportunities A acc EUR",  "fund", "Global",     "diversified",            "balanced",     "defensive|diversification",  "1.70", "EUR", ""),
    ("JPM Emerging Markets Equity A acc USD",     "JPM Emerging Markets Equity A acc USD",     "fund", "Emerging Markets|Asia","diversified",  "growth",       "growth|international",       "1.80", "USD", ""),
    ("JPM US Technology A acc USD",               "JPM US Technology A acc USD",               "fund", "United States","technology",           "growth",       "growth|innovation|ai|trend", "1.80", "USD", ""),
    # ── BlackRock Global Funds (BGF) ──────────────────────────────────────────
    ("BGF World Technology A2 USD",               "BGF World Technology A2 USD",               "fund", "Global",     "technology",             "growth",       "growth|innovation|ai|trend", "1.81", "USD", ""),
    ("BGF World Healthscience A2",                "BGF World Healthscience A2 USD",            "fund", "Global",     "healthcare",             "growth",       "growth|quality|innovation",  "1.81", "USD", ""),
    ("BGF World Gold A2 USD",                     "BGF World Gold A2 USD",                     "fund", "Global",     "materials",              "aggressive",   "inflation-protection|defensive","2.05","USD", ""),
    ("BGF World Mining A2 USD",                   "BGF World Mining A2 USD",                   "fund", "Global",     "materials",              "aggressive",   "inflation-protection|trend", "2.06", "USD", ""),
    ("BGF Sustainable Energy A2 EUR",             "BGF Sustainable Energy A2 EUR",             "fund", "Global",     "energy|clean-tech",      "growth",       "esg|energy-transition",      "1.81", "EUR", ""),
    ("BGF US Flexible Equity A2 USD",             "BGF US Flexible Equity A2 USD",             "fund", "United States","diversified",          "growth",       "broad-market|core",          "1.81", "USD", ""),
    ("BGF Continental European Flexible A2 EUR",  "BGF Continental European Flexible A2 EUR",  "fund", "Europe",     "diversified",            "growth",       "international|diversification","1.81","EUR", ""),
    ("BGF Asian Dragon A2 USD",                   "BGF Asian Dragon A2 USD",                   "fund", "Asia",       "diversified",            "growth",       "growth|international",       "1.81", "USD", ""),
    ("BGF Emerging Markets A2 USD",               "BGF Emerging Markets A2 USD",               "fund", "Emerging Markets","diversified",       "growth",       "growth|international",       "1.81", "USD", ""),
    # ── Fidelity Funds (UCITS, FF series) ─────────────────────────────────────
    ("Fidelity Funds Global Technology Y USD",    "Fidelity Funds Global Technology Y-Acc-USD","fund", "Global",     "technology",             "growth",       "growth|innovation|ai|trend", "1.20", "USD", ""),
    ("Fidelity Funds World A EUR",                "Fidelity Funds World A-Acc-EUR",            "fund", "Global",     "diversified",            "growth",       "broad-market|core|diversification","1.95","EUR", ""),
    ("Fidelity Funds America A USD",              "Fidelity Funds America A-Acc-USD",          "fund", "United States","diversified",          "growth",       "broad-market|core",          "1.92", "USD", ""),
    ("Fidelity Funds European Dynamic A EUR",     "Fidelity Funds European Dynamic Growth A-Acc-EUR","fund","Europe","diversified",           "growth",       "international|growth",       "1.91", "EUR", ""),
    ("Fidelity Funds Sustainable Asia Equity A USD","Fidelity Funds Sustainable Asia Equity A-Acc-USD","fund","Asia","diversified",            "growth",       "esg|growth|international",   "1.92", "USD", ""),
    ("Fidelity Funds Global Dividend A EUR",      "Fidelity Funds Global Dividend A-Acc-EUR",  "fund", "Global",     "dividend",               "balanced",     "income|quality|dividend",    "1.92", "EUR", ""),
    ("Fidelity Funds Asia Pacific Opportunities A USD","Fidelity Funds Asia Pacific Opportunities A-Acc-USD","fund","Asia","diversified",      "growth",       "growth|international",       "1.92", "USD", ""),
    # ── Allianz Global Investors ──────────────────────────────────────────────
    ("Allianz Global Artificial Intelligence A USD","Allianz Global Artificial Intelligence AT USD","fund","Global","technology",             "aggressive",   "growth|innovation|ai|trend", "2.05", "USD", ""),
    ("Allianz Europe Equity Growth A EUR",        "Allianz Europe Equity Growth A EUR",        "fund", "Europe",     "diversified",            "growth",       "growth|international",       "2.07", "EUR", ""),
    ("Allianz Income and Growth A USD",           "Allianz Income and Growth AT USD",          "fund", "United States","diversified",          "balanced",     "income|growth|cash-flow",    "1.80", "USD", ""),
    ("Allianz Strategy Conservative A EUR",       "Allianz Strategy Conservative AT EUR",      "fund", "Global",     "diversified",            "conservative", "income|defensive|diversification","1.50","EUR", ""),
    # ── Schroders ─────────────────────────────────────────────────────────────
    ("Schroder ISF Global Sustainable Growth A USD","Schroder ISF Global Sustainable Growth A USD","fund","Global","diversified",             "growth",       "esg|growth|quality",         "1.50", "USD", ""),
    ("Schroder ISF Global Climate Change Equity A USD","Schroder ISF Global Climate Change Equity A USD","fund","Global","energy|clean-tech", "growth",       "esg|energy-transition|trend","1.50", "USD", ""),
    ("Schroder ISF Emerging Asia A USD",          "Schroder ISF Emerging Asia A USD",          "fund", "Emerging Markets|Asia","diversified", "growth",       "growth|international",       "1.50", "USD", ""),
    ("Schroder ISF Asian Opportunities A USD",    "Schroder ISF Asian Opportunities A USD",    "fund", "Asia",       "diversified",            "growth",       "growth|international",       "1.50", "USD", ""),
    ("Schroder ISF European Equity Yield A EUR",  "Schroder ISF European Equity Yield A EUR",  "fund", "Europe",     "dividend",               "balanced",     "income|dividend|international","1.50","EUR", ""),
    # ── Morgan Stanley ────────────────────────────────────────────────────────
    ("MS INVF Global Brands A USD",               "MS INVF Global Brands A USD",               "fund", "Global",     "consumer|diversified",   "balanced",     "quality|defensive|dividend", "1.40", "USD", ""),
    ("MS INVF Global Opportunity A USD",          "MS INVF Global Opportunity A USD",          "fund", "Global",     "diversified",            "growth",       "growth|quality|innovation",  "1.40", "USD", ""),
    ("MS INVF US Advantage A USD",                "MS INVF US Advantage A USD",                "fund", "United States","diversified",          "growth",       "growth|innovation",          "1.40", "USD", ""),
    ("MS INVF Asia Opportunity A USD",            "MS INVF Asia Opportunity A USD",            "fund", "Asia",       "diversified",            "growth",       "growth|international",       "1.40", "USD", ""),
    ("MS INVF Sustainable Emerging Markets A USD","MS INVF Sustainable Emerging Markets A USD","fund", "Emerging Markets","diversified",       "growth",       "esg|growth|international",   "1.40", "USD", ""),
    # ── Carmignac ─────────────────────────────────────────────────────────────
    ("Carmignac Patrimoine A EUR Acc",            "Carmignac Patrimoine A EUR Acc",            "fund", "Global",     "diversified",            "balanced",     "income|defensive|diversification","1.80","EUR", ""),
    ("Carmignac Investissement A EUR Acc",        "Carmignac Investissement A EUR Acc",        "fund", "Global",     "diversified",            "growth",       "growth|quality",             "1.50", "EUR", ""),
    ("Carmignac Securite A EUR Acc",              "Carmignac Sécurité A EUR Acc",              "fund", "Europe",     "fixed-income",           "conservative", "income|stability",           "1.10", "EUR", ""),
    ("Carmignac Emergents A EUR Acc",             "Carmignac Emergents A EUR Acc",             "fund", "Emerging Markets","diversified",       "growth",       "growth|international",       "1.95", "EUR", ""),
    # ── M&G ───────────────────────────────────────────────────────────────────
    ("M&G Lux Optimal Income A EUR Acc",          "M&G (Lux) Optimal Income A EUR Acc",        "fund", "Global",     "fixed-income|corporate", "balanced",     "income|cash-flow|diversification","1.39","EUR",""),
    ("M&G Lux Global Macro Bond A EUR Acc",       "M&G (Lux) Global Macro Bond A EUR Acc",     "fund", "Global",     "fixed-income",           "conservative", "income|stability|diversification","1.18","EUR",""),
    # ── Amundi / Pioneer ──────────────────────────────────────────────────────
    ("Amundi Funds Global Equity A EUR",          "Amundi Funds Global Equity A EUR",          "fund", "Global",     "diversified",            "growth",       "broad-market|core",          "1.80", "EUR", ""),
    ("Amundi Funds Pioneer US Equity Fundamental Growth A USD","Amundi Funds Pioneer US Equity Fundamental Growth A USD","fund","United States","diversified","growth","growth|quality","1.85","USD",""),
    ("Amundi Funds Pioneer US Equity Research A USD","Amundi Funds Pioneer US Equity Research A USD","fund","United States","diversified",     "growth",       "growth|quality",             "1.85", "USD", ""),
    ("Amundi Funds Pioneer Global High Yield A USD","Amundi Funds Pioneer Global High Yield A USD","fund","Global",  "fixed-income|corporate", "balanced",     "income|cash-flow",           "1.40", "USD", ""),
    # ── Robeco ────────────────────────────────────────────────────────────────
    ("Robeco Global Consumer Trends D EUR",       "Robeco Global Consumer Trends D EUR",       "fund", "Global",     "consumer",               "growth",       "growth|trend",               "1.50", "EUR", ""),
    ("Robeco BP Global Premium Equities D EUR",   "Robeco BP Global Premium Equities D EUR",   "fund", "Global",     "diversified",            "balanced",     "quality|dividend",           "1.50", "EUR", ""),
    ("Robeco New World Financials D EUR",         "Robeco New World Financials D EUR",         "fund", "Global",     "financials",             "balanced",     "sector|growth",              "1.50", "EUR", ""),
    ("Robeco Sustainable Global Stars Equities D EUR","Robeco Sustainable Global Stars Equities D EUR","fund","Global","diversified",          "growth",       "esg|growth|quality",         "1.50", "EUR", ""),
    # ── Templeton / Franklin ──────────────────────────────────────────────────
    ("Templeton Global Bond A acc USD",           "Templeton Global Bond A (acc) USD",         "fund", "Global",     "fixed-income",           "balanced",     "income|cash-flow|diversification","1.41","USD",""),
    ("Franklin US Opportunities A acc USD",       "Franklin US Opportunities A (acc) USD",     "fund", "United States","diversified",          "growth",       "growth|innovation",          "1.83", "USD", ""),
    ("Templeton Asian Growth A USD",              "Templeton Asian Growth A USD",              "fund", "Asia",       "diversified",            "growth",       "growth|international",       "2.10", "USD", ""),
    # ── Nordea ────────────────────────────────────────────────────────────────
    ("Nordea 1 Global Climate and Environment BP EUR","Nordea 1 - Global Climate and Environment BP EUR","fund","Global","energy|clean-tech",  "growth",       "esg|energy-transition|trend","1.79", "EUR", ""),
    ("Nordea 1 Stable Return BP EUR",             "Nordea 1 - Stable Return BP EUR",           "fund", "Global",     "diversified",            "conservative", "income|defensive|stability", "1.71", "EUR", ""),
    ("Nordea 1 European High Yield Bond BP EUR",  "Nordea 1 - European High Yield Bond BP EUR","fund", "Europe",     "fixed-income|corporate", "balanced",     "income|cash-flow",           "1.30", "EUR", ""),
    # ── Aberdeen / abrdn ──────────────────────────────────────────────────────
    ("abrdn Asia Pacific Equity A USD",           "abrdn Asia Pacific Equity A Acc USD",       "fund", "Asia",       "diversified",            "growth",       "growth|international",       "1.75", "USD", ""),
    ("abrdn Emerging Markets Equity A USD",       "abrdn Emerging Markets Equity A Acc USD",   "fund", "Emerging Markets","diversified",       "growth",       "growth|international",       "1.75", "USD", ""),
    # ── Comgest ───────────────────────────────────────────────────────────────
    ("Comgest Growth Europe EUR Acc",             "Comgest Growth Europe EUR Acc",             "fund", "Europe",     "diversified",            "growth",       "growth|quality",             "1.50", "EUR", ""),
    ("Comgest Growth World EUR Acc",              "Comgest Growth World EUR Acc",              "fund", "Global",     "diversified",            "growth",       "growth|quality",             "1.50", "EUR", ""),
    # ── T. Rowe Price (UCITS share classes) ───────────────────────────────────
    ("T Rowe Price US Blue Chip Equity A USD",    "T. Rowe Price US Blue Chip Equity A USD",   "fund", "United States","diversified",          "growth",       "growth|quality",             "1.60", "USD", ""),
    ("T Rowe Price Global Focused Growth A USD",  "T. Rowe Price Global Focused Growth Equity A USD","fund","Global","diversified",            "growth",       "growth|quality",             "1.60", "USD", ""),
    # ── Janus Henderson ───────────────────────────────────────────────────────
    ("Janus Henderson Global Technology Leaders A2 USD","Janus Henderson Global Technology Leaders A2 USD","fund","Global","technology","growth","growth|innovation|ai|trend","1.95","USD",""),
    ("Janus Henderson Global Life Sciences A2 USD","Janus Henderson Global Life Sciences A2 USD","fund","Global","healthcare",              "growth",       "growth|innovation",          "1.95", "USD", ""),
    # ── Healthcare-focused funds (cross-tagged with technology / quality-factor) ─
    ("Allianz Global Health A EUR",               "Allianz Global Health AT EUR",              "fund", "Global",     "healthcare|quality-factor",      "growth",       "growth|innovation|quality",  "1.90", "EUR", ""),
    ("Polar Capital Healthcare Opportunities",    "Polar Capital Funds Global Healthcare Inc", "fund", "Global",     "healthcare|quality-factor",      "growth",       "growth|quality|innovation",  "1.50", "USD", ""),
    ("Polar Capital Biotechnology",               "Polar Capital Biotechnology Fund",          "fund", "Global",     "healthcare|technology",          "aggressive",   "growth|innovation|technology","1.70","USD", ""),
    ("Janus Henderson Horizon Biotechnology A2",  "Janus Henderson Horizon Biotechnology A2 USD","fund","Global",   "healthcare|technology",          "aggressive",   "growth|innovation|technology","1.95","USD", ""),
    ("BNP Paribas Health Care Innovators",        "BNP Paribas Health Care Innovators Classic","fund","Global",    "healthcare|technology",          "growth",       "growth|innovation|quality",  "1.80", "EUR", ""),
    ("AB International Health Care A USD",        "AB International Health Care Portfolio A USD","fund","Global",  "healthcare|quality-factor",      "balanced",     "quality|dividend|growth",    "1.55", "USD", ""),
    ("Fidelity Funds Healthcare Innovation Y EUR","Fidelity Funds Healthcare Innovation Y-Acc-EUR","fund","Global","healthcare|technology",          "growth",       "growth|innovation|quality",  "0.90", "EUR", ""),
    ("Wellington Global Health Care Equity I EUR","Wellington Management Global Health Care",   "fund", "Global",   "healthcare|quality-factor",      "balanced",     "quality|growth|innovation",  "0.75", "EUR", ""),
    ("Candriam Biotechnology A USD",              "Candriam Equities L Biotechnology A USD",   "fund", "Global",     "healthcare|technology",          "aggressive",   "growth|innovation|technology","2.00","USD", ""),
    ("Schroders Healthcare Innovation A EUR",     "Schroder ISF Global Health Innovation A EUR","fund","Global",   "healthcare|technology",          "growth",       "growth|innovation|quality",  "1.50", "EUR", ""),
    # ── Italian houses (Borsa Italiana-listed share classes preferred) ────────
    ("Anima Crescita Italia",                     "Anima Crescita Italia A",                   "fund", "Europe",     "diversified",            "growth",       "growth|international",       "1.95", "EUR", ""),
    ("Anima Iniziativa Italia",                   "Anima Iniziativa Italia A",                 "fund", "Europe",     "diversified",            "balanced",     "international|quality",      "1.85", "EUR", ""),
    ("Anima Geo Globale",                         "Anima Geo Globale A",                       "fund", "Global",     "diversified",            "growth",       "broad-market|diversification","1.95","EUR", ""),
    ("Anima Bond Euro",                           "Anima Bond Euro A",                         "fund", "Europe",     "fixed-income|government","conservative", "income|stability",           "1.20", "EUR", ""),
    ("Eurizon Azioni Italia",                     "Eurizon Azioni Italia A",                   "fund", "Europe",     "diversified",            "balanced",     "international",              "1.80", "EUR", ""),
    ("Eurizon EasyFund Equity Italy",             "Eurizon EasyFund Equity Italy A EUR",       "fund", "Europe",     "diversified",            "balanced",     "international",              "1.62", "EUR", ""),
    ("Eurizon Azioni Europa",                     "Eurizon Azioni Europa A",                   "fund", "Europe",     "diversified",            "growth",       "international|diversification","1.85","EUR",""),
    ("Eurizon Azioni America",                    "Eurizon Azioni America A",                  "fund", "United States","diversified",          "growth",       "broad-market|core",          "1.95", "EUR", ""),
    ("Mediolanum Challenge Italian Equity",       "Mediolanum Challenge Italian Equity SHA",   "fund", "Europe",     "diversified",            "balanced",     "international",              "2.16", "EUR", ""),
    ("Mediolanum Best Brands Premium Coupon",     "Mediolanum Best Brands Premium Coupon",     "fund", "Global",     "diversified",            "balanced",     "income|cash-flow|diversification","1.95","EUR",""),
    ("Mediolanum Challenge Energy Equity",        "Mediolanum Challenge Energy Equity SHA",    "fund", "Global",     "energy",                 "balanced",     "sector|energy",              "2.16", "EUR", ""),
    ("Arca Bond Corporate",                       "Arca Bond Corporate",                       "fund", "Europe",     "fixed-income|corporate", "conservative", "income|stability",           "1.10", "EUR", ""),
    ("Arca Azioni Italia",                        "Arca Azioni Italia",                        "fund", "Europe",     "diversified",            "balanced",     "international",              "2.10", "EUR", ""),
    ("Fideuram Italia",                           "Fideuram Italia A",                         "fund", "Europe",     "diversified",            "balanced",     "international",              "2.00", "EUR", ""),
    # ── US mutual funds (proper Yahoo tickers — useful benchmark references) ──
    ("VFIAX",                                     "Vanguard 500 Index Fund Admiral",           "fund", "United States","diversified",          "growth",       "broad-market|core",          "0.04", "USD", ""),
    ("FXAIX",                                     "Fidelity 500 Index Fund",                   "fund", "United States","diversified",          "growth",       "broad-market|core",          "0.015","USD", ""),
    ("VTSAX",                                     "Vanguard Total Stock Market Index Admiral", "fund", "United States","diversified",          "growth",       "broad-market|core|diversification","0.04","USD",""),
    ("FZROX",                                     "Fidelity ZERO Total Market Index Fund",     "fund", "United States","diversified",          "growth",       "broad-market|core",          "0.00", "USD", ""),
    ("FCNTX",                                     "Fidelity Contrafund",                       "fund", "United States","diversified",          "growth",       "growth|innovation",          "0.39", "USD", ""),
    ("AGTHX",                                     "American Funds Growth Fund of America A",   "fund", "United States","diversified",          "growth",       "growth|quality",             "0.61", "USD", ""),
    ("DODGX",                                     "Dodge & Cox Stock Fund",                    "fund", "United States","diversified",          "balanced",     "quality",                    "0.51", "USD", ""),
    ("VWELX",                                     "Vanguard Wellington Fund Investor",         "fund", "United States","diversified",          "balanced",     "income|quality|diversification","0.25","USD",""),
    ("VWINX",                                     "Vanguard Wellesley Income Investor",        "fund", "United States","diversified",          "conservative", "income|stability|dividend",  "0.23", "USD", ""),
    ("VDIGX",                                     "Vanguard Dividend Growth",                  "fund", "United States","dividend",             "balanced",     "income|quality|dividend",    "0.30", "USD", ""),
    ("VBTLX",                                     "Vanguard Total Bond Market Index Admiral",  "fund", "United States","fixed-income|government","conservative","income|stability|capital-preservation","0.05","USD",""),
    ("VTIAX",                                     "Vanguard Total International Stock Admiral","fund", "Europe|Asia|Emerging Markets","diversified","growth", "international|diversification","0.11", "USD", ""),
]


def _yahoo_search_one(client: httpx.Client, query: str) -> str | None:
    try:
        r = client.get(
            SEARCH_URL,
            params={"q": query, "quotesCount": 6, "newsCount": 0},
            headers={"User-Agent": USER_AGENT},
        )
        if r.status_code != 200:
            return None
        data = r.json()
    except Exception:
        return None

    quotes = data.get("quotes", []) or []
    for prefer in ("MUTUALFUND", "ETF", "ETP"):
        for q in quotes:
            if q.get("quoteType") == prefer and q.get("symbol"):
                return q["symbol"]
    for q in quotes:
        if q.get("symbol"):
            return q["symbol"]
    return None


def _yahoo_search(client: httpx.Client, query: str) -> str | None:
    """Search Yahoo for a fund. Tries the full query first, then a simplified
    version (first 3 words) as a fallback. Sleeps to avoid throttling."""
    sym = _yahoo_search_one(client, query)
    if sym:
        return sym
    # Fallback: simpler query — drop share-class suffixes that confuse search.
    simpler = " ".join(query.split()[:3])
    if simpler != query:
        time.sleep(0.4)
        return _yahoo_search_one(client, simpler)
    return None


def main(dst: Path) -> int:
    print(f"Resolving {len(CANDIDATES)} fund queries via Yahoo search…")
    resolved: list[tuple[str, ...]] = []
    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        # warm cookies once (the search endpoint is more relaxed but still benefits)
        client.get("https://fc.yahoo.com", headers={"User-Agent": USER_AGENT})
        for query, name, atype, regions, sectors, risk, themes, ter, currency, notes in CANDIDATES:
            time.sleep(0.4)  # Yahoo's anonymous search endpoint throttles fast loops.
            sym = _yahoo_search(client, query)
            if sym:
                resolved.append((sym, name, atype, regions, sectors, risk, themes, ter, currency, notes))
            else:
                print(f"  - search miss: {query}")
    print(f"Resolved {len(resolved)} / {len(CANDIDATES)} via search.")

    print("\nVerifying live prices via v7 (with crumb)…")
    provider = YahooBatchedQuoteProvider()
    quotes = provider.fetch_quotes([r[0] for r in resolved])
    print(f"Verified {len(quotes)} / {len(resolved)} returned live prices.\n")

    rows_out: list[list[str]] = []
    rows_out.append([
        "symbol", "name", "asset_type", "regions", "sectors", "risk_level",
        "themes", "isin", "ter_pct", "price_currency", "supported_platforms", "notes",
    ])

    by_family: dict[str, int] = {}
    seen_symbols: set[str] = set()
    duplicates: list[tuple[str, str]] = []
    for sym, name, atype, regions, sectors, risk, themes, ter, currency, notes in resolved:
        if sym not in quotes:
            continue
        if sym in seen_symbols:
            duplicates.append((sym, name))
            continue
        seen_symbols.add(sym)
        # Trust Yahoo's reported currency over our guess.
        yahoo_currency = quotes[sym].price_currency or currency
        rows_out.append([
            sym, name, atype, regions, sectors, risk, themes, "", ter, yahoo_currency, "", notes,
        ])
        family = name.split()[0].strip(",-")
        by_family[family] = by_family.get(family, 0) + 1

    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(rows_out)

    print(f"Wrote {len(rows_out) - 1} verified funds to {dst}")
    print("\nCoverage by family:")
    for family, count in sorted(by_family.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {family:18s} {count}")

    print("\nFunds dropped (search OK but no live price):")
    dropped = [(s, n) for (s, n, *_) in resolved if s not in quotes]
    for sym, name in dropped:
        print(f"  - {sym:20s} {name}")

    if duplicates:
        print("\nFunds dropped (duplicate symbol from fuzzy search):")
        for sym, name in duplicates:
            print(f"  - {sym:20s} {name}")

    return len(rows_out) - 1


if __name__ == "__main__":
    dst = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/universes/funds.csv")
    main(dst)
