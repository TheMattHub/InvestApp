"""Unit tests for HistoryBackfillService.

Covers: cold-symbol fetch, deep-history skip, per-symbol failure isolation,
idempotency on re-run, empty-input no-op, and MonitoringWorkflow integration."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from investapp.config import get_settings
from investapp.services.history_backfill import HistoryBackfillService
from investapp.storage import AppRepository, init_db


class _FakeYahoo:
    """Records calls; returns canned (or programmable) snapshot lists per symbol."""

    def __init__(self, responses: dict[str, list[dict]] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, str, str]] = []
        self.raise_for: set[str] = set()

    def fetch_historical_prices(
        self, symbol: str, start_date: str, end_date: str
    ) -> list[dict]:
        self.calls.append((symbol, start_date, end_date))
        if symbol in self.raise_for:
            raise RuntimeError(f"simulated failure for {symbol}")
        return list(self.responses.get(symbol, []))


@pytest.fixture()
def fresh_repo(monkeypatch, tmp_path: Path) -> AppRepository:
    """Per-test fresh DB at a temp path."""
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "backfill_test.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


def _seed_history(symbol: str, days: int, base_price: float = 100.0) -> None:
    """Insert `days` consecutive daily snapshots ending today."""
    repo = AppRepository()
    today = datetime.now(timezone.utc).date()
    snapshots = []
    for i in range(days):
        recorded = (today - timedelta(days=days - 1 - i)).isoformat()
        snapshots.append(
            {
                "symbol": symbol,
                "recorded_at": recorded,
                "price": base_price + i,
                "price_currency": "USD",
                "change_percent": None,
                "data_source": "test",
            }
        )
    repo.bulk_save_price_snapshots(snapshots)


def _yahoo_rows(symbol: str, days: int, base_price: float = 50.0) -> list[dict]:
    """Build a list of snapshot dicts mimicking what fetch_historical_prices returns."""
    today = datetime.now(timezone.utc).date()
    return [
        {
            "symbol": symbol,
            "recorded_at": (today - timedelta(days=days - 1 - i)).isoformat(),
            "price": base_price + i,
            "price_currency": "USD",
            "change_percent": None,
            "data_source": "yahoo_history",
        }
        for i in range(days)
    ]


@pytest.mark.parametrize(
    "seeded_days, target_years, expect_fetch",
    [
        (0, 5, True),     # Cold symbol → fetch
        (30, 5, True),    # Shallow history → fetch
        (1900, 3, False), # Deep history covering target → skip
    ],
)
def test_fetch_triggers_on_insufficient_history(
    fresh_repo: AppRepository, seeded_days, target_years, expect_fetch
) -> None:
    if seeded_days > 0:
        _seed_history("SYM", days=seeded_days, base_price=100.0)
    yahoo = _FakeYahoo(
        responses={"SYM": _yahoo_rows("SYM", days=1800)} if expect_fetch else {}
    )
    svc = HistoryBackfillService(repository=fresh_repo, yahoo=yahoo)

    summary = svc.backfill_symbols(["SYM"], years=target_years, max_workers=1)

    if expect_fetch:
        assert summary["fetched"] == 1
        assert summary["skipped"] == 0
        assert len(yahoo.calls) == 1
    else:
        assert summary["fetched"] == 0
        assert summary["skipped"] == 1
        assert yahoo.calls == []


def test_per_symbol_failure_does_not_abort_batch(fresh_repo: AppRepository) -> None:
    yahoo = _FakeYahoo(
        responses={
            "GOOD1": _yahoo_rows("GOOD1", days=500),
            "GOOD2": _yahoo_rows("GOOD2", days=500),
        }
    )
    yahoo.raise_for = {"BAD"}
    svc = HistoryBackfillService(repository=fresh_repo, yahoo=yahoo)

    summary = svc.backfill_symbols(["GOOD1", "BAD", "GOOD2"], years=5, max_workers=2)

    assert summary["processed"] == 3
    assert summary["fetched"] == 2
    assert summary["failed"] == 1
    assert summary["saved_rows"] == 1000


def test_rerun_is_idempotent(fresh_repo: AppRepository) -> None:
    yahoo = _FakeYahoo(responses={"NVDA": _yahoo_rows("NVDA", days=1900)})
    svc = HistoryBackfillService(repository=fresh_repo, yahoo=yahoo)

    first = svc.backfill_symbols(["NVDA"], years=5, max_workers=1)
    assert first["fetched"] == 1
    assert len(yahoo.calls) == 1

    # Second call: coverage already reaches target → skip, no Yahoo call.
    second = svc.backfill_symbols(["NVDA"], years=5, max_workers=1)
    assert second["skipped"] == 1
    assert second["fetched"] == 0
    assert len(yahoo.calls) == 1


def test_empty_input_returns_zero_summary(fresh_repo: AppRepository) -> None:
    yahoo = _FakeYahoo()
    svc = HistoryBackfillService(repository=fresh_repo, yahoo=yahoo)

    summary = svc.backfill_symbols([], years=5, max_workers=1)

    assert summary == {"processed": 0, "skipped": 0, "fetched": 0, "saved_rows": 0, "failed": 0}
    assert yahoo.calls == []


def test_monitoring_workflow_spawns_backfill_when_candidates_exist(
    fresh_repo: AppRepository,
    monkeypatch,
) -> None:
    """Integration: cycle with candidates should spawn a backfill thread."""
    from investapp.models import AssetCandidate, RiskTolerance
    from investapp.services.runtime import MonitoringWorkflow

    monkeypatch.setenv("INVESTAPP_BACKFILL_ENABLED", "1")
    get_settings.cache_clear()

    wf = MonitoringWorkflow()
    captured: list = []

    def _fake_backfill(symbols, **kwargs):
        captured.append((tuple(symbols), kwargs))
        return {"processed": len(symbols), "skipped": 0, "fetched": 0, "saved_rows": 0, "failed": 0}

    monkeypatch.setattr(wf.history_backfill, "backfill_symbols", _fake_backfill)

    candidates = [
        AssetCandidate(
            asset_id=f"a{i}",
            symbol=f"SYM{i}",
            name=f"Name {i}",
            asset_type="etf",
            regions=["Global"],
            sectors=["diversified"],
            risk_level=RiskTolerance.balanced,
            notes="",
        )
        for i in range(5)
    ]

    thread = wf._spawn_history_backfill(candidates)
    assert thread is not None
    thread.join(timeout=5)
    assert len(captured) == 1
    seen_symbols, seen_kwargs = captured[0]
    assert set(seen_symbols) == {"SYM0", "SYM1", "SYM2", "SYM3", "SYM4"}
    assert "years" in seen_kwargs and "max_workers" in seen_kwargs


def test_monitoring_workflow_skips_backfill_with_no_candidates(
    fresh_repo: AppRepository,
) -> None:
    """Fresh-install path: no candidates → no thread spawned."""
    from investapp.services.runtime import MonitoringWorkflow

    wf = MonitoringWorkflow()
    assert wf._spawn_history_backfill([]) is None


def test_monitoring_workflow_skips_backfill_when_disabled(
    fresh_repo: AppRepository,
    monkeypatch,
) -> None:
    """Master kill-switch: INVESTAPP_BACKFILL_ENABLED=0 disables the feature."""
    from investapp.models import AssetCandidate, RiskTolerance
    from investapp.services.runtime import MonitoringWorkflow

    monkeypatch.setenv("INVESTAPP_BACKFILL_ENABLED", "0")
    get_settings.cache_clear()

    wf = MonitoringWorkflow()
    candidate = AssetCandidate(
        asset_id="a",
        symbol="SYM",
        name="n",
        asset_type="etf",
        regions=["Global"],
        sectors=["diversified"],
        risk_level=RiskTolerance.balanced,
        notes="",
    )
    assert wf._spawn_history_backfill([candidate]) is None
