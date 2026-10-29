"""AI client for Anthropic and OpenAI-compatible local models.

Every call passes the same gate: configured -> privacy check (cloud only) -> budget reservation
-> call -> settle real usage. The `anthropic` SDK is optional (the `ai` extra) and imported
lazily, so the core app never needs it."""
import importlib.util
from collections.abc import Callable
from typing import Any

import httpx

from investapp.models import AiRequest, AiResult, AiUsage
from investapp.services.ai_budget import AiBudget, UnknownModelPrice, cost_usd
from investapp.services.ai_privacy import check_cloud_request, forbidden_numbers
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_LOCAL_TIMEOUT_S = 120.0


class AiNotConfigured(Exception):
    pass


class AiRefusal(Exception):
    pass


def _default_anthropic_factory(api_key: str) -> Any:
    import anthropic  # lazy: only installed with the `ai` extra

    return anthropic.Anthropic(api_key=api_key)


def _anthropic_importable() -> bool:
    return importlib.util.find_spec("anthropic") is not None


class AiClient:
    def __init__(
        self,
        repo: AppRepository,
        settings: AppSettingsService,
        budget: AiBudget,
        anthropic_factory: Callable[[str], Any] | None = None,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._budget = budget
        self._factory = anthropic_factory
        self._transport = http_transport

    def _provider(self) -> str:
        return self._settings.get("ai_provider")

    def is_configured(self) -> bool:
        provider = self._provider()
        if provider == "anthropic":
            if not self._settings.get("anthropic_api_key"):
                return False
            return self._factory is not None or _anthropic_importable()
        if provider == "local":
            return bool(self._settings.get("ai_local_base_url") and self._settings.get("ai_local_model"))
        return False

    def _model_for(self, req: AiRequest) -> str:
        key = "ai_model_thorough" if req.model_role == "thorough" else "ai_model_default"
        return self._settings.get(key)

    def estimate_cost(self, req: AiRequest, input_tokens: int) -> float:
        """Conservative: assumes the full max_output_tokens is produced."""
        if self._provider() == "local":
            return 0.0
        return cost_usd(self._model_for(req), input_tokens, req.max_output_tokens)

    def complete(self, req: AiRequest, input_tokens_estimate: int) -> AiResult:
        if (
            not self.is_configured()
            and self._provider() == "anthropic"
            and self._settings.get("anthropic_api_key")
        ):
            raise AiNotConfigured("Install the AI extra: pip install -e .[ai]")
        if not self.is_configured():
            raise AiNotConfigured("AI is not configured: choose a provider and fill in its settings")
        provider = self._provider()
        if provider != "local":
            share = self._settings.get("ai_share_portfolio_weights") == "1"
            check_cloud_request(req, share, forbidden_numbers(self._repo))

        reservation = self._budget.reserve(req.tier, self.estimate_cost(req, input_tokens_estimate))
        try:
            result, usage = self._call_local(req) if provider == "local" else self._call_anthropic(req)
        except BaseException:
            self._budget.release(reservation)  # the call failed: nothing was spent
            raise
        # If settle() fails it keeps the reservation on purpose, so it must not be released here.
        self._budget.settle(reservation, usage)
        if result.stop_reason == "refusal":
            raise AiRefusal(f"{result.model} refused the request")
        return result

    def _call_anthropic(self, req: AiRequest) -> tuple[AiResult, AiUsage]:
        client = (self._factory or _default_anthropic_factory)(self._settings.get("anthropic_api_key"))
        requested = self._model_for(req)
        response = client.beta.messages.create(
            model=requested,
            max_tokens=req.max_output_tokens,
            system=req.system,
            messages=[{"role": "user", "content": req.prompt}],
            output_config={"effort": req.effort},
            betas=[_FALLBACK_BETA],
            fallbacks="default",
        )
        # A server-side fallback may have served a different model than the one requested.
        served = getattr(response, "model", None) or requested
        raw = response.usage
        in_tok = int(getattr(raw, "input_tokens", 0) or 0)
        out_tok = int(getattr(raw, "output_tokens", 0) or 0)
        cache_read = int(getattr(raw, "cache_read_input_tokens", 0) or 0)
        cache_write = int(getattr(raw, "cache_creation_input_tokens", 0) or 0)
        try:
            cost = cost_usd(served, in_tok, out_tok, cache_read, cache_write)
        except UnknownModelPrice:
            # Usage was incurred; price it at the requested model rather than lose it.
            served = requested
            cost = cost_usd(served, in_tok, out_tok, cache_read, cache_write)
        text = "".join(
            getattr(b, "text", "") for b in (response.content or []) if getattr(b, "type", "text") == "text"
        )
        result = AiResult(
            text=text, provider="anthropic", model=served, input_tokens=in_tok,
            output_tokens=out_tok, cost_usd=cost, stop_reason=str(response.stop_reason or ""),
        )
        usage = AiUsage(
            tier=req.tier, job_type=req.job_type, provider="anthropic", model=served,
            input_tokens=in_tok, output_tokens=out_tok, cache_read_tokens=cache_read,
            cache_write_tokens=cache_write, cost_usd=cost,
        )
        return result, usage

    def _call_local(self, req: AiRequest) -> tuple[AiResult, AiUsage]:
        base = self._settings.get("ai_local_base_url").rstrip("/")
        model = self._settings.get("ai_local_model")
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.prompt},
            ],
            "max_tokens": req.max_output_tokens,
        }
        with httpx.Client(transport=self._transport, timeout=_LOCAL_TIMEOUT_S) as http:
            resp = http.post(f"{base}/chat/completions", json=body)
            resp.raise_for_status()
            data = resp.json()
        choice = data["choices"][0]
        raw = data.get("usage") or {}
        in_tok = int(raw.get("prompt_tokens", 0) or 0)
        out_tok = int(raw.get("completion_tokens", 0) or 0)
        result = AiResult(
            text=choice["message"].get("content") or "", provider="local", model=model,
            input_tokens=in_tok, output_tokens=out_tok, cost_usd=0.0,
            stop_reason=str(choice.get("finish_reason") or ""),
        )
        usage = AiUsage(
            tier=req.tier, job_type=req.job_type, provider="local", model=model,
            input_tokens=in_tok, output_tokens=out_tok, cost_usd=0.0,
        )
        return result, usage
