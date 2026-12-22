"""AI client for Anthropic and OpenAI-compatible local models.

Every call passes the same gate: configured -> privacy check (cloud only) -> budget reservation
-> call -> settle real usage. The `anthropic` SDK is optional (the `ai` extra) and imported
lazily, so the core app never needs it.

Batches (Anthropic only, half price): `submit_batch` privacy-checks every request, reserves the
summed estimate under one reservation and records the batch in `ai_batches`; `collect_batch`
settles real usage once the batch has ended. The reservation lives in this process only, so
`restore_batch_reservations` re-creates it for open batches after a restart."""
import importlib.util
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx

from investapp.models import AiRequest, AiResult, AiUsage
from investapp.services.ai_budget import AiBudget, UnknownModelPrice, cost_usd, worst_case_cost_usd
from investapp.services.ai_privacy import check_cloud_request, forbidden_numbers, held_symbols
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_LOCAL_TIMEOUT_S = 120.0
# The API ends every batch within 24 h; past this age an open batch is given up and its
# reservation released.
BATCH_MAX_AGE = timedelta(hours=26)


class AiNotConfigured(Exception):
    pass


class AiRefusal(Exception):
    pass


class AiBatchItemError(Exception):
    """A batch item with no reply (errored, canceled or expired). Such items are not billed."""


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

    def supports_batch(self) -> bool:
        """Only the Anthropic provider has a batch API; callers fall back to complete()."""
        return self._provider() == "anthropic" and self.is_configured()

    def can_collect_batches(self) -> bool:
        """Open batches are collected with the stored Anthropic key whatever the current provider:
        they were billed when submitted, even if the user has since switched to a local model."""
        return bool(self._settings.get("anthropic_api_key"))

    def model_for(self, req: AiRequest) -> str:
        key = "ai_model_thorough" if req.model_role == "thorough" else "ai_model_default"
        return self._settings.get(key)

    def estimate_cost(self, req: AiRequest, input_tokens: int | None = None,
                      batch: bool = False) -> float:
        """Conservative: assumes the full max_output_tokens is produced."""
        if self._provider() == "local":
            return 0.0
        if input_tokens is None:
            input_tokens = _default_input_estimate(req)
        try:
            return cost_usd(self.model_for(req), input_tokens, req.max_output_tokens, batch=batch)
        except UnknownModelPrice:
            # A model the price table does not know yet: estimate at the highest known price,
            # the same safe side complete() takes when settling usage on such a model.
            return worst_case_cost_usd(input_tokens, req.max_output_tokens, batch=batch)

    def check_privacy(self, req: AiRequest) -> None:
        """Raise PrivacyViolation when a cloud request would leak the user's figures."""
        if self._provider() == "local":
            return
        share = self._settings.get_bool("ai_share_portfolio_weights")
        if self._privacy_sets is None:
            self._privacy_sets = (forbidden_numbers(self._repo), held_symbols(self._repo))
        check_cloud_request(req, share, *self._privacy_sets)

    def hold(self, tier: int, amount_usd: float) -> str:
        """Reserve the cost of a run of several calls up front. Pass the id to each complete()
        and to release_hold() when the run ends. Raises BudgetExceeded."""
        return self._budget.reserve(tier, amount_usd)

    def release_hold(self, hold: str) -> None:
        self._budget.release(hold)

    def complete(self, req: AiRequest, input_tokens_estimate: int | None = None,
                 hold: str | None = None) -> AiResult:
        configured = self.is_configured()  # once: it reads several settings and probes the import
        provider = self._provider()
        if not configured:
            if provider == "anthropic" and self._settings.get("anthropic_api_key"):
                raise AiNotConfigured("Install the AI extra: pip install -e .[ai]")
            raise AiNotConfigured("AI is not configured: choose a provider and fill in its settings")
        self.check_privacy(req)

        if input_tokens_estimate is None:
            input_tokens_estimate = _default_input_estimate(req)
        estimate = self.estimate_cost(req, input_tokens_estimate)
        reservation = self._budget.reserve(req.tier, estimate, hold)
        # Only the network call may release the reservation: once a reply exists, money was spent.
        try:
            raw = self._send_local(req) if provider == "local" else self._send_anthropic(req)
        except BaseException:
            self._budget.release(reservation)  # the call failed: nothing was spent
            raise
        try:
            if provider == "local":
                result, usage = self._parse_local(raw, req)
            else:
                result, usage = self._parse_anthropic(raw, req.tier, req.job_type, self.model_for(req))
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

    # --- Batches -----------------------------------------------------------------------------

    def submit_batch(
        self,
        reqs: dict[str, AiRequest],
        *,
        kind: str,
        meta: dict[str, dict] | None = None,
        context: dict | None = None,
        input_tokens: dict[str, int] | None = None,
    ) -> str:
        """Submit `reqs` (custom_id -> request, one tier) as one Anthropic message batch and
        return its id. Every request is privacy-checked first; the summed half-price estimate is
        reserved before submitting. `meta[custom_id]` and `context` are stored in the batch's
        payload for the collector."""
        if not reqs:
            raise ValueError("An empty batch cannot be submitted")
        if not self.supports_batch():
            raise AiNotConfigured("The batch API needs the Anthropic provider, configured")
        tiers = {r.tier for r in reqs.values()}
        if len(tiers) != 1:
            raise ValueError("A batch holds requests of one tier only (one reservation)")
        for req in reqs.values():  # all of them before any spend
            self.check_privacy(req)

        items: dict[str, dict] = {}
        for cid, req in reqs.items():
            n = (input_tokens or {}).get(cid) or _default_input_estimate(req)
            items[cid] = {**(meta or {}).get(cid, {}), "job_type": req.job_type,
                          "model": self.model_for(req), "input_tokens": n,
                          "max_output_tokens": req.max_output_tokens,
                          "estimate_usd": self.estimate_cost(req, n, batch=True)}
        tier = tiers.pop()
        estimate = sum(i["estimate_usd"] for i in items.values())
        reservation = self._budget.reserve(tier, estimate)
        try:
            batch = self._anthropic().messages.batches.create(requests=[
                {"custom_id": cid, "params": self._anthropic_params(req)}
                for cid, req in reqs.items()])
        except BaseException:
            self._budget.release(reservation)  # nothing was submitted
            raise
        try:
            self._repo.insert_ai_batch(batch.id, kind, tier, reservation, estimate,
                                       {**(context or {}), "items": items})
        except BaseException:
            # The batch is live and will be billed: keep the reservation for this process.
            logger.error("batch %s submitted but not recorded; its results will not be collected",
                         batch.id)
            raise
        return batch.id

    def collect_batch(self, batch_id: str) -> list[tuple[str, AiResult | Exception]] | None:
        """None while the batch is processing. Once ended: settle real usage at batch prices,
        close the batch, and return (custom_id, result or error) per item. Results arrive in
        any order: callers key them by custom_id."""
        row = self._repo.get_ai_batch(batch_id)
        if row is None or row["status"] != "submitted":
            raise ValueError(f"No open batch {batch_id!r}")
        client = self._anthropic()
        if client.messages.batches.retrieve(batch_id).processing_status != "ended":
            return None
        items = row["payload"].get("items", {})
        out: list[tuple[str, AiResult | Exception]] = []
        usages: list[AiUsage] = []
        for entry in client.messages.batches.results(batch_id):
            cid, outcome = entry.custom_id, entry.result
            item = items.get(cid, {})
            job_type = item.get("job_type", row["kind"])
            model = item.get("model", self._settings.get("ai_model_default"))
            if outcome.type != "succeeded":
                out.append((cid, AiBatchItemError(f"batch item {outcome.type}")))
                continue
            try:
                result, usage = self._parse_anthropic(outcome.message, row["tier"], job_type,
                                                      model, batch=True)
            except Exception as exc:
                # Billed but unreadable: keep the item's estimate on the ledger (as complete()).
                usages.append(AiUsage(
                    tier=row["tier"], job_type=job_type, provider="anthropic", model=model,
                    input_tokens=item.get("input_tokens", 0),
                    output_tokens=item.get("max_output_tokens", 0), batch=True,
                    cost_usd=item.get("estimate_usd", 0.0)))
                out.append((cid, exc))
                continue
            usages.append(usage)
            refused = result.stop_reason == "refusal"
            out.append((cid, AiRefusal(f"{result.model} refused the request") if refused else result))
        self._budget.close_batch(row["reservation_id"], batch_id, "ended", usages)
        return out

    def expire_batch(self, batch_id: str) -> None:
        """Give up on an open batch: mark it expired and release its reservation. Its replies
        may have been billed, so each item's estimate is recorded as usage (the same fail-safe
        as an unreadable reply), in the transaction that closes the row."""
        row = self._repo.get_ai_batch(batch_id)
        if row is not None and row["status"] == "submitted":
            usages = [AiUsage(
                tier=row["tier"], job_type=item.get("job_type", row["kind"]), provider="anthropic",
                model=item.get("model", self._settings.get("ai_model_default")),
                input_tokens=item.get("input_tokens", 0),
                output_tokens=item.get("max_output_tokens", 0), batch=True,
                cost_usd=item.get("estimate_usd", 0.0))
                for item in row["payload"].get("items", {}).values()]
            self._budget.close_batch(row["reservation_id"], batch_id, "expired", usages)

    def restore_batch_reservations(self) -> list[dict]:
        """Re-create the reservation of every open batch (lost on restart); returns those rows."""
        rows = self._repo.open_ai_batches()
        for row in rows:
            self._budget.restore(row["reservation_id"], row["tier"], row["estimate_usd"])
        return rows

    # --- Anthropic transport ------------------------------------------------------------------

    def _anthropic(self) -> Any:
        return (self._factory or _default_anthropic_factory)(self._settings.get("anthropic_api_key"))

    def _anthropic_params(self, req: AiRequest) -> dict:
        return {
            "model": self.model_for(req),
            "max_tokens": req.max_output_tokens,
            "system": req.system,
            "messages": [{"role": "user", "content": req.prompt}],
            "output_config": {"effort": req.effort},
        }

    def _send_anthropic(self, req: AiRequest) -> Any:
        # Synchronous calls add the server-side fallback beta; batches go without it.
        return self._anthropic().beta.messages.create(
            **self._anthropic_params(req), betas=[_FALLBACK_BETA], fallbacks="default")

    def _parse_anthropic(self, response: Any, tier: int, job_type: str, requested_model: str,
                         batch: bool = False) -> tuple[AiResult, AiUsage]:
        # A server-side fallback may have served a different model than the one requested.
        served = getattr(response, "model", None) or requested_model
        raw = response.usage
        in_tok = int(getattr(raw, "input_tokens", 0) or 0)
        out_tok = int(getattr(raw, "output_tokens", 0) or 0)
        cache_read = int(getattr(raw, "cache_read_input_tokens", 0) or 0)
        cache_write = int(getattr(raw, "cache_creation_input_tokens", 0) or 0)
        try:
            cost = cost_usd(served, in_tok, out_tok, cache_read, cache_write, batch=batch)
        except UnknownModelPrice:
            # Usage was incurred on a model we cannot price: keep the served label so the ledger
            # is honest, and charge the highest known price so the cap errs on the safe side.
            cost = worst_case_cost_usd(in_tok, out_tok, cache_read, cache_write, batch=batch)
        text = "".join(
            getattr(b, "text", "") for b in (response.content or []) if getattr(b, "type", "text") == "text"
        )
        result = AiResult(
            text=text, provider="anthropic", model=served, input_tokens=in_tok,
            output_tokens=out_tok, cost_usd=cost, stop_reason=str(response.stop_reason or ""),
        )
        usage = AiUsage(
            tier=tier, job_type=job_type, provider="anthropic", model=served,
            input_tokens=in_tok, output_tokens=out_tok, cache_read_tokens=cache_read,
            cache_write_tokens=cache_write, batch=batch, cost_usd=cost,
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
