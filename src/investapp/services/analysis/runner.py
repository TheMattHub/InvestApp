"""Analysis runner: personas for stocks, look-through for funds, then blend and log.

`analyse_symbols` holds no global state, so a caller (the weekly job here, the segment API
in Task 7) decides who may run it by taking the AI job slot first.

Weekly job on Anthropic: it submits every uncached persona request as one half-price batch and
returns; `collect_ai_batches` (every 15 min) writes the decision rows when the batch has ended,
then runs look-through and blends for the batch's symbols. A local provider runs synchronously.
"""
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime

from investapp import catalog
from investapp.models import AiRequest, AnalysisRunReport, AnalystView, BlendedView
from investapp.services.ai_budget import AiBudget, BudgetExceeded
from investapp.services.ai_client import BATCH_MAX_AGE, AiClient, AiNotConfigured
from investapp.services.ai_privacy import PrivacyViolation, held_symbols
from investapp.services.analysis import slot
from investapp.services.analysis.base import AnalysisContext
from investapp.services.analysis.blend import blend, price_info_for, record_blend
from investapp.services.analysis.lookthrough import LookThroughAnalyst
from investapp.services.analysis.personas import DEEP_VALUE, GARP, QUALITY, input_estimate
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
    provided: dict[tuple[str, str], AnalystView] | None = None,
) -> tuple[dict[str, BlendedView], AnalysisRunReport]:
    """`provided` maps (symbol, persona name) to a view already obtained (a collected batch
    item); those personas are not asked again."""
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
                        view = (provided or {}).get((symbol, persona.name))
                        if view is None:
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
        rep = _submit_weekly_batch(repo, client, symbols) if client.supports_batch() else None
        if rep is None:  # local provider, or nothing left to ask: run synchronously
            _, rep = analyse_symbols(repo, client, symbols, slot.set_progress)
        outcome.update(status=rep.status, report=rep.model_dump(),
                       done=(slot.current_job() or {}).get("done", 0))
    finally:
        slot.set_last(outcome)  # before the release, so a poll never falls between the two
        slot.release_ai_slot()
    logger.info("weekly_ai_analysis: %s", rep.model_dump())
    return rep


def _submit_weekly_batch(repo: AppRepository, client: AiClient,
                         symbols: list[str]) -> AnalysisRunReport | None:
    """Submit one batch with every uncached persona request. None when there is nothing to
    ask, so the caller runs the (call-free) synchronous pass instead."""
    def report(status: str, message: str) -> AnalysisRunReport:
        return AnalysisRunReport(symbols=len(symbols), analysed=0, cache_hits=0, abstained=0,
                                 cost_usd=0.0, status=status, message=message)

    if any(row["kind"] == SLOT_KIND for row in repo.open_ai_batches()):
        return report("done", "The previous weekly batch is still open; nothing submitted")
    snapshots = repo.get_fundamentals(symbols)
    reqs: dict[str, AiRequest] = {}
    meta: dict[str, dict] = {}
    for symbol in symbols:
        snapshot = snapshots.get(symbol)
        if snapshot is None or snapshot.kind != "stock":
            continue
        for persona in PERSONAS:
            req = persona.build_request(snapshot)
            key = persona.key_for(client, symbol, snapshot, req)
            if repo.latest_decision_by_cache_key(key) is not None:
                continue
            try:
                client.check_privacy(req)
            except PrivacyViolation:
                # Left out: at collect time the synchronous pass blocks it again (no spend)
                # and the persona abstains with privacy_block.
                logger.warning("persona %s for %s left out of the batch: privacy", persona.name,
                               symbol)
                continue
            # custom_id must match ^[a-zA-Z0-9_-]{1,64}$; the payload maps it back.
            cid = f"r{len(reqs)}"
            reqs[cid] = req
            meta[cid] = {"symbol": symbol, "analyst": persona.name, "cache_key": key}
    if not reqs:
        return None
    try:
        batch_id = client.submit_batch(
            reqs, kind=SLOT_KIND, meta=meta, context={"symbols": symbols},
            input_tokens={cid: input_estimate(req) for cid, req in reqs.items()})
    except BudgetExceeded as exc:
        return report("stopped_budget", str(exc))
    except AiNotConfigured as exc:
        return report("not_configured", str(exc))
    return report("done", f"Batch {batch_id} submitted with {len(reqs)} request(s); "
                          "results are collected within 24 h")


def _age(row: dict) -> float:
    created = datetime.fromisoformat(row["created_at"])
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (datetime.now(UTC) - created).total_seconds()


def collect_ai_batches(repo: AppRepository | None = None,
                       client: AiClient | None = None) -> int:
    """The `collect_ai_batches` job (every 15 min). Re-creates the reservations of open batches
    (lost on restart), collects ended ones, and expires those older than BATCH_MAX_AGE.
    Returns how many batches were collected."""
    repo = repo or AppRepository()
    client = client or default_client(repo)
    open_rows = client.restore_batch_reservations()
    if not open_rows:
        return 0
    if not slot.try_acquire_ai_slot(SLOT_KIND):
        return 0  # the next tick retries
    collected = 0
    try:
        for row in open_rows:
            results = None
            if client.can_collect_batches():
                try:
                    results = client.collect_batch(row["batch_id"])
                except Exception:
                    logger.exception("collecting batch %s failed", row["batch_id"])
            if results is None:
                if _age(row) > BATCH_MAX_AGE.total_seconds():
                    logger.warning("batch %s expired after %s", row["batch_id"], BATCH_MAX_AGE)
                    client.expire_batch(row["batch_id"])
                continue
            collected += 1
            try:  # the batch is already settled and closed; one bad batch must not stop the rest
                _apply_batch_results(repo, client, row, results)
            except Exception as exc:
                # The batch is closed, so it is not re-collected; its results stay retrievable
                # from the API for 29 days under this id.
                logger.error("writing the results of batch %s failed: %r; the paid replies are "
                             "not stored", row["batch_id"], exc, exc_info=True)
    finally:
        slot.release_ai_slot()
    return collected


def _apply_batch_results(repo: AppRepository, client: AiClient, row: dict,
                         results: list) -> None:
    """Write the collected persona views (same path as synchronous calls), then look-through
    and blends for every symbol of the batch."""
    items = row["payload"].get("items", {})
    ctx = AnalysisContext(repo=repo, client=client, as_of=date.today().isoformat())
    personas = {p.name: p for p in PERSONAS}
    provided: dict[tuple[str, str], AnalystView] = {}
    for cid, outcome in results:  # keyed by custom_id: results arrive in any order
        item = items.get(cid) or {}
        persona = personas.get(item.get("analyst"))
        if persona is None:
            logger.warning("batch %s: unknown item %s", row["batch_id"], cid)
            continue
        provided[(item["symbol"], persona.name)] = persona.view_from_outcome(
            item["symbol"], ctx, item["cache_key"], outcome)
    symbols = row["payload"].get("symbols") or sorted({i["symbol"] for i in items.values()})
    _, rep = analyse_symbols(repo, client, symbols, slot.set_progress, provided=provided)
    slot.set_last({"status": rep.status, "kind": SLOT_KIND, "done": len(symbols),
                   "total": len(symbols), "report": rep.model_dump(), "result": None})
    logger.info("collect_ai_batches %s: %s", row["batch_id"], rep.model_dump())
