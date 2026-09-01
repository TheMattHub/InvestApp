"""Build data/universes/sp500.csv from a Wikipedia-derived S&P 500 constituents CSV.

Input format (columns we use): Symbol, Security, GICS Sector, GICS Sub-Industry
Output format: symbol,name,asset_type,regions,sectors,risk_level,themes,isin,ter_pct,price_currency,supported_platforms,notes

Multi-value fields (regions, sectors, themes, supported_platforms) are pipe-delimited.

Sub-industry → extra sector tag:
  * "Semiconductors" / "Semiconductor Materials & Equipment" → adds `|semiconductors`
"""
from __future__ import annotations

import csv
import io
import sys
import urllib.request
from pathlib import Path

SOURCE_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"


GICS_TO_SECTOR: dict[str, str] = {
    "Industrials": "industrials",
    "Health Care": "healthcare",
    "Information Technology": "technology",
    "Consumer Discretionary": "consumer",
    "Consumer Staples": "consumer",
    "Energy": "energy",
    "Financials": "financials",
    "Utilities": "utilities",
    "Real Estate": "real-estate",
    "Materials": "materials",
    "Communication Services": "communication",
}

SEMI_SUB_INDUSTRIES: set[str] = {
    "Semiconductors",
    "Semiconductor Materials & Equipment",
}


def _normalize_symbol(raw: str) -> str:
    """Convert raw S&P 500 ticker to InvestApp internal symbol format.

    Class B shares like BRK.B and BF.B become BRK-B.US / BF-B.US to match
    Yahoo Finance's URL-friendly form."""
    s = raw.strip().upper()
    s = s.replace(".", "-")  # BRK.B → BRK-B
    return f"{s}.US"


def _fetch_source() -> str:
    print(f"Fetching {SOURCE_URL}...")
    req = urllib.request.Request(SOURCE_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8")


def build(dst: Path) -> int:
    raw = _fetch_source()

    rows_out: list[list[str]] = []
    rows_out.append([
        "symbol", "name", "asset_type", "regions", "sectors", "risk_level",
        "themes", "isin", "ter_pct", "price_currency", "supported_platforms", "notes",
    ])

    reader = csv.DictReader(io.StringIO(raw))
    semis_tagged = 0
    for row in reader:
        sym_raw = (row.get("Symbol") or "").strip()
        name = (row.get("Security") or "").strip()
        gics = (row.get("GICS Sector") or "").strip()
        sub_industry = (row.get("GICS Sub-Industry") or "").strip()
        if not sym_raw or not name:
            continue
        sector = GICS_TO_SECTOR.get(gics, "diversified")
        if sub_industry in SEMI_SUB_INDUSTRIES:
            sector = f"{sector}|semiconductors"
            semis_tagged += 1
        rows_out.append([
            _normalize_symbol(sym_raw),
            name,
            "stock",
            "United States",
            sector,
            "growth",
            "",        # themes
            "",        # isin (not provided by Wikipedia)
            "",        # ter_pct (stocks have no expense ratio)
            "USD",
            "",        # supported_platforms (loader fills default)
            "",        # notes
        ])
    print(f"  Tagged {semis_tagged} semiconductor companies via GICS Sub-Industry.")

    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(rows_out)
    return len(rows_out) - 1


if __name__ == "__main__":
    dst = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/universes/sp500.csv")
    n = build(dst)
    print(f"Wrote {n} rows to {dst}")
