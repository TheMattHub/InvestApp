"""Tests for batch catalog verification (verify_catalog_batch.py)."""
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from investapp.config import get_settings
from investapp.models import AssetCandidate, RiskTolerance
from investapp.services.providers import QuoteSnapshot
from investapp.storage import AppRepository, init_db

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from verify_catalog_batch import verify_batch

_NO_COOLDOWN = -9999


def _make_candidate(symbol, name="Corp"):
    return AssetCandidate(
        asset_id=symbol.lower(),
        symbol=symbol,
        name=name,
        asset_type="stock",
        regions=["Global"],
        sectors=["diversified"],
        risk_level=RiskTolerance.balanced,
        notes="",
        data_source="catalog",
    )


def _quote(symbol: str, price: float = 42.0) -> QuoteSnapshot:
    return QuoteSnapshot(symbol, price, 0.0, "USD", "yahoo")


@pytest.fixture()
def repo(monkeypatch, tmp_path):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "test.db"))
    get_settings.cache_clear()
    init_db()
    yield AppRepository()
    get_settings.cache_clear()


@pytest.mark.parametrize(
    "source, mark_dead, should_appear",
    [
        ("wikipedia", False, True),   # unverified from non-curated source → eligible
        ("curated", False, False),    # curated auto-verified → excluded
        ("wikipedia", True, False),   # 3 failures → dead → excluded
    ],
)
def test_get_symbols_to_verify_filters_by_state(repo, source, mark_dead, should_appear):
    cand = _make_candidate("SYM")
    repo.bulk_upsert_catalog([(cand, source, [])])
    if mark_dead:
        for _ in range(3):
            repo.mark_verification_attempt_failed("SYM")

    symbols = repo.get_symbols_to_verify(limit=10)
    assert ("SYM" in symbols) is should_appear


def test_get_symbols_to_verify_respects_limit(repo):
    for i in range(5):
        cand = _make_candidate(f"WIKI{i}")
        repo.bulk_upsert_catalog([(cand, "wikipedia", [])])

    assert len(repo.get_symbols_to_verify(limit=2)) == 2


def test_first_failure_not_dead(repo):
    cand = _make_candidate("FAIL1")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])

    is_dead = repo.mark_verification_attempt_failed("FAIL1")

    assert not is_dead
    row = repo.get_catalog_entry("FAIL1")
    assert row["data_quality"] == "unverified"
    assert row["verification_failures"] == 1


def test_failure_tracking_marks_dead_and_updates_timestamp(repo):
    cand = _make_candidate("FAIL3")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])
    assert repo.get_catalog_entry("FAIL3")["last_verification_attempt"] is None

    repo.mark_verification_attempt_failed("FAIL3")
    assert repo.get_catalog_entry("FAIL3")["last_verification_attempt"] is not None

    repo.mark_verification_attempt_failed("FAIL3")
    is_dead = repo.mark_verification_attempt_failed("FAIL3")
    assert is_dead

    row = repo.get_catalog_entry("FAIL3")
    assert row["data_quality"] == "dead"
    assert row["verification_failures"] == 3


def test_verify_batch_marks_verified_on_success(repo):
    cand = _make_candidate("GOOD1")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])

    mock_provider = MagicMock()
    mock_provider.fetch_quotes_checked.return_value = ({"GOOD1": _quote("GOOD1")}, set())

    result = verify_batch(repo, batch_size=10, _provider=mock_provider)

    assert result["verified"] == 1
    assert result["failed"] == 0
    row = repo.get_catalog_entry("GOOD1")
    assert row["data_quality"] == "verified"
    assert row["verified_at"] is not None


def test_verify_batch_marks_failed_on_no_quote(repo):
    cand = _make_candidate("NOQUOTE")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])

    mock_provider = MagicMock()
    mock_provider.fetch_quotes_checked.return_value = ({}, set())

    result = verify_batch(repo, batch_size=10, _provider=mock_provider)

    assert result["failed"] == 1
    assert result["verified"] == 0


def test_verify_batch_marks_dead_after_three_failures(repo):
    cand = _make_candidate("DEADBEEF")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])

    mock_provider = MagicMock()
    mock_provider.fetch_quotes_checked.return_value = ({}, set())

    verify_batch(repo, batch_size=10, cooldown_days=_NO_COOLDOWN, _provider=mock_provider)
    verify_batch(repo, batch_size=10, cooldown_days=_NO_COOLDOWN, _provider=mock_provider)
    result = verify_batch(repo, batch_size=10, cooldown_days=_NO_COOLDOWN, _provider=mock_provider)

    assert result["dead"] == 1
    assert repo.get_catalog_entry("DEADBEEF")["data_quality"] == "dead"


def test_verify_batch_returns_zero_when_nothing_to_verify(repo):
    result = verify_batch(repo, batch_size=10, _provider=MagicMock())
    assert result == {"checked": 0, "verified": 0, "failed": 0, "dead": 0, "unanswered": 0}


def test_verify_batch_never_counts_a_refusal_against_a_symbol(repo):
    repo.bulk_upsert_catalog([(_make_candidate("REFUSED"), "wikipedia", [])])
    provider = MagicMock()
    provider.fetch_quotes_checked.return_value = ({}, {"REFUSED"})

    for _ in range(4):
        result = verify_batch(repo, batch_size=10, cooldown_days=_NO_COOLDOWN, _provider=provider)

    assert result == {"checked": 1, "verified": 0, "failed": 0, "dead": 0, "unanswered": 1}
    row = repo.get_catalog_entry("REFUSED")
    assert row["data_quality"] == "unverified" and row["verification_failures"] == 0


def test_verify_batch_handles_provider_exception(repo):
    cand = _make_candidate("ERRSYM")
    repo.bulk_upsert_catalog([(cand, "wikipedia", [])])

    mock_provider = MagicMock()
    mock_provider.fetch_quotes_checked.side_effect = RuntimeError("network error")

    result = verify_batch(repo, batch_size=10, _provider=mock_provider)

    assert result["unanswered"] == 1  # an outage says nothing about the symbol
    assert result["failed"] == 0
    assert result["dead"] == 0
