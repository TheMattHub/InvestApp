"""Batch catalog verifier — fetches Yahoo prices for unverified symbols.

Picks up to ``batch_size`` unverified symbols (``data_quality='unverified'``,
fewer than 3 prior failures, not attempted within ``cooldown_days``), calls
Yahoo Finance, marks successes as verified and failures as failed (or dead
after 3 cumulative failures).

Run standalone (one batch):
    .venv/Scripts/python.exe scripts/verify_catalog_batch.py

Wired as APScheduler cron every 2 hours via MonitoringWorkflow.run_catalog_verify().
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

logger = logging.getLogger(__name__)


def verify_batch(
    repo,
    batch_size: int = 200,
    cooldown_days: int = 30,
    _provider=None,
) -> dict[str, int]:
    """Verify one batch of unverified catalog symbols via Yahoo Finance.

    ``_provider`` is an optional pre-built QuoteProvider (used in tests).
    Returns counts: ``{"checked": N, "verified": V, "failed": F, "dead": D, "unanswered": U}``.
    Unanswered symbols (Yahoo refused or was unreachable) keep their state and are tried again."""
    symbols = repo.get_symbols_to_verify(limit=batch_size, cooldown_days=cooldown_days)
    if not symbols:
        return {"checked": 0, "verified": 0, "failed": 0, "dead": 0, "unanswered": 0}

    if _provider is None:
        from investapp.services.providers import YahooBatchedQuoteProvider
        _provider = YahooBatchedQuoteProvider()
    try:
        quotes, unanswered = _provider.fetch_quotes_checked(symbols)
    except Exception as exc:
        logger.warning("verify_batch: quote fetch failed (%s) — skipping", exc)
        quotes, unanswered = {}, set(symbols)

    verified = failed = dead = 0
    for symbol in symbols:
        q = quotes.get(symbol)
        if q is not None and q.latest_price is not None:
            repo.mark_catalog_verified(symbol)
            verified += 1
        elif symbol not in unanswered:
            is_dead = repo.mark_verification_attempt_failed(symbol)
            if is_dead:
                dead += 1
            else:
                failed += 1

    logger.info(
        "verify_batch: checked=%d verified=%d failed=%d dead=%d unanswered=%d",
        len(symbols), verified, failed, dead, len(unanswered),
    )
    return {"checked": len(symbols), "verified": verified, "failed": failed, "dead": dead,
            "unanswered": len(unanswered)}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    from investapp.storage import AppRepository, init_db

    init_db()
    repo = AppRepository()

    result = verify_batch(repo)
    print(
        f"Done. checked={result['checked']} verified={result['verified']} "
        f"failed={result['failed']} dead={result['dead']}"
    )
