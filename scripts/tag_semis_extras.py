"""Idempotent semiconductors tagging for non-S&P universe CSVs.

The S&P 500 CSV gets semis tagging dynamically via GICS Sub-Industry in
``build_sp500_csv.py``. For non-S&P CSVs (ETFs, European blue chips), there
is no authoritative sub-industry source, so this short hand-curated list
adds the ``semiconductors`` sector tag where appropriate.

Run from the repo root:
    python scripts/tag_semis_extras.py
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

UNIVERSES = Path(__file__).parent.parent / "data" / "universes"

# Per-CSV symbol → ensure `semiconductors` tag in sectors field.
SYMBOL_TARGETS: dict[str, set[str]] = {
    "etfs_us.csv": {"SMH", "SMH.US", "SOXX", "SOXX.US", "SOXL", "SOXL.US", "PSI", "PSI.US"},
    "europe_blue_chips.csv": {"ASML.AS"},
}


def _ensure_semi_tag(sectors_cell: str) -> tuple[str, bool]:
    parts = [s.strip() for s in sectors_cell.split("|") if s.strip()]
    if "semiconductors" in parts:
        return sectors_cell, False
    parts.append("semiconductors")
    return "|".join(parts), True


def tag_file(path: Path, targets: set[str]) -> int:
    if not path.exists():
        return 0
    with path.open(encoding="utf-8", newline="") as fh:
        content = fh.read()

    reader = csv.DictReader(io.StringIO(content))
    if reader.fieldnames is None:
        return 0
    fieldnames = list(reader.fieldnames)
    rows = list(reader)

    changed = 0
    for row in rows:
        symbol = (row.get("symbol") or "").strip()
        if symbol.upper() not in {t.upper() for t in targets}:
            continue
        new_sectors, did_change = _ensure_semi_tag(row.get("sectors") or "")
        if did_change:
            row["sectors"] = new_sectors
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
    for csv_name, targets in SYMBOL_TARGETS.items():
        path = UNIVERSES / csv_name
        changed = tag_file(path, targets)
        if changed:
            print(f"  {csv_name}: {changed} row(s) tagged with 'semiconductors'")
            total += changed
    if total == 0:
        print("Nothing to tag - all targeted semis already carry the tag.")
    else:
        print(f"\nTotal: {total} row(s) updated.")


if __name__ == "__main__":
    main()
