"""Look for ETFs in the wide list that carry the ISIN of another share class or fund.

    .venv/Scripts/python.exe scripts/check_listing_isins.py

Run it after scripts/build_listings.py. It asks OpenFIGI (public identifiers, no key) for the tickers of every European
ETF's ISIN, which takes about 20 minutes, and prints each listing whose ticker belongs to another ISIN of the
list, as `symbol,wrong,right,name`. Tickers get used again after a fund closes, so check each line (the issuer's
site, or the name) before adding it to scripts/listing_isin_fixes.csv; then build the list once more.
"""
from __future__ import annotations

import csv
import gzip
import sys
import time
from collections import defaultdict
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

_URL = "https://api.openfigi.com/v3/mapping"
_PER_REQUEST = 10  # the most OpenFIGI takes without a key
_EXCHANGES = {"MI": ("IM",), "DE": ("GY", "GR"), "L": ("LN",), "AS": ("NA",), "PA": ("FP",), "SW": ("SW", "SE")}


def ending(symbol: str) -> str:
    return symbol.rpartition(".")[2] if "." in symbol else ""


def ask(client: httpx.Client, isins: list[str]) -> dict[str, set[tuple[str, str]]]:
    """ISIN -> its (exchange code, ticker) pairs."""
    for _ in range(10):
        response = client.post(_URL, json=[{"idType": "ID_ISIN", "idValue": i} for i in isins])
        if response.status_code == 429:
            time.sleep(int(response.headers.get("ratelimit-reset", 30)) + 1)
            continue
        response.raise_for_status()
        return {isin: {(e["exchCode"], e["ticker"].replace("/", "-")) for e in answer.get("data", []) if e.get("ticker")}
                for isin, answer in zip(isins, response.json(), strict=True)}
    raise SystemExit("OpenFIGI keeps refusing; try again later")


def mismatches(rows: list[dict[str, str]], tickers: dict[str, set[tuple[str, str]]]) -> list[tuple[dict[str, str], list[str]]]:
    """Listings whose ticker belongs to other ISINs of the list, not to their own."""
    owners: dict[tuple[str, str], set[str]] = defaultdict(set)
    for isin, pairs in tickers.items():
        for pair in pairs:
            owners[pair].add(isin)
    out = []
    for row in rows:
        ticker, exchanges = row["symbol"].rpartition(".")[0], _EXCHANGES.get(ending(row["symbol"]), ())
        found = set().union(*(owners.get((code, ticker), set()) for code in exchanges))
        if found and row["isin"] not in found:
            out.append((row, sorted(found)))
    return out


if __name__ == "__main__":
    from investapp.services.listings import FILE

    with gzip.open(FILE, "rt", encoding="utf-8", newline="") as text:
        etfs = [r for r in csv.DictReader(text) if "etf" in r["type"] and r["isin"] and ending(r["symbol"]) in _EXCHANGES]
    wanted, known = sorted({r["isin"] for r in etfs}), {}
    with httpx.Client(timeout=40) as http:
        for start in range(0, len(wanted), _PER_REQUEST):
            known |= ask(http, wanted[start:start + _PER_REQUEST])
            print(f"\r{len(known)} of {len(wanted)}", end="", file=sys.stderr)
    print(file=sys.stderr)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    for row, right in mismatches(etfs, known):
        writer.writerow([row["symbol"], row["isin"], "|".join(right), row["name"]])
