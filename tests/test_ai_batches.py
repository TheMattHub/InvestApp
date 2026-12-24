"""D1: Batch API for the weekly analysis. A fake batches client, no network."""
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from investapp import catalog
from investapp.config import get_settings
from investapp.models import AiRequest, AssetCandidate, FundamentalsSnapshot, PeriodFigures
from investapp.services import ai_budget
from investapp.services.ai_budget import AiBudget, cost_usd
from investapp.services.ai_client import AiClient
from investapp.services.ai_privacy import PrivacyViolation
from investapp.services.analysis import runner, slot
from investapp.services.app_settings import AppSettingsService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, get_connection, init_db

# conftest stubs both jobs for every test; keep the real ones.
REAL_WEEKLY_JOB = runner.run_weekly_job
REAL_COLLECT = runner.collect_ai_batches

MODEL = "claude-sonnet-5-6"
GOOD = json.dumps({"signal": "bullish", "confidence": 80, "reasoning": "Strong margins."})


class FakeBatches:
    def __init__(self):
        self.created: list[list[dict]] = []
        self.status = "in_progress"
        self.items: list = []

    def create(self, requests):
        self.created.append(requests)
        return SimpleNamespace(id=f"msgbatch_{len(self.created)}", processing_status="in_progress")

    def retrieve(self, batch_id):
        return SimpleNamespace(id=batch_id, processing_status=self.status)

    def results(self, batch_id):
        return iter(self.items)

    def finish(self, items):
        self.status, self.items = "ended", items


class FakeAnthropic:
    def __init__(self):
        self.batches = FakeBatches()
        self.sync_calls: list[dict] = []
        self.messages = SimpleNamespace(batches=self.batches)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._sync))

    def _sync(self, **kwargs):
        self.sync_calls.append(kwargs)
        raise AssertionError("no synchronous call expected")


def succeeded(cid, text=GOOD, usage=(1000, 200)):
    message = SimpleNamespace(
        model=MODEL, stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1]))
    return SimpleNamespace(custom_id=cid, result=SimpleNamespace(type="succeeded", message=message))


def errored(cid):
    return SimpleNamespace(custom_id=cid, result=SimpleNamespace(
        type="errored", error=SimpleNamespace(type="api_error")))


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "b.db"))
    get_settings.cache_clear()
    init_db()
    ai_budget._reservations.clear()
    yield AppRepository()
    ai_budget._reservations.clear()
    slot.release_ai_slot()
    get_settings.cache_clear()


@pytest.fixture()
def cat(monkeypatch):
    entries = [AssetCandidate(asset_id="aaa", symbol="AAA", name="AAA", asset_type="stock",
                              regions=["United States"], sectors=["Technology"],
                              risk_level="balanced", notes="")]
    monkeypatch.setattr(catalog, "load_catalog", lambda: entries)
    return entries


def _client(repo, fake=None, provider="anthropic", transport=None):
    repo.save_settings({"ai_provider": provider, "anthropic_api_key": "sk-test",
                        "ai_local_base_url": "http://local/v1", "ai_local_model": "llama",
                        "ai_monthly_budget_usd": "10"})
    svc = AppSettingsService(repo)
    return AiClient(repo, svc, AiBudget(repo, svc), anthropic_factory=lambda key: fake,
                    http_transport=transport)


def _req(prompt="hello") -> AiRequest:
    return AiRequest(tier=2, job_type="persona:x", system="sys", prompt=prompt,
                     max_output_tokens=600, effort="low")


def _stock(symbol="AAA"):
    return FundamentalsSnapshot(
        symbol=symbol, fetched_at="2026-10-01T00:00:00", kind="stock", sector="Tech",
        metrics={"roe": 0.3},
        annual=[PeriodFigures(period_end="2025-12-31", revenue=100.0, net_income=20.0)],
        content_hash=symbol)


def _batch_row(repo, batch_id):
    return repo.get_ai_batch(batch_id)


def _usage_rows(repo):
    with get_connection() as conn:
        return conn.execute("SELECT job_type, batch, cost_usd FROM ai_usage").fetchall()


def _reserved() -> float:
    return sum(amount for _, amount in ai_budget._reservations.values())


# ---- client ------------------------------------------------------------------------------

