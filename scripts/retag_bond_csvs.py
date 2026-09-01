"""Idempotent migration: tag bond-flavored instruments with 'bond|<original>'.

Rows where ``sectors`` contains 'fixed-income' but ``asset_type`` doesn't already
include 'bond' get their asset_type changed to ``bond|<original>``.

Run from the repo root:
    python scripts/retag_bond_csvs.py
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

UNIVERSES = Path(__file__).parent.parent / "data" / "universes"


def _is_bond_sector(sectors_cell: str) -> bool:
    parts = [s.strip().lower() for s in sectors_cell.split("|")]
    return "fixed-income" in parts


def retag_file(path: Path) -> int:
    with path.open(encoding="utf-8", newline="") as fh:
        content = fh.read()

    reader = csv.DictReader(io.StringIO(content))
    if reader.fieldnames is None:
        return 0
    fieldnames = list(reader.fieldnames)
    rows = list(reader)

    changed = 0
    for row in rows:
        original_type = (row.get("asset_type") or "").strip()
        sectors_cell = (row.get("sectors") or "").strip()
        types_in_cell = [t.strip().lower() for t in original_type.split("|")]

        if "bond" in types_in_cell:
            continue  # already tagged
        if not _is_bond_sector(sectors_cell):
            continue  # not a bond instrument

        row["asset_type"] = f"bond|{original_type}"
        changed += 1

    if changed == 0:
        return 0

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")
    return changed


def main() -> None:
    total = 0
    for path in sorted(UNIVERSES.glob("*.csv")):
        if path.name.startswith("_"):
            continue
        changed = retag_file(path)
        if changed:
            print(f"  {path.name}: {changed} row(s) retagged")
            total += changed
    if total == 0:
        print("Nothing to retag — all bond instruments already have 'bond' in asset_type.")
    else:
        print(f"\nTotal: {total} row(s) updated across universe CSVs.")


if __name__ == "__main__":
    main()
