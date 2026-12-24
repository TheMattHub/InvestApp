"""Persona analysts: three investing styles, each one LLM call per changed filing.

Prompt structure (style checklists, signal/confidence/reasoning schema) is adapted from
ai-hedge-fund (https://github.com/virattt/ai-hedge-fund), MIT License, (c) 2024 virat singh.
See THIRD_PARTY_NOTICES.md. Personas are described by style; no real person is named.

Cache: a view is reused while the filing-derived data is unchanged (`snapshot_filings_hash`), so
price-driven metrics (P/E, market cap) moving does not trigger a paid call.
"""
import hashlib
import json
import logging

from investapp.models import AiRequest, AiResult, AnalystView, FundamentalsSnapshot
from investapp.services.ai_budget import BudgetExceeded
from investapp.services.ai_client import AiNotConfigured, AiRefusal
from investapp.services.ai_payload import render, snapshot_view
from investapp.services.ai_privacy import PrivacyViolation
from investapp.services.analysis.base import AnalysisContext, Analyst
from investapp.services.analysis.blend import price_info_for

logger = logging.getLogger(__name__)

# Metrics that come from filings; the price-derived ones (pe_trailing, market_cap, ...) are left out.
_FILINGS_METRICS = (
    "roe", "gross_margin", "operating_margin", "profit_margin", "debt_to_equity",
    "current_ratio", "revenue_growth", "earnings_growth", "free_cash_flow",
)

_REPLY_FORMAT = (
    "Reply with JSON only, no other text: "
    '{"signal": "bullish"|"bearish"|"neutral", "confidence": <0-100>, '
    '"reasoning": "<2-4 sentences>"}. '
    "Use only the figures provided. If data is missing, say so and lower your confidence. "
    "This is an opinion for a personal investor, not advice."
)

_QUALITY = (
    "You are a long-term quality-compounder analyst. You look for durable competitive advantages, "
    "consistently high return on equity, strong and stable margins, modest debt, reliable free "
    "cash flow and steady growth, and you will pay a fair price for a wonderful business but not "
    "an excessive one. Judge the multi-year trend in the annual figures, not a single quarter. "
)
_DEEP_VALUE = (
    "You are a deep-value analyst focused on margin of safety. You favour companies with a "
    "strong balance sheet (low debt, current ratio above 1.5), positive and stable earnings, and "
    "a price well below what earnings and cash flow support. You are sceptical of growth stories "
    "and of anything with weak or negative free cash flow. "
)
_GARP = (
    "You are a growth-at-a-reasonable-price analyst. You look for companies whose revenue and "
    "earnings growth is strong and sustained, whose growth is not already priced in (growth "
    "relative to valuation), and whose debt is manageable. You avoid fads and businesses whose "
    "growth is slowing while the valuation stays high. "
)

_MAX_TOKENS = 1600  # the reply takes about 300; current models always think, and that counts too


