"""Portfolio assessment (spec §13a): one AI call reviews the whole portfolio and proposes caps.

The cloud sees only percentages (weights_view, rendered as "12.5%" so the privacy backstop skips
them), the allow-listed profile and public market context. Amounts are computed here, locally.
Weights, target percentages and the caps clamp all use one base, the current holdings value:
a target becomes money as target × holdings − the area's value, then increases are capped by the
deployable cash and decreases by what the area holds.
"""
from __future__ import annotations

import json
import logging
import math
from datetime import UTC, datetime

from investapp.models import (
    AiRequest,
    AllocationBreakdown,
    PortfolioAssessment,
    PortfolioSummary,
    RebalancingArea,
    RebalancingIdea,
    UserProfile,
)
from investapp.services import market_context
from investapp.services.ai_budget import BudgetExceeded
from investapp.services.ai_client import AiNotConfigured, AiRefusal
from investapp.services.ai_payload import profile_view, render, weights_view
from investapp.services.ai_privacy import PrivacyViolation
from investapp.services.analysis import slot
from investapp.services.analysis.runner import default_client
from investapp.services.app_settings import AppSettingsService
from investapp.services.caps import (
    IGNORED_REGION_TAGS,
    IGNORED_SECTOR_TAGS,
    CapProposal,
    apply_proposals,
    current_caps,
    outer_bounds,
    tag_cap,
)
from investapp.services.portfolio import PortfolioService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)

SHARING_OFF_MESSAGE = (
    "Portfolio assessment needs 'Share portfolio weights' turned on in Settings, or a local model."
)
SLOT_KIND = "assessment"
SCORE_KEYS = ("diversification", "concentration", "currency_balance", "risk_fit", "market_exposure")
# weights_view key per rebalancing dimension
_DIMENSIONS = {"region": "by_region", "sector": "by_sector", "asset_type": "by_asset_type",
               "currency": "by_currency"}

