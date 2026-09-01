"""Eager historical-price backfill for the screened pool.

Triggered post-monitoring-cycle: takes the top-N scored candidates and ensures
each has up to N years of daily-close history stored locally, so the chart
modal opens instantly for any horizon. Idempotent — symbols whose oldest
stored snapshot already covers the target window are skipped without hitting
Yahoo."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta

from investapp.services.providers import YahooQuoteProvider
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)


class HistoryBackfillService:
    """Fetch and persist deep daily-close history for a set of symbols.

    Designed to be invoked from the monitoring cycle thread. Per-symbol failures
    are logged and counted, never raised — one bad ticker can't abort the batch.
    """

    def __init__(
        self,
        repository: AppRepository | None = None,
        yahoo: YahooQuoteProvider | None = None,
    ) -> None:
        self.repository = repository or AppRepository()
        self.yahoo = yahoo or YahooQuoteProvider()

    def backfill_symbols(
        self,
        symbols: list[str],
        *,
        years: int = 10,
        max_workers: int = 4,
        coverage_wiggle_days: int = 60,
    ) -> dict:
        """Backfill up to `years` of daily history for each symbol.

        Returns a summary dict:
            {processed, skipped, fetched, saved_rows, failed}
        """
        summary = {"processed": 0, "skipped": 0, "fetched": 0, "saved_rows": 0, "failed": 0}
        if not symbols:
            return summary

        today = datetime.now(UTC).date()
        target_start = today - timedelta(days=years * 365)
        coverage_threshold = (target_start + timedelta(days=coverage_wiggle_days)).isoformat()
        end_date_iso = today.isoformat()
        target_start_iso = target_start.isoformat()

        unique_symbols = list({s for s in symbols if s})
        logger.info(
            "history-backfill: starting (symbols=%d, years=%d, workers=%d)",
            len(unique_symbols),
            years,
            max_workers,
        )

        def _process_one(symbol: str) -> tuple[str, str, int]:
            """Return (symbol, outcome, rows_saved). outcome ∈ {skipped, fetched, failed}."""
            try:
                oldest = self.repository.get_earliest_recorded_date(symbol)
                if oldest is not None and oldest <= coverage_threshold:
                    return symbol, "skipped", 0

                rows = self.yahoo.fetch_historical_prices(symbol, target_start_iso, end_date_iso)
                if not rows:
                    return symbol, "failed", 0

                saved = self.repository.bulk_save_price_snapshots(rows)
                return symbol, "fetched", saved
            except Exception as exc:
                logger.warning("history-backfill: %s failed: %s", symbol, exc)
                return symbol, "failed", 0

        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="hb") as pool:
            futures = [pool.submit(_process_one, s) for s in unique_symbols]
            for fut in as_completed(futures):
                symbol, outcome, rows_saved = fut.result()
                summary["processed"] += 1
                if outcome == "skipped":
                    summary["skipped"] += 1
                elif outcome == "fetched":
                    summary["fetched"] += 1
                    summary["saved_rows"] += rows_saved
                else:
                    summary["failed"] += 1

        logger.info(
            "history-backfill: done (processed=%d skipped=%d fetched=%d saved_rows=%d failed=%d)",
            summary["processed"],
            summary["skipped"],
            summary["fetched"],
            summary["saved_rows"],
            summary["failed"],
        )
        return summary
