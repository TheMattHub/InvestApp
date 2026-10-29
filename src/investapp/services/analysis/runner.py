"""Analysis runner: personas for stocks, look-through for funds, then blend and log.

`analyse_symbols` holds no global state, so a caller (the weekly job here, the segment API
in Task 7) decides who may run it by taking the AI job slot first.
"""
import logging
from collections.abc import Callable
from datetime import date

from investapp import catalog
from investapp.models import AnalysisRunReport, AnalystView, BlendedView
from investapp.services.ai_budget import AiBudget, BudgetExceeded
from investapp.services.ai_client import AiClient, AiNotConfigured
from investapp.services.ai_privacy import held_symbols
from investapp.services.analysis import slot
from investapp.services.analysis.base import AnalysisContext
from investapp.services.analysis.blend import blend, price_info_for, record_blend
from investapp.services.analysis.lookthrough import LookThroughAnalyst
from investapp.services.analysis.personas import DEEP_VALUE, GARP, QUALITY
from investapp.services.analysis.segments import pinned_segments, shortlist
from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)
PERSONAS = (QUALITY, DEEP_VALUE, GARP)
_LOOKTHROUGH = LookThroughAnalyst()
_FUND_TYPES = {"etf", "fund", "bond"}
SLOT_KIND = "weekly_ai_analysis"


def is_stock(symbol: str, snapshot, candidates: dict) -> bool:
    """Route by the data when there is some, else by the catalog type (unknown = stock)."""
    if snapshot is not None:
        return snapshot.kind == "stock"
    own = candidates.get(symbol.upper())
    return own is None or own.asset_type not in _FUND_TYPES


def analyse_symbols(
    repo: AppRepository,
    client: AiClient,
    symbols: list[str],
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, BlendedView], AnalysisRunReport]:
    unique = list(dict.fromkeys(symbols))
    total = len(unique)
    blends: dict[str, BlendedView] = {}
    counts = {"cache_hits": 0, "cost": 0.0}
    status, message = "done", ""

    def report() -> AnalysisRunReport:
        analysed = sum(1 for b in blends.values() if b.rating is not None)
        return AnalysisRunReport(
            symbols=total, analysed=analysed, cache_hits=counts["cache_hits"],
            abstained=len(blends) - analysed, cost_usd=counts["cost"], status=status,
            message=message)

    if not client.is_configured():
        status, message = "not_configured", "AI is not configured"
        return blends, report()

    snapshots = repo.get_fundamentals(unique)
    candidates = {c.symbol.upper(): c for c in catalog.load_catalog()}
    # Stocks first: the look-through analyst reads the stocks' blends written in this run.
    ordered = sorted(unique, key=lambda s: not is_stock(s, snapshots.get(s), candidates))
    ctx = AnalysisContext(repo=repo, client=client, as_of=date.today().isoformat())
    failures = 0

    for done, symbol in enumerate(ordered):
        snapshot = snapshots.get(symbol)
        try:
            views: list[AnalystView] = []
            if is_stock(symbol, snapshot, candidates):
                if snapshot is None:
                    views.append(AnalystView(
                        analyst="fundamentals", symbol=symbol, as_of=ctx.as_of, abstained=True,
                        horizon_days=252, data_gaps=["no_fundamentals"]))
                else:
                    for persona in PERSONAS:
                        view = persona.analyse(symbol, snapshot, ctx)
                        views.append(view)
                        counts["cost"] += view.cost_usd or 0.0
                        if view.cache_key and not view.cost_usd and not view.abstained:
                            counts["cache_hits"] += 1
            else:
                views.append(_LOOKTHROUGH.analyse(symbol, snapshot, ctx))
            blended = blend(symbol, views, ctx.as_of)
            own = candidates.get(symbol.upper())
            record_blend(repo, blended, price_info_for(
                repo, symbol, list(own.regions) if own else []))
            blends[symbol] = blended
        except BudgetExceeded as exc:
            status, message = "stopped_budget", str(exc)
            break
        except AiNotConfigured as exc:
            status, message = "not_configured", str(exc)
            break
        except Exception:
            logger.exception("analysis failed for %s", symbol)
            failures += 1
        if on_progress:
            on_progress(done + 1, total)

    if status == "done" and failures:
        status, message = "error", f"{failures} symbol(s) failed; see the log"
    return blends, report()


def shortlist_size(repo: AppRepository) -> int:
    return max(1, AppSettingsService(repo).get_int("ai_segment_shortlist_size"))


def weekly_symbols(repo: AppRepository) -> list[str]:
    """Holdings, then the watchlist, then the shortlist of every pinned segment."""
    held = held_symbols(repo)
    watch = [e.symbol for e in repo.get_watchlist()]
    out = [s for s in watch if s.upper() in held] + watch
    n = shortlist_size(repo)
    for segment in pinned_segments(repo):
        out.extend(shortlist(repo, segment, n))
    seen: set[str] = set()
    return [s for s in out if not (s.upper() in seen or seen.add(s.upper()))]


def default_client(repo: AppRepository) -> AiClient:
    settings = AppSettingsService(repo)
    return AiClient(repo, settings, AiBudget(repo, settings))


def run_weekly_job(repo: AppRepository | None = None,
                   client: AiClient | None = None) -> AnalysisRunReport | None:
    """The `weekly_ai_analysis` job. None when skipped: AI not configured or the slot is busy.
    Its progress and outcome show in `/api/ai/jobs/current` like a segment run's."""
    repo = repo or AppRepository()
    client = client or default_client(repo)
    if not client.is_configured():
        logger.info("weekly_ai_analysis skipped: AI not configured")
        return None
    if not slot.try_acquire_ai_slot(SLOT_KIND):
        logger.info("weekly_ai_analysis skipped: another AI job is running")
        return None
    outcome: dict = {"status": "error", "kind": SLOT_KIND, "done": 0, "total": 0,
                     "report": None, "result": None}
    try:
        symbols = weekly_symbols(repo)
        outcome["total"] = len(symbols)
        _, rep = analyse_symbols(repo, client, symbols, slot.set_progress)
        outcome.update(status=rep.status, report=rep.model_dump(),
                       done=(slot.current_job() or {}).get("done", 0))
    finally:
        slot.set_last(outcome)  # before the release, so a poll never falls between the two
        slot.release_ai_slot()
    logger.info("weekly_ai_analysis: %s", rep.model_dump())
    return rep
