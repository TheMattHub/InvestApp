"""Append verified healthcare ETFs to etfs_us.csv and etfs_ucits.csv.

Verifies each candidate symbol via YahooBatchedQuoteProvider before writing.
Skips symbols already in the target CSV. Idempotent.

Run from the repo root:
    python scripts/append_healthcare_etfs.py
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

from investapp.services.providers import YahooBatchedQuoteProvider


UNIVERSES = Path(__file__).parent.parent / "data" / "universes"

# (target_csv, symbol, name, regions, sectors, risk_level, themes, ter_pct, currency, notes)
CANDIDATES: list[tuple[str, str, str, str, str, str, str, str, str, str]] = [
    # ── US-listed healthcare ETFs → etfs_us.csv ───────────────────────────────
    ("etfs_us.csv",   "IHE",     "iShares U.S. Pharmaceuticals ETF",               "United States", "healthcare|dividend",             "balanced", "income|dividend|healthcare",          "0.40", "USD", "US pharma large-cap; dividend cross-tag"),
    ("etfs_us.csv",   "IHI",     "iShares U.S. Medical Devices ETF",                "United States", "healthcare|technology",           "growth",   "growth|innovation|healthcare",        "0.40", "USD", "Medical devices; technology cross-tag"),
    ("etfs_us.csv",   "IHF",     "iShares U.S. Healthcare Providers ETF",           "United States", "healthcare|consumer",             "balanced", "income|consumer|healthcare",          "0.40", "USD", "Managed care / providers; consumer cross-tag"),
    ("etfs_us.csv",   "IYH",     "iShares U.S. Healthcare ETF",                     "United States", "healthcare|quality-factor",       "balanced", "quality|diversification|healthcare",  "0.40", "USD", "Broad US healthcare; quality-factor"),
    ("etfs_us.csv",   "BBH",     "VanEck Biotech ETF",                               "United States", "healthcare|technology",           "aggressive","growth|innovation|technology|healthcare","0.35","USD","Top 25 biotech; technology cross-tag"),
    ("etfs_us.csv",   "FBT",     "First Trust NYSE Arca Biotechnology Index ETF",   "United States", "healthcare|technology",           "aggressive","growth|innovation|technology|healthcare","0.55","USD","Equal-weight biotech"),
    ("etfs_us.csv",   "PJP",     "Invesco Pharmaceuticals ETF",                      "United States", "healthcare|dividend",             "balanced", "income|dividend|healthcare",          "0.56", "USD", "Dynamic pharma selection"),
    # ── UCITS healthcare ETFs → etfs_ucits.csv ────────────────────────────────
    ("etfs_ucits.csv","HEAL.L",  "iShares Global Healthcare UCITS ETF",             "Global",        "healthcare|quality-factor",       "balanced", "quality|diversification|healthcare",  "0.25", "USD", "UCITS; global healthcare broad"),
    ("etfs_ucits.csv","XHCA.DE", "Xtrackers MSCI World Health Care UCITS ETF",      "Global",        "healthcare|quality-factor",       "balanced", "quality|diversification|healthcare",  "0.25", "USD", "UCITS Xetra; MSCI World health care"),
    ("etfs_ucits.csv","WBIO.L",  "WisdomTree BioRevolution UCITS ETF",              "Global",        "healthcare|technology",           "aggressive","growth|innovation|technology|healthcare","0.45","USD","UCITS; genomics/biotech innovation"),
]


def _existing_symbols(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        return {(row.get("symbol") or "").strip().upper() for row in reader}


def main() -> None:
    all_symbols = list({sym for _, sym, *_ in CANDIDATES})
    print(f"Verifying {len(all_symbols)} healthcare ETF symbols via Yahoo…")
    provider = YahooBatchedQuoteProvider()
    quotes = provider.fetch_quotes(all_symbols)
    print(f"  {len(quotes)} / {len(all_symbols)} returned live prices.")

    # Group by target CSV
    by_csv: dict[str, list[tuple]] = {}
    for row in CANDIDATES:
        target = row[0]
        by_csv.setdefault(target, []).append(row)

    for csv_name, rows in by_csv.items():
        path = UNIVERSES / csv_name
        existing = _existing_symbols(path)

        to_append: list[list[str]] = []
        for _, sym, name, regions, sectors, risk, themes, ter, currency, notes in rows:
            if sym.upper() in existing:
                print(f"  {sym}: already in {csv_name}, skipping")
                continue
            if sym not in quotes:
                print(f"  {sym}: no live price, skipping")
                continue
            yahoo_currency = quotes[sym].price_currency or currency
            to_append.append([sym, name, "etf", regions, sectors, risk, themes, "", ter, yahoo_currency, "", notes])

        if not to_append:
            print(f"  {csv_name}: nothing new to append")
            continue

        # Read existing content to get fieldnames
        with path.open(encoding="utf-8", newline="") as fh:
            content = fh.read()
        reader = csv.DictReader(io.StringIO(content))
        fieldnames = list(reader.fieldnames or [])
        existing_rows = list(reader)

        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        # Write header + existing
        dict_writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
        dict_writer.writeheader()
        dict_writer.writerows(existing_rows)
        # Append new rows using positional order matching fieldnames
        col_order = ["symbol","name","asset_type","regions","sectors","risk_level","themes","isin","ter_pct","price_currency","supported_platforms","notes"]
        for row in to_append:
            row_dict = dict(zip(col_order, row))
            dict_writer.writerow(row_dict)
            print(f"  + {row[0]:12s} -> {csv_name}")

        path.write_text(buf.getvalue(), encoding="utf-8")

    print("\nDone.")


if __name__ == "__main__":
    main()
