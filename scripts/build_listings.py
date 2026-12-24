"""Build data/universes/_listings.csv.gz, the wide list behind search: shares, ETFs and funds on the
world's exchanges, with their ISIN where it is known.

Source: FinanceDatabase by Jeroen Bouma (MIT, see THIRD_PARTY_NOTICES.md). The file is built by hand
and committed, so the app needs no download; run this again before a release:
    .venv/Scripts/python.exe scripts/build_listings.py

The source gives some funds the ISIN of another share class (paying dividends out or not, hedged into another currency), or
of the fund that had the ticker before. listing_isin_fixes.csv corrects those; check_listing_isins.py finds new ones.

Left out: delisted assets, listings on small regional or foreign markets when the same ISIN trades on
a main exchange, and groups of funds that Yahoo has no prices for.
"""
from __future__ import annotations

import bz2
import csv
import gzip
import io
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

_URL = "https://raw.githubusercontent.com/JerBouma/FinanceDatabase/main/compression/{}.bz2"
_FIXES = Path(__file__).with_name("listing_isin_fixes.csv")
COLUMNS = ("symbol", "name", "isin", "currency", "type", "region", "sector", "risk", "size")

# Yahoo's exchange codes: German regional floors, US over the counter, and markets that mostly list
# foreign companies a second time.
_SECOND_CHOICE = {"FRA", "STU", "BER", "MUN", "DUS", "HAM", "HAN", "PNK", "OQB", "OQX", "OEM", "IOB",
                  "MEX", "VIE", "SAO", "BUE"}
_FUNDS_WITHOUT_PRICES = {"MCE", "VIE", "MEX"}  # none of 25 tried had one, or no use outside the country

_EUROPE = {
    "Austria", "Belgium", "Bulgaria", "Croatia", "Cyprus", "Czech Republic", "Denmark", "Estonia",
    "Finland", "France", "Germany", "Gibraltar", "Greece", "Guernsey", "Hungary", "Iceland", "Ireland",
    "Isle of Man", "Italy", "Jersey", "Latvia", "Liechtenstein", "Lithuania", "Luxembourg", "Malta",
    "Monaco", "Netherlands", "Norway", "Poland", "Portugal", "Romania", "Slovakia", "Slovenia", "Spain",
    "Sweden", "Switzerland", "United Kingdom"}
_ASIA = {"Japan", "Hong Kong", "Singapore", "South Korea", "Taiwan", "Macau"}
_EMERGING_ASIA = {"China", "India", "Indonesia", "Malaysia", "Philippines", "Thailand", "Vietnam",
                  "Pakistan", "Bangladesh", "Sri Lanka", "Kazakhstan"}
_DEVELOPED = {"United States", "Canada", "Australia", "New Zealand", "Israel", "Bermuda", "Cayman Islands"}

# A fund's region, from its name. The first that fits counts.
_FUND_REGIONS = [
    ("Emerging Markets", r"emerging|\bEM\b|china|india\b|brazil|latin|turkey|indonesia|vietnam|africa"),
    ("Global", r"world|global|all.country|acwi|international"),
    ("Europe", r"europe|euro\b|eurozone|\bEMU\b|stoxx|\bDAX\b|\bMIB\b|\bCAC\b|\bUK\b|FTSE 100|german|france|"
               r"italy|btp|spain|swiss|nordic|\beur\b.*(bond|gov|corp)"),
    ("United States", r"\bUSA?\b|s&p|nasdaq|russell|dow jones|treasury|u\.s\."),
    ("Asia", r"japan|topix|nikkei|asia|pacific|korea|taiwan|hong kong"),
]
_SECTORS = {
    "Industrials": "industrials", "Materials": "materials", "Financials": "financials",
    "Information Technology": "technology", "Consumer Discretionary": "consumer",
    "Consumer Staples": "consumer", "Health Care": "healthcare", "Real Estate": "real-estate",
    "Communication Services": "communication", "Energy": "energy", "Utilities": "utilities"}
_SIZES = ("Nano Cap", "Micro Cap", "Small Cap", "Mid Cap", "Large Cap", "Mega Cap")
_GEARED = re.compile(r"leverag|\bshort\b(?!.?(term|dur|mat))|inverse|\bultra(short|pro)?\b|[-+ ][2-5]x\b|\b[2-5]x ", re.IGNORECASE)


