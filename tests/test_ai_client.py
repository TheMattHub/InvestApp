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


def test_parse_failure_settles_estimate_and_reraises(repo):
    """A2: the call was made (and billed) but the reply was unreadable: keep the estimate on the
    ledger instead of releasing it, so the spend stays counted."""
    fake = FakeAnthropic()
    fake._create = lambda **kw: SimpleNamespace(
        model="claude-sonnet-5-5", stop_reason="end_turn", content=[],
        usage=SimpleNamespace(input_tokens="garbage", output_tokens=1),
    )
    fake.beta = SimpleNamespace(messages=SimpleNamespace(create=fake._create))
    client = _client(repo, fake)
    with pytest.raises(ValueError):
        client.complete(_req(), 1000)
    rows = _rows(repo)
    assert len(rows) == 1
    assert rows[0]["cost_usd"] == pytest.approx(client.estimate_cost(_req(), 1000))
    assert not ai_budget._reservations


def test_unpriced_served_model_keeps_label_and_prices_at_highest(repo):
    """A3: the label stays the served model; the cost is the most expensive known price."""
    result = _client(repo, FakeAnthropic(model="claude-future-9")).complete(_req(), 1000)
    assert result.model == "claude-future-9"
    assert _rows(repo)[0]["model"] == "claude-future-9"
    assert result.cost_usd == pytest.approx((1000 * 10.00 + 200 * 50.00) / 1_000_000)


def test_input_token_estimate_is_optional(repo):
    """A6: default estimate is (len(system)+len(prompt))//3 + 200."""
    client = _client(repo, FakeAnthropic())
    req = _req()
    expected = (len(req.system) + len(req.prompt)) // 3 + 200
    assert client.estimate_cost(req) == client.estimate_cost(req, expected)
    assert client.complete(req).text == "answer"


def test_complete_passes_held_symbols_to_privacy(repo, monkeypatch):
    monkeypatch.setattr(ai_client, "forbidden_numbers", lambda r: {7.0})
    monkeypatch.setattr(ai_client, "held_symbols", lambda r: {"VWCE.DE"})
    client = _client(repo, FakeAnthropic())
    with pytest.raises(PrivacyViolation):
        client.complete(AiRequest(tier=2, job_type="t", system="s", prompt="VWCE.DE 7"), 100)
    client.complete(AiRequest(tier=2, job_type="t", system="s", prompt="margin 7 pts"), 100)


def test_r4_estimate_with_unpriced_model_uses_worst_case(repo):
    client = _client(repo, FakeAnthropic(), ai_model_default="some-unpriced-model")
    cost = client.estimate_cost(_req(max_output_tokens=100), 1000)
    assert cost == pytest.approx(ai_budget.worst_case_cost_usd(1000, 100)) and cost > 0


def test_r8_privacy_sets_built_once_per_client(repo, monkeypatch):
    calls = []
    monkeypatch.setattr(ai_client, "forbidden_numbers", lambda r: calls.append("f") or set())
    monkeypatch.setattr(ai_client, "held_symbols", lambda r: calls.append("h") or set())
    client = _client(repo, FakeAnthropic())
    client.complete(_req(), 100)
    client.complete(_req(), 100)
    assert calls == ["f", "h"]