class PersonaAnalyst(Analyst):
    prompt_version = "v1"

    def __init__(self, name: str, horizon_days: int, style: str) -> None:
        self.name = name
        self.horizon_days = horizon_days
        self.system = style + _REPLY_FORMAT

    def _view(self, symbol, context, *, gaps=(), conviction=None, thesis="", model=None,
              cost=0.0, key=None) -> AnalystView:
        return AnalystView(
            analyst=self.name, symbol=symbol, as_of=context.as_of, conviction=conviction,
            abstained=conviction is None, thesis=thesis, horizon_days=self.horizon_days,
            data_gaps=list(gaps), model=model, cost_usd=cost, cache_key=key)

    def build_request(self, snapshot: FundamentalsSnapshot) -> AiRequest:
        return AiRequest(
            tier=2, job_type=f"persona:{self.name}", system=self.system,
            prompt=snapshot_prompt(snapshot), max_output_tokens=_MAX_TOKENS, effort="low")

    def key_for(self, client, symbol: str, snapshot: FundamentalsSnapshot, req: AiRequest) -> str:
        # The model is part of the key so switching model re-asks.
        return cache_key(self, client.model_for(req), symbol, snapshot)

    def cached_view(self, symbol: str, context: AnalysisContext, key: str) -> AnalystView | None:
        """The view logged under `key`, served at no cost, or None when there is none."""
        hit = context.repo.latest_decision_by_cache_key(key)
        if hit is None:
            return None
        return AnalystView(
            analyst=self.name, symbol=symbol, as_of=context.as_of,
            conviction=hit["conviction"], abstained=hit["conviction"] is None,
            thesis=hit["thesis"], horizon_days=hit["horizon_days"] or self.horizon_days,
            data_gaps=hit["data_gaps"], model=hit["model"], cost_usd=0.0, cache_key=key)

    def analyse(
        self, symbol: str, snapshot: FundamentalsSnapshot, context: AnalysisContext
    ) -> AnalystView:
        if snapshot.kind != "stock":
            return self._view(symbol, context, gaps=["not_a_stock"])
        if context.client is None:
            raise AiNotConfigured("AI is not configured")

        req = self.build_request(snapshot)
        key = self.key_for(context.client, symbol, snapshot, req)
        hit = self.cached_view(symbol, context, key)
        if hit is not None:
            return hit
        try:
            outcome: AiResult | Exception = context.client.complete(
                req, input_tokens_estimate=input_estimate(req))
        except Exception as exc:
            outcome = exc
        return self.view_from_outcome(symbol, context, key, outcome)

    def view_from_outcome(
        self, symbol: str, context: AnalysisContext, key: str, outcome: AiResult | Exception
    ) -> AnalystView:
        """Turn a reply, or the error in its place, into a view and (when readable) a decision
        row. Synchronous calls and collected batch items both come through here, so parsing
        and abstain rules are the same for both. Budget and configuration errors stop the run."""
        if isinstance(outcome, (BudgetExceeded, AiNotConfigured)):
            raise outcome
        if isinstance(outcome, AiRefusal):
            return self._view(symbol, context, gaps=["ai_refused"])
        if isinstance(outcome, PrivacyViolation):
            return self._view(symbol, context, gaps=["privacy_block"])
        if isinstance(outcome, Exception):
            logger.error("persona %s failed for %s", self.name, symbol, exc_info=outcome)
            return self._view(symbol, context, gaps=["ai_error"])
        result = outcome

        parsed = _parse_reply(result.text)
        if parsed is None:  # no row: the next run retries
            return self._view(symbol, context, gaps=["unparseable_reply"], model=result.model,
                              cost=result.cost_usd)
        conviction, thesis = parsed

        repo = context.repo
        entry = repo.get_catalog_entry(symbol) or {}
        info = price_info_for(repo, symbol, json.loads(entry.get("regions_json") or "[]"))
        repo.insert_ai_decision({
            "symbol": symbol, "source": self.name, "conviction": conviction,
            "horizon_days": self.horizon_days, "thesis": thesis,
            "price_at_decision": info["price"], "price_currency": info["currency"],
            "benchmark": info["benchmark"], "benchmark_price": info["benchmark_price"],
            "model": result.model, "prompt_version": self.prompt_version, "cache_key": key,
            "cost_usd": result.cost_usd,
        })
        return self._view(symbol, context, conviction=conviction, thesis=thesis,
                          model=result.model, cost=result.cost_usd, key=key)


def _parse_reply(text: str) -> tuple[float, str] | None:
    """(conviction, reasoning) from the JSON reply, or None when it cannot be read."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
        signal = data["signal"]
        confidence = float(data["confidence"])
    except (ValueError, KeyError, TypeError):
        return None
    sign = {"bullish": 1.0, "bearish": -1.0, "neutral": 0.0}.get(signal)
    if sign is None or confidence != confidence:  # unknown signal, or NaN
        return None
    confidence = min(max(confidence, 0.0), 100.0)
    return sign * confidence / 100, str(data.get("reasoning", ""))


def input_estimate(req: AiRequest) -> int:
    return len(req.prompt) // 3 + 800


def snapshot_prompt(snapshot: FundamentalsSnapshot) -> str:
    return render(snapshot_view(snapshot))


def snapshot_filings_hash(snapshot: FundamentalsSnapshot) -> str:
    """Hash of filing-derived data only, so price moves do not invalidate cached views."""
    payload = {
        "annual": [p.model_dump() for p in snapshot.annual],
        "quarterly": [p.model_dump() for p in snapshot.quarterly],
        "sector": snapshot.sector,
        "industry": snapshot.industry,
        "metrics": {k: snapshot.metrics.get(k) for k in _FILINGS_METRICS},
    }
    return hashlib.sha256(render(payload).encode()).hexdigest()


def cache_key(analyst: Analyst, model: str, symbol: str, snapshot: FundamentalsSnapshot) -> str:
    # The symbol is part of the key: two symbols with identical filings must not share a cached
    # row, because the row (and its decision-log entry) belongs to one symbol.
    raw = (f"{analyst.name}|{analyst.prompt_version}|{model}|{symbol.upper()}|"
           f"{snapshot_filings_hash(snapshot)}")
    return hashlib.sha256(raw.encode()).hexdigest()


QUALITY = PersonaAnalyst("quality_compounder", 252, _QUALITY)
DEEP_VALUE = PersonaAnalyst("deep_value", 252, _DEEP_VALUE)
GARP = PersonaAnalyst("garp", 126, _GARP)
