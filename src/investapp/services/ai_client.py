"""AI client for Anthropic and OpenAI-compatible local models.

Every call passes the same gate: configured -> privacy check (cloud only) -> budget reservation
-> call -> settle real usage. The `anthropic` SDK is optional (the `ai` extra) and imported
lazily, so the core app never needs it."""
import importlib.util
from collections.abc import Callable
from typing import Any

import httpx

from investapp.models import AiRequest, AiResult, AiUsage
from investapp.services.ai_budget import AiBudget, UnknownModelPrice, cost_usd, worst_case_cost_usd
from investapp.services.ai_privacy import check_cloud_request, forbidden_numbers, held_symbols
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


def _default_input_estimate(req: AiRequest) -> int:
    """Rough token count (~3 chars per token, plus headroom) for callers with no better figure."""
    return (len(req.system) + len(req.prompt)) // 3 + 200


class AiClient:
    """One client per run or request: the privacy backstop's inputs (held amounts and symbols,
    a full portfolio summary with FX) are built on first use and kept for the client's lifetime.
    A run is short enough that the portfolio does not move under it; do not keep a client
    across runs."""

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
        self._privacy_sets: tuple[set[float], set[str]] | None = None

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

    def model_for(self, req: AiRequest) -> str:
        key = "ai_model_thorough" if req.model_role == "thorough" else "ai_model_default"
        return self._settings.get(key)

    def estimate_cost(self, req: AiRequest, input_tokens: int | None = None) -> float:
        """Conservative: assumes the full max_output_tokens is produced."""
        if self._provider() == "local":
            return 0.0
        if input_tokens is None:
            input_tokens = _default_input_estimate(req)
        try:
            return cost_usd(self.model_for(req), input_tokens, req.max_output_tokens)
        except UnknownModelPrice:
            # A model the price table does not know yet: estimate at the highest known price,
            # the same safe side complete() takes when settling usage on such a model.
            return worst_case_cost_usd(input_tokens, req.max_output_tokens)

    def complete(self, req: AiRequest, input_tokens_estimate: int | None = None) -> AiResult:
        configured = self.is_configured()  # once: it reads several settings and probes the import
        provider = self._provider()
        if not configured:
            if provider == "anthropic" and self._settings.get("anthropic_api_key"):
                raise AiNotConfigured("Install the AI extra: pip install -e .[ai]")
            raise AiNotConfigured("AI is not configured: choose a provider and fill in its settings")
        if provider != "local":
            share = self._settings.get_bool("ai_share_portfolio_weights")
            if self._privacy_sets is None:
                self._privacy_sets = (forbidden_numbers(self._repo), held_symbols(self._repo))
            check_cloud_request(req, share, *self._privacy_sets)

        if input_tokens_estimate is None:
            input_tokens_estimate = _default_input_estimate(req)
        estimate = self.estimate_cost(req, input_tokens_estimate)
        reservation = self._budget.reserve(req.tier, estimate)
        # Only the network call may release the reservation: once a reply exists, money was spent.
        try:
            raw = self._send_local(req) if provider == "local" else self._send_anthropic(req)
        except BaseException:
            self._budget.release(reservation)  # the call failed: nothing was spent
            raise
        try:
            parse = self._parse_local if provider == "local" else self._parse_anthropic
            result, usage = parse(raw, req)
        except BaseException:
            # The provider answered (and billed) but the reply is unreadable: keep the estimate
            # on the ledger rather than lose the spend.
            self._budget.settle(reservation, self._estimated_usage(req, provider, input_tokens_estimate, estimate))
            raise
        # If settle() fails it keeps the reservation on purpose, so it must not be released here.
        self._budget.settle(reservation, usage)
        if result.stop_reason == "refusal":
            raise AiRefusal(f"{result.model} refused the request")
        return result

    def _estimated_usage(self, req: AiRequest, provider: str, input_tokens: int, cost: float) -> AiUsage:
        model = self._settings.get("ai_local_model") if provider == "local" else self.model_for(req)
        return AiUsage(
            tier=req.tier, job_type=req.job_type, provider=provider, model=model,
            input_tokens=input_tokens, output_tokens=req.max_output_tokens, cost_usd=cost,
        )

    def _send_anthropic(self, req: AiRequest) -> Any:
        client = (self._factory or _default_anthropic_factory)(self._settings.get("anthropic_api_key"))
        return client.beta.messages.create(
            model=self.model_for(req),
            max_tokens=req.max_output_tokens,
            system=req.system,
            messages=[{"role": "user", "content": req.prompt}],
            output_config={"effort": req.effort},
            betas=[_FALLBACK_BETA],
            fallbacks="default",
        )

    def _parse_anthropic(self, response: Any, req: AiRequest) -> tuple[AiResult, AiUsage]:
        # A server-side fallback may have served a different model than the one requested.
        served = getattr(response, "model", None) or self.model_for(req)
        raw = response.usage
        in_tok = int(getattr(raw, "input_tokens", 0) or 0)
        out_tok = int(getattr(raw, "output_tokens", 0) or 0)
        cache_read = int(getattr(raw, "cache_read_input_tokens", 0) or 0)
        cache_write = int(getattr(raw, "cache_creation_input_tokens", 0) or 0)
        try:
            cost = cost_usd(served, in_tok, out_tok, cache_read, cache_write)
        except UnknownModelPrice:
            # Usage was incurred on a model we cannot price: keep the served label so the ledger
            # is honest, and charge the highest known price so the cap errs on the safe side.
            cost = worst_case_cost_usd(in_tok, out_tok, cache_read, cache_write)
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

    def _send_local(self, req: AiRequest) -> dict:
        base = self._settings.get("ai_local_base_url").rstrip("/")
        body = {
            "model": self._settings.get("ai_local_model"),
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.prompt},
            ],
            "max_tokens": req.max_output_tokens,
        }
        with httpx.Client(transport=self._transport, timeout=_LOCAL_TIMEOUT_S) as http:
            resp = http.post(f"{base}/chat/completions", json=body)
            resp.raise_for_status()
            return resp.json()

    def _parse_local(self, data: dict, req: AiRequest) -> tuple[AiResult, AiUsage]:
        model = self._settings.get("ai_local_model")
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