def _rows(name: str) -> list[dict[str, str]]:
    import httpx

    response = httpx.get(_URL.format(name), timeout=120, follow_redirects=True)
    response.raise_for_status()
    csv.field_size_limit(10**9)
    rows = csv.DictReader(io.StringIO(bz2.decompress(response.content).decode("utf-8")))
    return [r for r in rows if r["symbol"] and r["name"].strip() and r.get("delisted") != "True"]


def _company(row: dict[str, str]) -> dict[str, str]:
    country, size = row["country"], row["market_cap"]
    region = ("Europe" if country in _EUROPE else "Asia" if country in _ASIA
              else "Emerging Markets|Asia" if country in _EMERGING_ASIA else country if country in
              {"United States", "Canada"} else "Asia Pacific" if country in {"Australia", "New Zealand"}
              else "Global" if not country or country in _DEVELOPED else "Emerging Markets")
    return {"type": "stock", "region": region, "sector": _SECTORS.get(row["sector"], ""),
            "risk": "growth" if size in _SIZES[3:] else "aggressive",
            "size": str(_SIZES.index(size) + 1) if size in _SIZES else ""}


def _fund(row: dict[str, str], kind: str) -> dict[str, str]:
    name, group, category = row["name"], row["category_group"], row["category"]
    region = next((r for r, words in _FUND_REGIONS if re.search(words, name, re.IGNORECASE)), "")
    if not region and category == "Emerging Markets":
        region = category
    bond, cash = group == "Fixed Income", group == "Cash" or category == "Money Market Instruments"
    if group == "Derivatives" or _GEARED.search(name):
        risk = "aggressive"
    elif cash or category in {"Government Bonds", "Treasury Bonds", "Investment Grade Bonds"}:
        risk = "conservative"
    else:
        risk = "balanced" if bond else "growth"
    return {"type": f"bond|{kind}" if (bond or cash) and kind == "etf" else kind, "region": region or "Global",
            "sector": "fixed-income" if bond or cash else _SECTORS.get(group, ""), "risk": risk, "size": ""}


def corrected(etfs: list[dict[str, str]], fixes: Path = _FIXES) -> list[dict[str, str]]:
    """With the right ISIN, or none where only the wrong one is known, and the fund's new name where it has one.
    A fix counts only while the source still has the same wrong ISIN."""
    with fixes.open(encoding="utf-8", newline="") as text:
        known = {(f["symbol"], f["wrong"]): f for f in csv.DictReader(text)}
    return [r | {"isin": f["right"], "name": f["name"] or r["name"]} if (f := known.get((r["symbol"], r["isin"]))) else r
            for r in etfs]


def build(equities: list[dict], etfs: list[dict], funds: list[dict]) -> list[dict[str, str]]:
    from investapp.services.listings import valid_isin

    etfs = corrected(etfs)
    out: dict[str, dict[str, str]] = {}
    for rows, describe in ((equities, _company), (etfs, lambda r: _fund(r, "etf"))):
        listed = {r["isin"] for r in rows if r["isin"] and r["exchange"] not in _SECOND_CHOICE}
        for r in rows:
            if r["exchange"] in _SECOND_CHOICE:
                if not r["isin"] or r["isin"] in listed:
                    continue
                listed.add(r["isin"])
            out.setdefault(r["symbol"], r | describe(r))
    for r in funds:
        if r["exchange"] not in _FUNDS_WITHOUT_PRICES:
            out.setdefault(r["symbol"], r | {"isin": ""} | _fund(r, "fund"))
    for r in out.values():
        r["name"] = " ".join(r["name"].split())
        r["isin"] = r["isin"] if valid_isin(r["isin"]) else ""
    return [out[s] for s in sorted(out)]


def write(rows: list[dict[str, str]], target: Path, columns: tuple[str, ...] = COLUMNS) -> None:
    text = io.StringIO()
    writer = csv.DictWriter(text, columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    with target.open("wb") as raw, gzip.GzipFile("", "wb", 9, raw, mtime=0) as packed:
        packed.write(text.getvalue().encode("utf-8"))


if __name__ == "__main__":
    from investapp.services.listings import FILE

    found = build(_rows("equities"), _rows("etfs"), _rows("funds"))
    write(found, FILE)
    print(f"{len(found)} listings, {sum(bool(r['isin']) for r in found)} with an ISIN, "
          f"{FILE.stat().st_size / 1e6:.1f} MB")