def test_submit_reserves_half_price_estimate_under_one_reservation(repo):
    fake = FakeAnthropic()
    client = _client(repo, fake)
    batch_id = client.submit_batch({"a": _req(), "b": _req("world")}, kind="weekly",
                                   input_tokens={"a": 1000, "b": 2000})
    expected = cost_usd(MODEL, 1000, 600, batch=True) + cost_usd(MODEL, 2000, 600, batch=True)
    assert len(ai_budget._reservations) == 1 and _reserved() == pytest.approx(expected)
    row = _batch_row(repo, batch_id)
    assert row["status"] == "submitted" and row["estimate_usd"] == pytest.approx(expected)
    assert row["reservation_id"] in ai_budget._reservations
    sent = fake.batches.created[0]
    assert [r["custom_id"] for r in sent] == ["a", "b"]
    assert sent[0]["params"]["model"] == MODEL and sent[0]["params"]["max_tokens"] == 600


def test_submit_privacy_checks_every_request_before_any_spend(repo, monkeypatch):
    fake = FakeAnthropic()
    client = _client(repo, fake)
    checked = []

    def check(req):
        checked.append(req.prompt)
        if req.prompt == "leak":
            raise PrivacyViolation("amount in prompt")

    monkeypatch.setattr(client, "check_privacy", check)
    with pytest.raises(PrivacyViolation):
        client.submit_batch({"a": _req(), "b": _req("leak")}, kind="weekly")
    assert checked == ["hello", "leak"]
    assert not fake.batches.created and not ai_budget._reservations


def test_collect_while_processing_returns_none_and_keeps_reservation(repo):
    client = _client(repo, FakeAnthropic())
    batch_id = client.submit_batch({"a": _req()}, kind="weekly")
    assert client.collect_batch(batch_id) is None
    assert len(ai_budget._reservations) == 1 and _batch_row(repo, batch_id)["status"] == "submitted"


def test_collect_settles_real_usage_at_batch_price_keyed_by_custom_id(repo):
    fake = FakeAnthropic()
    client = _client(repo, fake)
    batch_id = client.submit_batch({"a": _req(), "b": _req("x")}, kind="weekly")
    fake.batches.finish([succeeded("b", "B", usage=(300, 50)), succeeded("a", "A")])
    results = dict(client.collect_batch(batch_id))
    assert results["a"].text == "A" and results["b"].text == "B"  # by id, not position
    assert not ai_budget._reservations
    rows = _usage_rows(repo)
    real = cost_usd(MODEL, 1000, 200, batch=True) + cost_usd(MODEL, 300, 50, batch=True)
    assert all(r["batch"] == 1 for r in rows) and sum(r["cost_usd"] for r in rows) == pytest.approx(real)
    row = _batch_row(repo, batch_id)
    assert row["status"] == "ended" and row["cost_usd"] == pytest.approx(real)
    with pytest.raises(ValueError):  # closed: never collected (or charged) twice
        client.collect_batch(batch_id)


# ---- weekly job and collector ------------------------------------------------------------

def _weekly_setup(repo):
    repo.upsert_fundamentals(_stock())
    repo.add_to_watchlist(DEFAULT_PROFILE_ID, "AAA", "AAA")


def test_weekly_job_submits_one_batch_and_returns(repo, cat):
    _weekly_setup(repo)
    fake = FakeAnthropic()
    rep = REAL_WEEKLY_JOB(repo, _client(repo, fake))
    assert rep.status == "done" and "submitted" in rep.message
    assert len(fake.batches.created) == 1 and len(fake.batches.created[0]) == 3  # 3 personas
    assert not fake.sync_calls and not repo.latest_decisions(["AAA"])  # nothing written yet
    assert slot.current_job() is None


def test_collector_writes_rows_like_sync_and_errored_item_abstains(repo, cat):
    _weekly_setup(repo)
    fake = FakeAnthropic()
    REAL_WEEKLY_JOB(repo, _client(repo, fake))
    batch_id = repo.open_ai_batches()[0]["batch_id"]
    assert REAL_COLLECT(repo, _client(repo, fake)) == 0  # still processing
    ids = [r["custom_id"] for r in fake.batches.created[0]]
    fake.batches.finish([errored(ids[2]), succeeded(ids[1]), succeeded(ids[0])])
    assert REAL_COLLECT(repo, _client(repo, fake)) == 1

    items = _batch_row(repo, batch_id)["payload"]["items"]
    failed = items[ids[2]]["analyst"]
    persona_rows = {s: repo.latest_decisions(["AAA"], source=s).get("AAA")
                    for s in (p.name for p in runner.PERSONAS)}
    assert persona_rows[failed] is None  # abstained: no row, next week retries
    for name, row in persona_rows.items():
        if name != failed:
            assert row["conviction"] == pytest.approx(0.8) and row["cost_usd"] > 0
    blend = repo.latest_decisions(["AAA"], source="blend")["AAA"]
    assert blend["rating"] == "Buy" and "ai_error" in blend["data_gaps"]
    assert not fake.sync_calls and not ai_budget._reservations
    assert slot.last()["kind"] == "weekly_ai_analysis" and slot.last()["status"] == "done"