_SYSTEM = """You review a private investor's whole portfolio against their profile and the current
market. You see weights as percentages of current holdings, never amounts. Caps are fractions of
the portfolio: single_stock (one stock), sector_fund (one sector/theme ETF or fund), sector (one
industry sector), region (one region). You may propose caps within the outer bounds given. To cap
one region or sector only, use the key "region:<label>" or "sector:<label>" with a label from the
weights; the generic region/sector outer bound and floor apply to it.
Reply with JSON only, exactly this shape:
{"diagnosis": "<4-8 sentences: diversification, concentration, region/sector/currency balance,
fit with the risk profile, exposure to the current market climate>",
 "scores": {"diversification": 1-5, "concentration": 1-5, "currency_balance": 1-5,
            "risk_fit": 1-5, "market_exposure": 1-5},
 "proposed_caps": [{"cap_key": "single_stock"|"sector_fund"|"sector"|"region"|"region:<label>"|"sector:<label>",
                    "value": <fraction, e.g. 0.07>, "reason": "<one sentence>"}],
 "rebalancing": [{"area": {"dimension": "region"|"sector"|"asset_type"|"currency",
                           "label": "<a label from the weights>"},
                  "direction": "increase"|"decrease", "target_pct": <percent of current holdings>,
                  "reason": "<one sentence>"}]}
5 is best for every score. Propose caps only when you would change them."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _pct(value: float) -> str:
    return f"{value:.1f}%"


def _pct_tree(view: dict) -> dict:
    return {dim: {label: _pct(v) for label, v in weights.items()} for dim, weights in view.items()}


def _market_view(context: dict) -> dict:
    # Returns are percentages: render them as "4.2%" like the weights.
    regions = {
        region: {k: (_pct(v) if k.startswith("return_") and v is not None else v)
                 for k, v in info.items()}
        for region, info in context.get("regions", {}).items()
    }
    return {**context, "regions": regions}


class PortfolioAssessmentService:
    def __init__(self, repo: AppRepository, client, settings: AppSettingsService, *,
                 portfolio: PortfolioService | None = None, macro=None,
                 profile_id: str = DEFAULT_PROFILE_ID) -> None:
        self._repo, self._client, self._settings = repo, client, settings
        self._portfolio = portfolio or PortfolioService()
        self._macro = macro
        self._profile_id = profile_id

    # --- gates -----------------------------------------------------------------------------

    def refusal(self) -> str | None:
        """Why a run cannot start (checked before any spend), or None."""
        if not self._client.is_configured():
            return "AI is not configured: choose a provider and fill in its settings"
        if (self._settings.get("ai_provider") != "local"
                and not self._settings.get_bool("ai_share_portfolio_weights")):
            return SHARING_OFF_MESSAGE
        return None

    # --- inputs ----------------------------------------------------------------------------

    def _inputs(self) -> tuple[PortfolioSummary, AllocationBreakdown, UserProfile | None]:
        summary = self._portfolio.get_portfolio_summary(self._profile_id, self._repo)
        allocation = self._portfolio.get_allocation_breakdown(self._profile_id, self._repo)
        saved = self._repo.get_profile(self._profile_id)
        return summary, allocation, (saved[0] if saved else None)

    def build_request(self, weights: dict, profile: UserProfile | None) -> AiRequest:
        caps = current_caps(self._repo, self._settings)
        payload = {
            "weights_pct_of_holdings": _pct_tree(weights),
            "profile": profile_view(profile) if profile else {},
            "caps_current": {k: _pct(v * 100) for k, v in caps.items()},
            "caps_outer_bounds": {k: _pct(v * 100) for k, v in outer_bounds(self._settings).items()},
            "market": _market_view(market_context.build(self._repo, self._macro)),
        }
        return AiRequest(
            tier=2, job_type="portfolio_assessment", system=_SYSTEM, prompt=render(payload),
            uses_portfolio_weights=True, model_role="default", max_output_tokens=5000,  # thinking counts towards it
            effort="low",
        )

    def estimate(self) -> float:
        summary, allocation, profile = self._inputs()
        return self._client.estimate_cost(self.build_request(weights_view(summary, allocation), profile))

    # --- run -------------------------------------------------------------------------------

    def run(self) -> PortfolioAssessment:
        """Refuses (PrivacyViolation / AiNotConfigured) before any spend; BudgetExceeded and
        provider errors propagate with nothing stored."""
        reason = self.refusal()
        if reason == SHARING_OFF_MESSAGE:
            raise PrivacyViolation(reason)
        if reason:
            raise AiNotConfigured(reason)

        summary, allocation, profile = self._inputs()
        weights = weights_view(summary, allocation)
        result = self._client.complete(self.build_request(weights, profile))

        assessment = PortfolioAssessment(
            created_at=_now(), status="unparseable", base_currency=summary.base_currency,
            model=result.model, cost_usd=result.cost_usd)
        parsed = _parse_reply(result.text, weights)
        if parsed is None:
            stored = {"raw_reply": result.text[:4000]}
        else:
            diagnosis, scores, proposals, ideas = parsed
            caps = current_caps(self._repo, self._settings)
            ideas = [_clamp_to_caps(i, caps) for i in ideas]
            changes = apply_proposals(self._repo, self._settings, proposals, source="ai_assessment")
            assessment = assessment.model_copy(update=dict(
                status="done", diagnosis=diagnosis, scores=scores,
                proposed_caps=[p.model_dump() for p in proposals], rebalancing=ideas,
                rebalancing_amounts=_amounts(ideas, weights, summary, allocation, profile),
                cap_changes=changes))
            stored = assessment.model_dump(mode="json")
        assessment_id = self._repo.insert_portfolio_assessment(
            assessment.created_at, assessment.status, json.dumps(stored), assessment.model,
            assessment.cost_usd)
        return assessment.model_copy(update={"assessment_id": assessment_id})


def latest(repo: AppRepository) -> PortfolioAssessment | None:
    row = repo.latest_portfolio_assessment()
    if row is None:
        return None
    data = json.loads(row["result_json"] or "{}") if row["status"] == "done" else {}
    data.update(assessment_id=row["assessment_id"], created_at=row["created_at"],
                status=row["status"], model=row["model"], cost_usd=row["cost_usd"])
    return PortfolioAssessment.model_validate(data)


# --- reply parsing and local maths -----------------------------------------------------------

def _parse_reply(text: str, weights: dict):
    """(diagnosis, scores, proposals, ideas), or None when the reply's core is unreadable.

    Malformed individual proposals or ideas are dropped; so are ideas whose area label was not
    in the weights sent (the AI cannot target an area it was not shown).
    """
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
        diagnosis = data["diagnosis"]
        raw_scores = data["scores"]
        scores = {k: min(5, max(1, int(raw_scores[k]))) for k in SCORE_KEYS}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(diagnosis, str):
        return None

    proposals: list[CapProposal] = []
    for item in data.get("proposed_caps") or []:
        try:
            value = float(item["value"])
            # Caps are fractions; a reply in percent (7 for 7%) is read as such.
            proposals.append(CapProposal(cap_key=str(item["cap_key"]),
                                         value=value / 100 if value > 1 else value,
                                         reason=str(item.get("reason", ""))))
        except (ValueError, KeyError, TypeError):
            continue

    ideas: list[RebalancingIdea] = []
    for item in data.get("rebalancing") or []:
        try:
            idea = RebalancingIdea.model_validate(item)
        except (ValueError, TypeError):
            continue
        sent = weights.get(_DIMENSIONS[idea.area.dimension], {})
        if idea.area.label in sent and math.isfinite(idea.target_pct):
            ideas.append(idea)
    return diagnosis, scores, proposals, ideas


def _cap_pct(area: RebalancingArea, caps: dict[str, float]) -> float:
    """The current cap on one area, in percent (100 when uncapped)."""
    label = area.label.strip().lower()
    if area.dimension == "region" and label not in IGNORED_REGION_TAGS:
        return tag_cap(caps, "region", label)[0] * 100
    if area.dimension == "sector" and label not in IGNORED_SECTOR_TAGS:
        return tag_cap(caps, "sector", label)[0] * 100
    return 100.0


def _clamp_to_caps(idea: RebalancingIdea, caps: dict[str, float]) -> RebalancingIdea:
    target = min(max(idea.target_pct, 0.0), _cap_pct(idea.area, caps))
    return idea.model_copy(update={"target_pct": round(target, 1)})


def _area_values(summary: PortfolioSummary, allocation: AllocationBreakdown) -> dict[str, dict[str, float]]:
    """Base-currency value per label, matching how weights_view computed the percentages."""
    by_currency: dict[str, float] = {}
    skipped = set(summary.unconverted_symbols)
    for h in summary.holdings:
        if h.symbol in skipped or not h.current_value:
            continue
        cur = (h.price_currency or summary.base_currency).upper()
        by_currency[cur] = by_currency.get(cur, 0.0) + h.current_value

    def values(buckets) -> dict[str, float]:
        return {b.label: b.market_value for b in buckets}

    return {"region": values(allocation.by_region), "sector": values(allocation.by_sector),
            "asset_type": values(allocation.by_asset_type), "currency": by_currency}


def _amounts(ideas: list[RebalancingIdea], weights: dict, summary: PortfolioSummary,
             allocation: AllocationBreakdown, profile: UserProfile | None) -> list[dict]:
    """target_pct of the holdings value minus the area's current value, in whole units.

    The base is the holdings value because the weights sent (and so the AI's targets) are
    percentages of holdings. Increases are capped by the deployable money; decreases by what the
    area holds. A target on the wrong side of the current value gives 0 (the direction wins).
    """
    deployable = (profile.lump_sum_amount + profile.monthly_budget) if profile else 0.0
    total = allocation.total_market_value
    current = _area_values(summary, allocation)
    rows: list[dict] = []
    for idea in ideas:
        held = current[idea.area.dimension].get(idea.area.label, 0.0)
        gap = idea.target_pct / 100 * total - held
        if idea.direction == "increase":
            amount = min(max(gap, 0.0), deployable)
        else:
            amount = min(max(-gap, 0.0), held)
        rows.append({
            "area": idea.area.model_dump(), "direction": idea.direction,
            "target_pct": idea.target_pct,
            "current_pct": weights[_DIMENSIONS[idea.area.dimension]].get(idea.area.label, 0.0),
            "amount": float(math.floor(amount)), "currency": summary.base_currency,
        })
    return rows


# --- running in the AI slot ------------------------------------------------------------------

def run_recorded(service: PortfolioAssessmentService) -> PortfolioAssessment | None:
    """Run with the AI slot already held; record the outcome in the slot, then release it.

    Shared by the API run (in a thread) and the monthly job, so `/api/ai/jobs/current` shows
    either one. Returns the assessment, or None when it stopped or failed.
    """
    outcome: dict = {"status": "error", "kind": SLOT_KIND, "done": 0, "total": 1,
                     "report": None, "result": None, "detail": None}
    result = None
    try:
        result = service.run()
        outcome.update(status=result.status, done=1, result=result.model_dump(mode="json"))
    except BudgetExceeded as exc:
        outcome.update(status="stopped_budget", detail=str(exc))
    except AiNotConfigured as exc:
        outcome.update(status="not_configured", detail=str(exc))
    except PrivacyViolation as exc:
        outcome.update(status="privacy_block", detail=str(exc))
    except AiRefusal as exc:
        outcome.update(detail=str(exc))
    except Exception as exc:
        logger.exception("portfolio assessment failed")
        outcome.update(detail=str(exc) or type(exc).__name__)
    finally:
        slot.set_last(outcome)
        slot.release_ai_slot()
    return result


# --- monthly job -----------------------------------------------------------------------------

def run_monthly_job(repo: AppRepository | None = None, client=None) -> PortfolioAssessment | None:
    """The `monthly_portfolio_assessment` job. None when skipped or stopped."""
    repo = repo or AppRepository()
    client = client or default_client(repo)
    service = PortfolioAssessmentService(repo, client, AppSettingsService(repo))
    reason = service.refusal()
    if reason:
        logger.info("monthly_portfolio_assessment skipped: %s", reason)
        return None
    if not slot.try_acquire_ai_slot(SLOT_KIND):
        logger.info("monthly_portfolio_assessment skipped: another AI job is running")
        return None
    slot.set_progress(0, 1)
    result = run_recorded(service)
    outcome = slot.last() or {}
    logger.info("monthly_portfolio_assessment: status=%s detail=%s",
                outcome.get("status"), outcome.get("detail"))
    return result
