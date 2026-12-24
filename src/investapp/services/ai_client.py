"""AI client for Anthropic and OpenAI-compatible local models.

Every call passes the same gate: configured -> privacy check (cloud only) -> budget reservation
-> call -> settle real usage. The `anthropic` SDK is optional (the `ai` extra) and imported
lazily, so the core app never needs it.

Batches (Anthropic only, half price): `submit_batch` privacy-checks every request, reserves the
summed estimate under one reservation and records the batch in `ai_batches`; `collect_batch`
settles real usage once the batch has ended. The reservation lives in this process only, so
`restore_batch_reservations` re-creates it for open batches after a restart."""
import importlib.util
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx

from investapp.models import AiRequest, AiResult, AiUsage
from investapp.services.ai_budget import AiBudget, UnknownModelPrice, cost_usd, worst_case_cost_usd
from investapp.services.ai_prices import ModelPrice, PriceBook
from investapp.services.ai_privacy import check_cloud_request, forbidden_numbers, held_symbols
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_LOCAL_TIMEOUT_S = 120.0
# The API ends every batch within 24 h; past this age an open batch is given up and its
# reservation released.
BATCH_MAX_AGE = timedelta(hours=26)
_WEB_SEARCH_USD = 0.01  # per search, on top of tokens
_SEARCH_TOKENS = 8000  # rough size of one search's results, for the estimate


@dataclass
class ChatCall:
    id: str
    name: str
    args: dict


@dataclass
class ChatTurn:
    """One reply in a conversation. `message` goes back into the history unchanged."""
    message: dict
    text: str
    stop: str  # done | tools | paused | cut_off
    cost_usd: float
    context_tokens: int
    calls: list[ChatCall] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    searched: bool = False


class AiNotConfigured(Exception):
    pass


class AiRefusal(Exception):
    pass


class SchemaMismatch(ValueError):
    """The reply did not fit the functions' format, so none of its calls may run. It is billed;
    asking again can work."""

    def __init__(self, cost: float) -> None:
        super().__init__("the reply did not match the functions' format")
        self.cost_usd = cost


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
        self._prices: dict[str, ModelPrice] | None = None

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
        return self._cost(self.model_for(req), input_tokens, req.max_output_tokens, batch=batch)

    def _cost(self, model: str, input_tokens: int, output_tokens: int, cache_read: int = 0,
              cache_write: int = 0, batch: bool = False) -> float:
        """At the model's price, or at the highest known one when it has none, so that the cap errs
        on the safe side both when money is held and when real use is recorded."""
        if self._prices is None:
            self._prices = PriceBook(self._repo).prices()
        tokens = (input_tokens, output_tokens, cache_read, cache_write, batch)
        try:
            return cost_usd(model, *tokens, prices=self._prices)
        except UnknownModelPrice:
            return worst_case_cost_usd(*tokens, prices=self._prices)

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

    # --- Conversations -----------------------------------------------------------------------

    def converse(self, req: AiRequest, system: str, messages: list[dict], tools: list[dict], *,
                 context_tokens: int = 0, max_searches: int = 0) -> ChatTurn:
        """One step of a conversation with functions. `messages` is the whole history in the
        provider's own format. `req` carries the settings and, as its text, what no earlier step has
        sent and the privacy check must see. The caller runs the functions and appends `tool_results`."""
        if not self.is_configured():
            raise AiNotConfigured("AI is not configured: choose a provider and fill in its settings")
        local = self._provider() == "local"
        self.check_privacy(req)
        tokens = (_default_input_estimate(req) + context_tokens + len(json.dumps(tools)) // 3
                  + max_searches * _SEARCH_TOKENS)
        estimate = 0.0 if local else self.estimate_cost(req, tokens) + max_searches * _WEB_SEARCH_USD
        reservation = self._budget.reserve(req.tier, estimate)
        try:
            raw = (self._send_local_chat if local else self._send_anthropic_chat)(req, system, messages, tools)
        except BaseException:
            self._budget.release(reservation)
            raise
        try:
            if local:
                result, usage = self._parse_local(raw, req)
                turn = _local_turn(raw, result)
            else:
                result, usage = self._parse_anthropic(raw, req.tier, req.job_type, self.model_for(req))
                turn = _anthropic_turn(raw, result, usage)
        except BaseException:
            self._budget.settle(reservation, self._estimated_usage(
                req, "local" if local else "anthropic", tokens, estimate))
            raise
        self._budget.settle(reservation, usage)
        if result.stop_reason == "refusal":
            raise AiRefusal(f"{result.model} refused the request")
        if result.stop_reason == "schema_enforcement_failed":
            raise SchemaMismatch(result.cost_usd)
        return turn

    def tool_results(self, results: list[tuple[ChatCall, str]]) -> list[dict]:
        """The messages that answer a step's calls, in the provider's format."""
        if self._provider() == "local":
            return [{"role": "tool", "tool_call_id": c.id, "content": text} for c, text in results]
        return [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": c.id, "content": text} for c, text in results]}]

    def _send_anthropic_chat(self, req: AiRequest, system: str, messages: list[dict], tools: list[dict]) -> Any:
        params = self._anthropic_params(req) | {"system": system, "messages": messages}
        return self._anthropic().beta.messages.create(
            **params, tools=tools, cache_control={"type": "ephemeral"},
            betas=[_FALLBACK_BETA], fallbacks="default")

    def _send_local_chat(self, req: AiRequest, system: str, messages: list[dict], tools: list[dict]) -> dict:
        return self._post_local({
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": req.max_output_tokens,
            "tools": [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
                for t in tools],
        })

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
        in_tok, out_tok, cache_read, cache_write = _tokens(raw)
        cost = self._cost(served, in_tok, out_tok, cache_read, cache_write, batch=batch)
        # The totals leave out models that declined before another one answered. What they wrote is
        # billed, and what they only read sometimes is: count both.
        attempts = getattr(raw, "iterations", None) or []
        if any(getattr(a, "type", "") == "fallback_message" for a in attempts):
            for a in attempts:
                if a.type == "message" and getattr(a, "model", None) not in (None, served):
                    cost += self._cost(a.model, *_tokens(a), batch=batch)
        searches = getattr(getattr(raw, "server_tool_use", None), "web_search_requests", 0) or 0
        cost += searches * _WEB_SEARCH_USD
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
        return self._post_local({
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.prompt},
            ],
            "max_tokens": req.max_output_tokens,
        })

    def _post_local(self, body: dict) -> dict:
        base = self._settings.get("ai_local_base_url").rstrip("/")
        body = {"model": self._settings.get("ai_local_model"), **body}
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


