"""Tests for the AI budget ledger: pricing, tier split, reservations and calendar-month spend."""
import threading
from pathlib import Path

import pytest

from investapp import storage
from investapp.config import get_settings
from investapp.models import AiUsage
from investapp.services import ai_budget
from investapp.services.ai_budget import AiBudget, BudgetExceeded, UnknownModelPrice, cost_usd
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "budget.db"))
    get_settings.cache_clear()
    init_db()
    ai_budget._reservations.clear()
    yield AppRepository()
    ai_budget._reservations.clear()
    get_settings.cache_clear()


def _budget(repo: AppRepository, cap: float = 90, tier3_pct: float = 0) -> AiBudget:
    repo.save_settings({"ai_monthly_budget_usd": str(cap), "ai_tier3_share_pct": str(tier3_pct)})
    return AiBudget(repo, AppSettingsService(repo))


def _usage(cost: float, tier: int = 2) -> AiUsage:
    return AiUsage(tier=tier, job_type="test", provider="anthropic", model="claude-sonnet-5-5",
                   input_tokens=1, output_tokens=1, cost_usd=cost)


def test_cost_sonnet():
    assert cost_usd("claude-sonnet-5-5", 1_000_000, 100_000) == pytest.approx(3.00)


def test_cost_cache_and_batch():
    assert cost_usd("claude-opus-5-5", 0, 0, cache_read_tokens=1_000_000) == pytest.approx(0.40)
    assert cost_usd("claude-opus-5-5", 0, 0, cache_read_tokens=1_000_000, batch=True) == pytest.approx(0.20)
    assert cost_usd("claude-opus-5-5", 0, 0, cache_write_tokens=1_000_000) == pytest.approx(5.00)


def test_unknown_model_raises():
    with pytest.raises(UnknownModelPrice):
        cost_usd("gpt-nope", 1, 1)


def test_tier_split(repo):
    b = _budget(repo, cap=90, tier3_pct=20)
    assert b.monthly_cap() == 90
    assert b.tier_cap(2) == pytest.approx(72)
    assert b.tier_cap(3) == pytest.approx(18)


def test_invalid_settings_fall_back_to_defaults(repo):
    b = _budget(repo, cap="abc", tier3_pct="x")
    assert b.monthly_cap() == 90
    assert b.tier_cap(3) == 0


def test_remaining_never_negative(repo):
    b = _budget(repo, cap=90)
    repo.insert_ai_usage(_usage(50))
    b = _budget(repo, cap=30)
    assert b.remaining(2) == 0
    with pytest.raises(BudgetExceeded):
        b.reserve(2, 0.01)


def test_concurrent_reservations_respect_cap(repo, monkeypatch):
    # Two instances: the lock and reservations are process-wide, not per instance.
    # Make the race deterministic: hold each thread inside the spend read until both have arrived.
    # Without the lock both read "1.00 left" before either reserves. With the lock the second
    # thread is blocked outside, so the rendezvous times out and it proceeds after the first.
    real_sum = repo.sum_ai_cost
    rendezvous = threading.Barrier(2)

    def slow_sum(*args, **kwargs):
        value = real_sum(*args, **kwargs)
        try:
            rendezvous.wait(timeout=0.3)
        except threading.BrokenBarrierError:
            pass
        return value

    monkeypatch.setattr(repo, "sum_ai_cost", slow_sum)
    budgets = [_budget(repo, cap=1.00), AiBudget(repo, AppSettingsService(repo))]
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def worker(b: AiBudget) -> None:
        barrier.wait()
        try:
            b.reserve(2, 0.80)
            results.append(True)
        except BudgetExceeded:
            results.append(False)

    threads = [threading.Thread(target=worker, args=(b,)) for b in budgets]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == [False, True]


def test_settle_records_usage_and_releases(repo):
    b = _budget(repo, cap=10)
    rid = b.reserve(2, 4.0)
    assert b.remaining(2) == pytest.approx(6.0)
    b.settle(rid, _usage(1.5))
    assert b.remaining(2) == pytest.approx(8.5)
    assert repo.sum_ai_cost("1970-01-01T00:00:00+00:00", tier=2) == pytest.approx(1.5)


def test_release_frees_reservation(repo):
    b = _budget(repo, cap=10)
    rid = b.reserve(2, 4.0)
    b.release(rid)
    assert b.remaining(2) == pytest.approx(10.0)


def test_reservation_is_per_tier(repo):
    b = _budget(repo, cap=10, tier3_pct=50)
    b.reserve(2, 5.0)
    assert b.remaining(2) == 0
    assert b.remaining(3) == pytest.approx(5.0)


def test_previous_month_spend_not_counted(repo, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(storage, "_utc_now", lambda: "2020-01-15T10:00:00+00:00")
        repo.insert_ai_usage(_usage(80))
    b = _budget(repo, cap=90)
    assert b.remaining(2) == pytest.approx(90)
    assert repo.ai_cost_by_job_type("2020-01-01T00:00:00+00:00") == {"test": 80}


@pytest.mark.parametrize("tier", [0, 1, 4])
def test_unknown_tier_rejected(repo, tier):
    b = _budget(repo, cap=10)
    with pytest.raises(ValueError):
        b.tier_cap(tier)
    with pytest.raises(ValueError):
        b.remaining(tier)
    with pytest.raises(ValueError):
        b.reserve(tier, 1.0)


@pytest.mark.parametrize("estimate", [-1.0, float("nan")])
def test_invalid_estimate_rejected(repo, estimate):
    b = _budget(repo, cap=10)
    with pytest.raises(ValueError):
        b.reserve(2, estimate)
    assert b.remaining(2) == pytest.approx(10)


def test_settle_keeps_reservation_if_insert_fails(repo, monkeypatch):
    b = _budget(repo, cap=10)
    rid = b.reserve(2, 4.0)
    monkeypatch.setattr(repo, "insert_ai_usage", lambda row: (_ for _ in ()).throw(RuntimeError("db")))
    with pytest.raises(RuntimeError):
        b.settle(rid, _usage(1.0))
    assert b.remaining(2) == pytest.approx(6.0)
