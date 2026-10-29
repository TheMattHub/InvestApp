"""AI client: gating order (config, privacy, budget), usage settlement, local provider."""
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from investapp.config import get_settings
from investapp.models import AiRequest
from investapp.services import ai_budget, ai_client
from investapp.services.ai_budget import AiBudget, BudgetExceeded
from investapp.services.ai_client import AiClient, AiNotConfigured, AiRefusal
from investapp.services.ai_privacy import PrivacyViolation
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository, get_connection, init_db


@pytest.fixture()
def repo(monkeypatch, tmp_path: Path) -> AppRepository:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "client.db"))
    get_settings.cache_clear()
    init_db()
    ai_budget._reservations.clear()
    yield AppRepository()
    ai_budget._reservations.clear()
    get_settings.cache_clear()


class FakeAnthropic:
    def __init__(self, model="claude-sonnet-5-5", stop_reason="end_turn", raises=None,
                 usage=(1000, 200)):
        self.calls: list[dict] = []
        self._model, self._stop, self._raises, self._usage = model, stop_reason, raises, usage
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self._raises:
            raise self._raises
        return SimpleNamespace(
            model=self._model, stop_reason=self._stop,
            content=[SimpleNamespace(type="text", text="answer")],
            usage=SimpleNamespace(input_tokens=self._usage[0], output_tokens=self._usage[1]),
        )


def _client(repo, fake=None, provider="anthropic", transport=None, **settings):
    repo.save_settings({"ai_provider": provider, "anthropic_api_key": "sk-test",
                        "ai_local_model": "llama", **settings})
    svc = AppSettingsService(repo)
    return AiClient(repo, svc, AiBudget(repo, svc), anthropic_factory=lambda key: fake,
                    http_transport=transport)


def _req(**kw) -> AiRequest:
    return AiRequest(tier=2, job_type="test", system="sys", prompt="hello", **kw)


def _rows(repo) -> list:
    with get_connection() as conn:
        return conn.execute("SELECT model, cost_usd FROM ai_usage").fetchall()


def test_not_configured_raises(repo):
    client = _client(repo, FakeAnthropic(), provider="none")
    assert not client.is_configured()
    with pytest.raises(AiNotConfigured):
        client.complete(_req(), 100)


def test_missing_anthropic_package_gives_install_hint(repo, monkeypatch):
    monkeypatch.setattr(ai_client, "_anthropic_importable", lambda: False)
    repo.save_settings({"ai_provider": "anthropic", "anthropic_api_key": "sk-test"})
    svc = AppSettingsService(repo)
    client = AiClient(repo, svc, AiBudget(repo, svc))  # no factory -> needs the real package
    with pytest.raises(AiNotConfigured, match=r"pip install -e \.\[ai\]"):
        client.complete(_req(), 100)


def test_anthropic_success_records_usage(repo):
    fake = FakeAnthropic()
    result = _client(repo, fake).complete(_req(), 1000)
    assert result.cost_usd == pytest.approx(0.004)
    assert result.text == "answer"
    assert len(_rows(repo)) == 1
    call = fake.calls[0]
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert call["output_config"] == {"effort": "medium"}


def test_fallback_model_priced_by_response_model(repo):
    result = _client(repo, FakeAnthropic(model="claude-opus-5-5")).complete(_req(), 1000)
    assert result.model == "claude-opus-5-5"
    assert result.cost_usd == pytest.approx(0.008)
    assert _rows(repo)[0]["model"] == "claude-opus-5-5"


def test_privacy_violation_blocks_before_spend(repo, monkeypatch):
    monkeypatch.setattr(ai_client, "forbidden_numbers", lambda r: {5000.0})
    fake = FakeAnthropic()
    client = _client(repo, fake)
    before = client._budget.remaining(2)
    with pytest.raises(PrivacyViolation):
        client.complete(AiRequest(tier=2, job_type="t", system="s", prompt="I have 5000"), 100)
    assert fake.calls == [] and _rows(repo) == []
    assert ai_budget._reservations == {}
    assert client._budget.remaining(2) == before


def test_budget_exceeded_blocks_call(repo):
    fake = FakeAnthropic()
    client = _client(repo, fake, ai_monthly_budget_usd="0.001")
    with pytest.raises(BudgetExceeded):
        client.complete(_req(), 1000)
    assert fake.calls == []


def test_refusal_settles_then_raises(repo):
    client = _client(repo, FakeAnthropic(stop_reason="refusal"))
    with pytest.raises(AiRefusal):
        client.complete(_req(), 1000)
    assert len(_rows(repo)) == 1
    assert ai_budget._reservations == {}


def test_local_call_costs_zero_and_skips_privacy(repo, monkeypatch):
    monkeypatch.setattr(ai_client, "forbidden_numbers", lambda r: pytest.fail("privacy ran"))
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        })

    client = _client(repo, provider="local", transport=httpx.MockTransport(handler),
                     ai_local_base_url="http://local/v1")
    result = client.complete(_req(uses_personal_data=True), 12)
    assert (result.provider, result.cost_usd, result.text) == ("local", 0.0, "hi")
    assert (result.input_tokens, result.output_tokens) == (12, 3)
    assert seen["url"] == "http://local/v1/chat/completions"
    assert client.estimate_cost(_req(), 12) == 0.0


def test_exception_releases_reservation(repo):
    client = _client(repo, FakeAnthropic(raises=RuntimeError("boom")))
    before = client._budget.remaining(2)
    with pytest.raises(RuntimeError):
        client.complete(_req(), 1000)
    assert client._budget.remaining(2) == before
    assert _rows(repo) == []


def test_thorough_role_uses_thorough_model(repo):
    fake = FakeAnthropic(model="claude-opus-5-5")
    _client(repo, fake).complete(_req(model_role="thorough"), 100)
    assert fake.calls[0]["model"] == "claude-opus-5-5"
