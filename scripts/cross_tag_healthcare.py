"""Idempotent cross-sector tagging for healthcare instruments.

Adds legitimate cross-cutting sector tags to healthcare items so they survive
screening when the user's preferred_sectors doesn't include 'healthcare':

  - pharma blue-chips with dividends → + dividend
  - biotech / medical devices         → + technology
  - health providers / managed care   → + consumer
  - broad healthcare ETFs / quality   → + quality-factor

Only adds tags that genuinely describe the asset. Idempotent (no-op if already present).

Run from the repo root:
    python scripts/cross_tag_healthcare.py
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

UNIVERSES = Path(__file__).parent.parent / "data" / "universes"

# Per-symbol overrides (symbol → extra sectors to add).
# These are hand-verified; the heuristic below handles everything else.
SYMBOL_OVERRIDES: dict[str, list[str]] = {
    # S&P 500 / global blue-chip pharma with strong dividend histories
    "JNJ": ["dividend", "quality-factor"],
    "PFE": ["dividend"],
    "MRK": ["dividend", "quality-factor"],
    "ABBV": ["dividend"],
    "LLY": ["quality-factor"],
    "BMY": ["dividend"],
    "AMGN": ["dividend", "technology"],
    "BIIB": ["technology"],
    "GILD": ["dividend"],
    "VRTX": ["technology"],
    "REGN": ["technology"],
    "MRNA": ["technology"],
    # Medical devices — engineering-heavy → technology
    "ISRG": ["technology"],
    "MDT": ["technology", "dividend"],
    "BSX": ["technology"],
    "ABT": ["technology", "dividend"],
    "TMO": ["technology", "quality-factor"],
    "DHR": ["technology", "quality-factor"],
    "SYK": ["technology"],
    "EW": ["technology"],
    "ZBH": ["technology"],
    "BDX": ["technology", "dividend"],
    "BAX": ["dividend"],
    # Health insurance / managed care → consumer
    "UNH": ["consumer", "quality-factor"],
    "HUM": ["consumer"],
    "ELV": ["consumer"],
    "CVS": ["consumer", "dividend"],
    "CI": ["consumer"],
    "HCA": ["consumer"],
    "MCK": ["consumer"],
    "CNC": ["consumer"],
    # European pharma / devices
    "NVS": ["dividend", "quality-factor"],     # Novartis
    "NOVN": ["dividend", "quality-factor"],
    "ROG": ["dividend", "quality-factor"],     # Roche
    "SAN": ["dividend"],                       # Sanofi
    "GSK": ["dividend", "quality-factor"],
    "AZN": ["quality-factor"],                 # AstraZeneca
    "NOVO-B": ["quality-factor"],              # Novo Nordisk
    "NOVOB": ["quality-factor"],
    "BAY": ["dividend"],                       # Bayer
    "BAYN": ["dividend"],                      # Bayer (DE ticker base)
    "ESSR": ["consumer"],                      # EssilorLuxottica
    "EL": ["consumer"],
    # Healthcare ETFs
    "XLV": ["quality-factor"],
    "VHT": ["quality-factor"],
    "IHE": ["dividend"],
    "IHI": ["technology"],
    "IHF": ["consumer"],
    "IYH": ["quality-factor"],
    "IBB": ["technology"],
    "XBI": ["technology"],
    "ARKG": ["technology"],
    "WBIO": ["technology"],
    "XHCA": ["quality-factor"],
    "XDWH": ["quality-factor"],
    # Healthcare funds
    "PHCHX": ["quality-factor"],   # Pictet Health
    "PICBT": ["technology"],       # Pictet Biotech
    "MGHWS": ["quality-factor"],   # BGF World Healthscience
}

# Heuristic: keywords in name/symbol → extra sectors
BIOTECH_KEYWORDS = ("biotech", "biotechnology", "genomic", "gene", "bioscience", "biopharma")
DEVICE_KEYWORDS  = ("device", "devices", "medtech", "instrument", "diagnostic")
PHARMA_KEYWORDS  = ("pharma", "pharmaceutical")
INSURER_KEYWORDS = ("health care provider", "managed care", "insurance")


def _sectors_from_name(name: str, symbol: str) -> list[str]:
    n = name.lower()
    extra: list[str] = []
    if any(k in n for k in BIOTECH_KEYWORDS):
        extra.append("technology")
    elif any(k in n for k in DEVICE_KEYWORDS):
        extra.append("technology")
    elif any(k in n for k in INSURER_KEYWORDS):
        extra.append("consumer")
    elif any(k in n for k in PHARMA_KEYWORDS):
        extra.append("dividend")
    return extra


def _add_sectors(existing: str, to_add: list[str]) -> tuple[str, int]:
    parts = [s.strip() for s in existing.split("|") if s.strip()]
    added = 0
    for tag in to_add:
        if tag not in parts:
            parts.append(tag)
            added += 1
    return "|".join(parts), added


def retag_file(path: Path) -> int:
    with path.open(encoding="utf-8", newline="") as fh:
        content = fh.read()

    reader = csv.DictReader(io.StringIO(content))
    if reader.fieldnames is None:
        return 0
    fieldnames = list(reader.fieldnames)
    if "sectors" not in fieldnames:
        return 0
    rows = list(reader)

    total_added = 0
    for row in rows:
        sectors_cell = (row.get("sectors") or "").strip()
        if "healthcare" not in [s.strip().lower() for s in sectors_cell.split("|")]:
            continue  # not a healthcare instrument

        symbol = (row.get("symbol") or "").strip().upper()
        name   = (row.get("name") or "").strip()

        extra: list[str] = []
        # Try full symbol first, then base (strip exchange suffix like .L, .SW, .PA)
        base_symbol = symbol.split(".")[0]
        if symbol in SYMBOL_OVERRIDES:
            extra = SYMBOL_OVERRIDES[symbol]
        elif base_symbol in SYMBOL_OVERRIDES:
            extra = SYMBOL_OVERRIDES[base_symbol]
        else:
            extra = _sectors_from_name(name, symbol)

        if extra:
            new_sectors, n = _add_sectors(sectors_cell, extra)
            if n:
                row["sectors"] = new_sectors
                total_added += n

    if total_added == 0:
        return 0

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")
    return total_added


def main() -> None:
    grand_total = 0
    for path in sorted(UNIVERSES.glob("*.csv")):
        if path.name.startswith("_"):
            continue
        added = retag_file(path)
        if added:
            print(f"  {path.name}: {added} sector tag(s) added")
            grand_total += added
    if grand_total == 0:
        print("Nothing to cross-tag — all healthcare items already have cross-cutting sectors.")
    else:
        print(f"\nTotal: {grand_total} sector tag(s) added.")


if __name__ == "__main__":
    main()