def test_open_batch_expires_after_26_hours_and_releases(repo, cat):
    client = _client(repo, FakeAnthropic())
    batch_id = client.submit_batch({"a": _req()}, kind="weekly_ai_analysis")
    with get_connection() as conn:
        conn.execute("UPDATE ai_batches SET created_at = '2026-01-01T00:00:00+00:00'")
    assert REAL_COLLECT(repo, client) == 0
    assert _batch_row(repo, batch_id)["status"] == "expired" and not ai_budget._reservations
    assert not repo.open_ai_batches()


def test_batch_expiring_after_switch_to_local_records_its_estimate(repo, cat):
    fake = FakeAnthropic()
    client = _client(repo, fake)
    batch_id = client.submit_batch({"a": _req(), "b": _req("hi")}, kind="weekly_ai_analysis")
    estimate = _batch_row(repo, batch_id)["estimate_usd"]
    repo.save_settings({"ai_provider": "local"})  # the key stays stored
    retrieved = []
    fake.batches.retrieve = lambda bid: retrieved.append(bid) or SimpleNamespace(
        id=bid, processing_status="in_progress")
    with get_connection() as conn:
        conn.execute("UPDATE ai_batches SET created_at = '2026-01-01T00:00:00+00:00'")
    local = _client(repo, fake, provider="local")
    assert REAL_COLLECT(repo, local) == 0
    assert retrieved == [batch_id]  # still polled with the stored key under the local provider
    assert _batch_row(repo, batch_id)["status"] == "expired" and not ai_budget._reservations
    rows = _usage_rows(repo)
    assert len(rows) == 2 and all(r["batch"] for r in rows)
    assert sum(r["cost_usd"] for r in rows) == pytest.approx(estimate)
    assert repo.sum_ai_cost("2000-01-01", tier=2) == pytest.approx(estimate)  # the cap counts it


def test_failed_write_after_collect_logs_batch_id(repo, cat, monkeypatch, caplog):
    fake = FakeAnthropic()
    client = _client(repo, fake)
    batch_id = client.submit_batch({"a": _req()}, kind="weekly_ai_analysis")
    fake.batches.finish([succeeded("a")])

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(runner, "_apply_batch_results", boom)
    with caplog.at_level("ERROR", logger=runner.logger.name):
        assert REAL_COLLECT(repo, client) == 1
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any(batch_id in m and "disk full" in m for m in errors)
    assert _batch_row(repo, batch_id)["status"] == "ended"


def test_restart_recreates_the_reservation_of_an_open_batch(repo, cat):
    client = _client(repo, FakeAnthropic())
    batch_id = client.submit_batch({"a": _req()}, kind="weekly_ai_analysis")
    estimate = _batch_row(repo, batch_id)["estimate_usd"]
    before = client._budget.remaining(2)
    ai_budget._reservations.clear()  # the process restarted
    assert client._budget.remaining(2) == pytest.approx(before + estimate)
    assert REAL_COLLECT(repo, client) == 0  # still processing
    assert _reserved() == pytest.approx(estimate)
    assert client._budget.remaining(2) == pytest.approx(before)
    REAL_COLLECT(repo, client)  # idempotent: not reserved twice
    assert _reserved() == pytest.approx(estimate)


def test_local_provider_falls_back_to_synchronous_calls(repo, cat):
    _weekly_setup(repo)
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": GOOD}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    fake = FakeAnthropic()
    client = _client(repo, fake, provider="local", transport=httpx.MockTransport(handler))
    rep = REAL_WEEKLY_JOB(repo, client)
    assert rep.status == "done" and rep.analysed == 1 and len(calls) == 3
    assert not fake.batches.created and not repo.open_ai_batches()


def test_collect_job_registered_every_15_minutes():
    from investapp.app import _build_scheduler
    from investapp.services.runtime import MonitoringWorkflow
    job = _build_scheduler(MonitoringWorkflow()).get_job("collect_ai_batches")
    assert job.trigger.interval.total_seconds() == 15 * 60
    assert job.max_instances == 1 and job.coalesce