def _tokens(usage: Any) -> tuple[int, int, int, int]:
    """(input, output, cache read, cache write)"""
    return tuple(int(getattr(usage, name, 0) or 0) for name in (  # type: ignore[return-value]
        "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def _anthropic_turn(raw: Any, result: AiResult, usage: AiUsage) -> ChatTurn:
    content = list(raw.content or [])
    # After a mid-reply switch of model, the API wants the first model's unfinished work left out.
    switch = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
    if switch >= 0:
        answered = {getattr(b, "tool_use_id", None) for b in content}
        content = [b for i, b in enumerate(content) if i >= switch or not (
            b.type in ("thinking", "redacted_thinking", "tool_use")
            or (b.type == "server_tool_use" and b.id not in answered))]
    sources: dict[str, dict] = {}
    pages: dict[str, str] = {}
    searched = False
    for block in content:
        if block.type == "web_search_tool_result":
            searched = True
            if isinstance(block.content, list):  # an error is a single object
                pages |= {r.url: getattr(r, "page_age", None) or "" for r in block.content}
        for cited in getattr(block, "citations", None) or []:
            url = getattr(cited, "url", None) or ""
            if url.startswith("https://"):
                sources.setdefault(url, {"url": url, "title": cited.title or url, "date": ""})
    for url, source in sources.items():
        source["date"] = pages.get(url, "")
    wants_tools = result.stop_reason == "tool_use"
    return ChatTurn(
        message={"role": "assistant", "content": content}, text=result.text, cost_usd=result.cost_usd,
        stop={"tool_use": "tools", "pause_turn": "paused", "max_tokens": "cut_off"}.get(result.stop_reason, "done"),
        context_tokens=(usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens + usage.output_tokens),
        calls=[ChatCall(b.id, b.name, dict(b.input)) for b in content if b.type == "tool_use"] if wants_tools else [],
        sources=list(sources.values()), searched=searched)


def _local_turn(raw: dict, result: AiResult) -> ChatTurn:
    message = raw["choices"][0]["message"]
    calls = []
    for c in message.get("tool_calls") or []:
        try:
            args = json.loads(c["function"].get("arguments") or "{}")
        except ValueError:
            args = {}
        calls.append(ChatCall(c["id"], c["function"]["name"], args if isinstance(args, dict) else {}))
    kept = {"role": "assistant", "content": message.get("content") or ""}
    if calls:
        kept["tool_calls"] = message["tool_calls"]
    return ChatTurn(message=kept, text=result.text, cost_usd=0.0, calls=calls,
                    stop="tools" if calls else "cut_off" if result.stop_reason == "length" else "done",
                    context_tokens=result.input_tokens + result.output_tokens)
