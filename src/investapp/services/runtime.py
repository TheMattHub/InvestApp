import hashlib
import logging
import threading
from datetime import UTC, datetime

from investapp.catalog import by_symbol, load_catalog
from investapp.config import get_settings
from investapp.models import (
    AlertPreview,
    AssetCandidate,
    DigestDeliveryResult,
    DiscoverySummary,
    MonitoringCycleResult,
    MonitoringSpotlightResponse,
    RiskTolerance,
    SpotlightDeliveryResult,
    WatchlistEntry,
)
from investapp.services import listings
from investapp.services.discovery import DiscoveryService
from investapp.services.history_backfill import HistoryBackfillService
from investapp.services.monitoring import MonitoringService
from investapp.services.monitoring_board import MonitoringBoardService
from investapp.services.news import NewsService
from investapp.services.notifications import NotificationService
from investapp.services.profile import ProfileService
from investapp.services.quant_signals import compute_quant_signals
from investapp.services.recommendations import RecommendationService
from investapp.services.trend import TrendAnalyzer
from investapp.services.universe_loader import UniverseLoader
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository

logger = logging.getLogger(__name__)

# Setting that holds which version of the built-in asset lists is in the database.
_LISTS_STAMP = "built_in_lists_stamp"
# Setting that holds the exchange the funds in the ranking were last taken from.
_HOME = "home_listings_of"


class MonitoringWorkflow:
    def __init__(self) -> None:
        self.repository = AppRepository()
        # All services share the same repository instance.
        self.monitoring_service = MonitoringService(repository=self.repository)
        self.notification_service = NotificationService(repository=self.repository)
        self.discovery_service = DiscoveryService()
        self.monitoring_board_service = MonitoringBoardService()
        self.profile_service = ProfileService()
        self.recommendation_service = RecommendationService()
        self.news_service = NewsService()
        self.trend_analyzer = TrendAnalyzer()
        self.history_backfill = HistoryBackfillService(repository=self.repository)

    def run_monitoring_cycle(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> MonitoringCycleResult:
        job_run_id = self.repository.start_job_run("monitoring_cycle")

        try:
            stored_profile = self.repository.get_profile(profile_id)
            if stored_profile is None:
                result = MonitoringCycleResult(
                    status="skipped",
                    profile_id=profile_id,
                    message="No saved profile is available for monitoring yet.",
                )
                self.repository.finish_job_run(
                    job_run_id=job_run_id,
                    status="skipped",
                    result=result.model_dump(mode="json"),
                )
                return result

            profile, _updated_at = stored_profile
            if self.repository.get_setting(_HOME) != (listings.home_exchange(profile.country) or ""):
                self.recompute_active_universe(profile_id)  # the first ranking, or the person moved
            profile_summary = self.profile_service.summarize_fit(profile)
            discovery_summary = self.discovery_service.get_summary(
                profile, live_tiers={"hot"}, repo=self.repository
            )

            # Supplement with watchlist symbols not covered by the catalog.
            watchlist = self.repository.get_watchlist(profile_id)
            catalog_symbols = {c.symbol.upper() for c in discovery_summary.candidates}
            extra_entries = [e for e in watchlist if e.symbol.upper() not in catalog_symbols]
            if extra_entries:
                discovery_summary = self._enrich_watchlist_symbols(discovery_summary, extra_entries)

            # Persist today's price snapshots so drawdown and history queries work.
            self._persist_prices(discovery_summary.candidates)

            # Fire-and-forget historical backfill for the top-N screened candidates.
            # Runs in a daemon thread so the monitoring cycle isn't delayed by Yahoo I/O.
            # Idempotent: symbols whose oldest snapshot already covers the target window
            # are skipped before any network call.
            self._spawn_history_backfill(discovery_summary.candidates, profile_id)

            # Build price-position dict: pct deviation from 30-day high for each candidate.
            price_positions: dict[str, float] = {}
            for candidate in discovery_summary.candidates:
                if candidate.latest_price is None:
                    continue
                hwm = self.repository.get_high_watermark_price(candidate.symbol, days=30)
                if hwm and hwm > 0:
                    price_positions[candidate.symbol.upper()] = (
                        (candidate.latest_price - hwm) / hwm * 100
                    )

            # Compute trend contexts from accumulated price history (fails silently — no network).
            try:
                trend_contexts = self.trend_analyzer.analyze_all(
                    [c.symbol for c in discovery_summary.candidates],
                    self.repository,
                    trading_style=profile.trading_style,
                )
            except Exception:
                trend_contexts = None

            try:
                quant_signals = compute_quant_signals(
                    [c.symbol for c in discovery_summary.candidates], self.repository
                )
            except Exception:
                quant_signals = None

            # Fetch news for top candidate symbols (cached, fails silently).
            top_symbols = [c.symbol for c in discovery_summary.candidates[:8]]
            news_items = self.news_service.fetch_all(top_symbols)

            recommendations = self.recommendation_service.build_recommendations(
                profile=profile,
                profile_summary=profile_summary,
                candidates=discovery_summary.candidates,
                news_items=news_items,
                price_positions=price_positions,
                trend_contexts=trend_contexts,
                quant_signals=quant_signals,
                limit=None,
            )

            # Cross-validate prices for the top-50 by recommendation score.
            # This is the only place the secondary provider (Twelve Data) is
            # called against the live universe — bounded so it stays within
            # its rate / quota limits regardless of universe size.
            try:
                from investapp.services.app_settings import AppSettingsService
                from investapp.services.providers import CompositeQuoteProvider

                provider_name = AppSettingsService(self.repository).get("market_provider")
                stack = self.discovery_service.provider_registry.resolve(provider_name)
                if isinstance(stack.quote_provider, CompositeQuoteProvider) and recommendations:
                    top_symbols = [r.candidate.symbol for r in recommendations[:50]]
                    issues = stack.quote_provider.cross_validate(top_symbols)
                    if issues:
                        discovery_summary.provider_status.consistency_issues = issues
            except Exception:
                pass

            # Load previous snapshot before saving the new one for score-change comparison.
            previous_snapshots = self.repository.list_recommendation_snapshots(
                profile_id=profile_id, limit=1
            )
            previous_snapshot = previous_snapshots[0] if previous_snapshots else None

            snapshot = self.repository.save_recommendation_snapshot(
                profile_id=profile_id,
                profile_summary=profile_summary,
                recommendations=recommendations,
            )

            if previous_snapshot is None:
                # The hot tier comes from the ranking, so until now it held only the watchlist.
                # Without this, prices would not refresh between today and the 06:00 job.
                self.recompute_active_universe(profile_id)

            alerts = self.monitoring_service.build_alert_preview(
                profile,
                recommendations,
                discovery_summary=discovery_summary,
            )

            # Score-change alerts against the previous cycle.
            if previous_snapshot is not None:
                score_alerts = self.monitoring_service.build_score_change_alerts(
                    profile=profile,
                    current_recommendations=recommendations,
                    previous_recommendations=previous_snapshot.recommendations,
                )
                alerts.extend(score_alerts)

            alerts_created = 0
            alerts_suppressed = 0

            for alert in alerts:
                dedupe_key = self._build_dedupe_key(profile_id, alert)
                created_alert = self.repository.create_alert_if_new(
                    profile_id=profile_id,
                    dedupe_key=dedupe_key,
                    title=alert.title,
                    severity=alert.severity,
                    message=alert.message,
                    channels=alert.channels,
                )
                if created_alert is None:
                    alerts_suppressed += 1
                else:
                    alerts_created += 1

            result = MonitoringCycleResult(
                status="completed",
                profile_id=profile_id,
                message="Monitoring cycle completed successfully.",
                snapshot_id=snapshot.snapshot_id,
                recommendations_count=len(recommendations),
                alerts_created=alerts_created,
                alerts_suppressed=alerts_suppressed,
                provider_status=discovery_summary.provider_status,
            )
            self.repository.finish_job_run(
                job_run_id=job_run_id,
                status="success",
                result=result.model_dump(mode="json"),
            )
            return result
        except Exception as exc:
            self.repository.finish_job_run(
                job_run_id=job_run_id,
                status="failed",
                error_message=str(exc),
            )
            raise

    def _enrich_watchlist_symbols(
        self,
        discovery_summary: DiscoverySummary,
        extra_entries: list[WatchlistEntry],
    ) -> DiscoverySummary:
        from investapp.services.app_settings import AppSettingsService

        provider_name = AppSettingsService(self.repository).get("market_provider")
        stack = self.discovery_service.provider_registry.resolve(provider_name)
        symbols = [e.symbol for e in extra_entries]
        quotes = stack.quote_provider.fetch_quotes(symbols)

        catalog = by_symbol(load_catalog())
        extra_candidates: list[AssetCandidate] = []
        for entry in extra_entries:
            quote = quotes.get(entry.symbol.upper()) or quotes.get(entry.symbol)
            asset = catalog.get(entry.symbol.upper())
            if asset is not None:  # left out by the profile's filters, but its facts are known
                extra_candidates.append(asset.model_copy(update={
                    "symbol": entry.symbol,
                    "latest_price": quote.latest_price if quote else None,
                    "price_currency": quote.price_currency if quote else asset.price_currency,
                    "price_change_percent": quote.price_change_percent if quote else None,
                    "data_source": quote.source if quote else "watchlist",
                }))
                continue
            extra_candidates.append(
                AssetCandidate(
                    asset_id=entry.asset_id or entry.symbol,
                    symbol=entry.symbol,
                    name=entry.name,
                    asset_type="etf",
                    regions=["Global"],
                    sectors=["diversified"],
                    risk_level=RiskTolerance.balanced,
                    notes=entry.notes,
                    latest_price=quote.latest_price if quote else None,
                    price_currency=quote.price_currency if quote else None,
                    price_change_percent=quote.price_change_percent if quote else None,
                    data_source=quote.source if quote else "watchlist",
                )
            )

        priced_extra = sum(1 for c in extra_candidates if c.latest_price is not None)
        return DiscoverySummary(
            provider_status=discovery_summary.provider_status,
            universe_size=discovery_summary.universe_size + len(extra_entries),
            screened_count=discovery_summary.screened_count + len(extra_candidates),
            quote_coverage_count=discovery_summary.quote_coverage_count + priced_extra,
            top_movers=discovery_summary.top_movers,
            candidates=discovery_summary.candidates + extra_candidates,
            macro_context=discovery_summary.macro_context,
        )

    def _persist_prices(self, candidates: list[AssetCandidate]) -> None:
        """Save today's price snapshots for all candidates that have a live price."""
        today_iso = datetime.now(UTC).date().isoformat()
        rows = [
            {
                "symbol": c.symbol,
                "recorded_at": today_iso,
                "price": c.latest_price,
                "price_currency": c.price_currency or "USD",
                "change_percent": c.price_change_percent,
                "data_source": c.data_source,
            }
            for c in candidates
            if c.latest_price is not None
        ]
        if rows:
            self.repository.bulk_save_price_snapshots(rows)

    def _spawn_history_backfill(
        self,
        candidates: list[AssetCandidate],
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> threading.Thread | None:
        """Spawn a daemon thread to backfill deep history for the top-N candidates.

        Always includes watchlist symbols regardless of whether they appear in
        the hot-tier screened list (so users' holdings always have full history).
        Returns the thread handle or None if backfill is disabled."""
        settings = get_settings()
        if not settings.backfill_enabled:
            return None
        top_symbols: list[str] = [c.symbol for c in candidates[: settings.backfill_top_n] if c.symbol]
        # Union watchlist symbols so they are always backfilled.
        try:
            watchlist = self.repository.get_watchlist(profile_id)
            for entry in watchlist:
                if entry.symbol and entry.symbol not in top_symbols:
                    top_symbols.append(entry.symbol)
        except Exception:
            pass
        if not top_symbols:
            return None
        thread = threading.Thread(
            target=self.history_backfill.backfill_symbols,
            args=(top_symbols,),
            kwargs={
                "years": settings.backfill_years,
                "max_workers": settings.backfill_max_workers,
            },
            daemon=True,
            name="history-backfill",
        )
        thread.start()
        return thread

    def recompute_active_universe(self, profile_id: str = DEFAULT_PROFILE_ID) -> dict:
        """Recompute which catalog symbols are active and assign hot/warm/cold tiers.

        Called daily (06:00). Does not touch prices or recommendations — it only
        updates the active/tier flags so the monitoring cycle and warm/cold refresh
        crons know what to fetch.
        """
        import investapp.catalog as _catalog
        from investapp.services.app_settings import AppSettingsService

        settings_svc = AppSettingsService(self.repository)
        budget = int(settings_svc.get("active_universe_budget"))
        hot_size = int(settings_svc.get("tier_hot_size"))
        warm_size = int(settings_svc.get("tier_warm_size"))

        moved = self._take_funds_home(profile_id)

        # --- Reset all rows ---
        self.repository.reset_catalog_all_tiers()

        # --- Build active set ---
        active_symbols: set[str] = set()

        # 1. Curated symbols — always active
        curated = set(self.repository.get_curated_symbols())
        active_symbols.update(curated)

        # 2. Watchlist — always active
        watchlist_entries = self.repository.get_watchlist(profile_id)
        watchlist_symbols = {e.symbol.upper() for e in watchlist_entries if e.symbol}
        active_symbols.update(watchlist_symbols)

        # 3. Profile-matched verified symbols (up to budget)
        stored_profile = self.repository.get_profile(profile_id)
        if stored_profile is not None and len(active_symbols) < budget:
            profile, _ = stored_profile
            full_catalog = self.repository.load_full_catalog()
            for candidate in full_catalog:
                if len(active_symbols) >= budget:
                    break
                if candidate.symbol in active_symbols:
                    continue
                if profile.preferred_regions and "Global" not in candidate.regions:
                    if not (set(profile.preferred_regions) & set(candidate.regions)):
                        continue
                if profile.preferred_sectors and "diversified" not in candidate.sectors:
                    if not (set(profile.preferred_sectors) & set(candidate.sectors)):
                        continue
                active_symbols.add(candidate.symbol)

        # 4. Recently viewed — promote to active
        if len(active_symbols) < budget:
            for sym in self.repository.get_recently_viewed_symbols(days=30):
                if len(active_symbols) >= budget:
                    break
                active_symbols.add(sym)

        # 5. Fill remaining budget from verified symbols with index memberships
        if len(active_symbols) < budget:
            remaining = budget - len(active_symbols)
            for sym in self.repository.get_verified_index_members(limit=remaining * 2):
                if len(active_symbols) >= budget:
                    break
                if sym not in active_symbols:
                    active_symbols.add(sym)

        active_symbols = (active_symbols - (moved.keys() - watchlist_symbols)) | set(moved.values())

        # --- Assign tiers ---
        hot_symbols: set[str] = set()

        # Hot = watchlist + top-N from last recommendation snapshot by score
        hot_symbols.update(watchlist_symbols)
        snapshots = self.repository.list_recommendation_snapshots(profile_id=profile_id, limit=1)
        if snapshots:
            top_recs = sorted(
                snapshots[0].recommendations,
                key=lambda r: getattr(r, "score", 0),
                reverse=True,
            )
            for rec in top_recs:
                if len(hot_symbols) >= hot_size:
                    break
                sym = getattr(rec, "candidate", rec).symbol if hasattr(rec, "candidate") else None
                sym = moved.get(sym, sym)
                if sym and sym in active_symbols:
                    hot_symbols.add(sym)

        # Cap hot tier at hot_size
        if len(hot_symbols) > hot_size:
            # Keep watchlist first, then highest-scored
            extra = hot_symbols - watchlist_symbols
            extra_list = list(extra)[: hot_size - len(watchlist_symbols)]
            hot_symbols = watchlist_symbols | set(extra_list)

        # Warm = active symbols not in hot, up to warm_size
        warm_symbols = {s for s in active_symbols - hot_symbols}
        warm_list = list(warm_symbols)[:warm_size]

        # Cold = rest of active not in hot or warm
        assigned = hot_symbols | set(warm_list)
        cold_list = [s for s in active_symbols if s not in assigned]

        # --- Persist tier assignments ---
        assignments: dict[str, str | None] = {}
        for sym in hot_symbols:
            assignments[sym] = "hot"
        for sym in warm_list:
            assignments[sym] = "warm"
        for sym in cold_list:
            assignments[sym] = "cold"
        self.repository.bulk_set_catalog_tier(assignments)

        # --- Invalidate caches ---
        _catalog.clear_caches()
        UniverseLoader._cache = None
        UniverseLoader._cache_signature = None

        return {
            "hot": len(hot_symbols),
            "warm": len(warm_list),
            "cold": len(cold_list),
            "total_active": len(active_symbols),
        }

    def _take_funds_home(self, profile_id: str) -> dict[str, str]:
        """Funds are ranked on the exchange where the person buys: {listing left out: the one at home}. A listing at
        home counts only once it has a price, so a dead ticker never takes the place of a live one. Never raises."""
        stored = self.repository.get_profile(profile_id)
        if stored is None:
            return {}
        try:
            home = listings.home_exchange(stored[0].country)
            asked = answered = 0
            moved: dict[str, str] = {}
            if home:
                followed = {e.symbol.upper() for e in self.repository.get_watchlist(profile_id)}
                known = set(self.repository.get_curated_symbols())
                found = listings.at_home(load_catalog(), known, home, stored[0].base_currency, followed)
                symbols = [a.symbol for a, _ in found]
                missing = set(symbols) - self.repository.get_latest_price_snapshots_as_dicts(symbols).keys()
                asked, answered = len(missing), self._fetch_prices(sorted(missing)) if missing else 0
                priced = self.repository.get_latest_price_snapshots_as_dicts(symbols).keys()
                for asset, others in found:
                    if asset.symbol not in priced and asset.symbol.upper() not in followed:
                        continue
                    if asset.symbol not in known:
                        self.repository.bulk_upsert_catalog([(asset, listings.SOURCE, [])])
                        self.repository.mark_catalog_verified(asset.symbol)
                    self.repository.share_index_memberships(asset.symbol, others)
                    moved |= dict.fromkeys(others, asset.symbol)
            if not asked or answered:  # else Yahoo did not answer: the next cycle tries again
                self.repository.save_settings({_HOME: home or ""})
            return moved
        except Exception:
            logger.warning("Funds stay on the exchanges of the built-in lists", exc_info=True)
            return {}

    def _refresh_tier(self, tier: str, profile_id: str = DEFAULT_PROFILE_ID) -> None:
        """Fetch live quotes for a single tier and persist the prices.

        Does NOT build recommendations or fire alerts — only updates stored prices
        so the hot monitoring cycle can serve up-to-date cached quotes for this tier.
        """
        stored_profile = self.repository.get_profile(profile_id)
        if stored_profile is None:
            return
        profile, _ = stored_profile
        summary = self.discovery_service.get_summary(
            profile, live_tiers={tier}, repo=self.repository
        )
        self._persist_prices(summary.candidates)

    def refresh_warm_tier(self, profile_id: str = DEFAULT_PROFILE_ID) -> None:
        """Daily price refresh for warm-tier symbols (04:00)."""
        self._refresh_tier("warm", profile_id)

    def refresh_cold_tier(self, profile_id: str = DEFAULT_PROFILE_ID) -> None:
        """Weekly price refresh for cold-tier symbols (Sunday 03:00)."""
        self._refresh_tier("cold", profile_id)

    def prepare_first_start(self) -> None:
        """Make a new or updated installation usable: unpack the wide list, load the built-in asset
        lists when the catalog is empty or the lists have changed (corrected fees and names), and
        fetch a price for active assets that never had one. Runs at every start, but costs next to
        nothing once all are there. Never raises."""
        listings.prepare()
        try:
            stamp = UniverseLoader().content_stamp()
            if self.repository.catalog_size()[0] == 0 or self.repository.get_setting(_LISTS_STAMP) != stamp:
                self._seed_built_in_lists()
                self.repository.save_settings({_LISTS_STAMP: stamp})
        except Exception:
            logger.warning("Built-in asset lists not loaded", exc_info=True)
        listings.fill_isins(self.repository)
        try:
            self._fetch_missing_prices()
        except Exception:
            logger.warning("First prices not fetched; the scheduled refreshes will", exc_info=True)

    def _seed_built_in_lists(self) -> None:
        import sys
        from pathlib import Path
        scripts_dir = str(Path(__file__).parent.parent.parent.parent / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from build_catalog import build
        build(self.repository, include_web=False)
        self.repository.retire_curated(keep={a.symbol for a in UniverseLoader().load()})
        self.recompute_active_universe()

    def _fetch_missing_prices(self) -> None:
        symbols = [a.symbol for a in self.repository.load_active_catalog()]
        priced = self.repository.get_latest_price_snapshots_as_dicts(symbols)
        missing = [s for s in symbols if s not in priced]
        if missing:
            self._fetch_prices(missing)

    def _fetch_prices(self, symbols: list[str]) -> int:
        """Fetch and store today's price of each symbol. Returns how many got one."""
        from investapp.services.app_settings import AppSettingsService

        provider = AppSettingsService(self.repository).get("market_provider")
        stack = self.discovery_service.provider_registry.resolve(provider)
        quotes = stack.quote_provider.fetch_quotes(symbols)
        today_iso = datetime.now(UTC).date().isoformat()
        return self.repository.bulk_save_price_snapshots([
            {
                "symbol": symbol,
                "recorded_at": today_iso,
                "price": q.latest_price,
                "price_currency": q.price_currency or "USD",
                "change_percent": q.price_change_percent,
                "data_source": q.source,
            }
            for symbol, q in quotes.items() if q.latest_price is not None
        ])

    def run_catalog_build(self) -> dict:
        """Weekly catalog rebuild: CSV seed + Wikipedia + SEC EDGAR (Saturday 02:00)."""
        import sys
        from pathlib import Path
        scripts_dir = str(Path(__file__).parent.parent.parent.parent / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from build_catalog import build
        total = build(self.repository, include_web=True)
        verified, active = self.repository.catalog_size()
        logger.info(
            "run_catalog_build: upserted=%d verified=%d active=%d",
            total, verified, active,
        )
        return {"upserted": total, "verified": verified, "active": active}

    def run_catalog_verify(self, batch_size: int = 200) -> dict:
        """Batch-verify unverified catalog symbols via Yahoo Finance (every 2 h)."""
        import sys
        from pathlib import Path
        scripts_dir = str(Path(__file__).parent.parent.parent.parent / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from verify_catalog_batch import verify_batch
        return verify_batch(self.repository, batch_size=batch_size)

    def _build_dedupe_key(self, profile_id: str, alert: AlertPreview) -> str:
        day_bucket = datetime.now(UTC).date().isoformat()
        # Fingerprint on title + severity only — message contains volatile prices
        # that change every cycle and would defeat per-day deduplication.
        fingerprint = hashlib.sha1(
            f"{alert.title}|{alert.severity}".encode()
        ).hexdigest()[:16]
        return f"{profile_id}:{day_bucket}:{fingerprint}"

    def build_digest_preview(self, profile_id: str = DEFAULT_PROFILE_ID):
        stored_profile = self.repository.get_profile(profile_id)
        if stored_profile is None:
            return None

        profile, _updated_at = stored_profile
        snapshots = self.repository.list_recommendation_snapshots(profile_id=profile_id, limit=2)
        snapshot = snapshots[0] if snapshots else None
        previous_snapshot = snapshots[1] if len(snapshots) > 1 else None
        alerts = self.repository.list_alerts(limit=8, profile_id=profile_id, hours=48)

        # Build monitoring board from stored snapshot — no network calls.
        monitoring_board = None
        if snapshot is not None:
            monitoring_board = self.monitoring_board_service.build_board_from_snapshot(snapshot)

        # Fetch cached news (uses in-memory cache; fast after first cycle).
        top_symbols = [r.candidate.symbol for r in (snapshot.recommendations if snapshot else [])]
        news_items = self.news_service.fetch_all(top_symbols[:6])

        return self.notification_service.build_daily_digest(
            profile=profile,
            snapshot=snapshot,
            alerts=alerts,
            previous_snapshot=previous_snapshot,
            monitoring_board=monitoring_board,
            profile_id=profile_id,
            news_items=news_items,
        )

    def build_monitoring_board(self, profile_id: str = DEFAULT_PROFILE_ID):
        stored_profile = self.repository.get_profile(profile_id)
        if stored_profile is None:
            return None

        profile, _updated_at = stored_profile
        profile_summary = self.profile_service.summarize_fit(profile)
        discovery_summary = self.discovery_service.get_summary(profile)
        return self.monitoring_board_service.build_board(
            profile=profile,
            profile_summary=profile_summary,
            discovery_summary=discovery_summary,
        )

    def build_monitoring_spotlight_preview(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> MonitoringSpotlightResponse:
        stored_profile = self.repository.get_profile(profile_id)
        if stored_profile is None:
            return MonitoringSpotlightResponse(spotlight=None)

        profile, _updated_at = stored_profile

        # Use stored snapshot to avoid a network call for the spotlight preview.
        snapshots = self.repository.list_recommendation_snapshots(profile_id=profile_id, limit=1)
        if snapshots:
            board = self.monitoring_board_service.build_board_from_snapshot(snapshots[0])
            top_symbol = snapshots[0].recommendations[0].candidate.symbol if snapshots[0].recommendations else None
        else:
            board = None
            top_symbol = None

        news_items = self.news_service.fetch_all([top_symbol] if top_symbol else [])

        return self.notification_service.build_monitoring_spotlight(
            profile=profile,
            monitoring_board=board,
            profile_id=profile_id,
            news_items=news_items,
        )

    def run_daily_digest_delivery(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> DigestDeliveryResult:
        job_run_id = self.repository.start_job_run("daily_digest")

        try:
            stored_profile = self.repository.get_profile(profile_id)
            if stored_profile is None:
                result = DigestDeliveryResult(
                    status="skipped",
                    profile_id=profile_id,
                    message="No saved profile is available for digest delivery yet.",
                )
                self.repository.finish_job_run(
                    job_run_id=job_run_id,
                    status="skipped",
                    result=result.model_dump(mode="json"),
                )
                return result

            profile, _updated_at = stored_profile
            digest = self.build_digest_preview(profile_id)
            if digest is None:
                result = DigestDeliveryResult(
                    status="skipped",
                    profile_id=profile_id,
                    message="No digest could be built yet.",
                )
                self.repository.finish_job_run(
                    job_run_id=job_run_id,
                    status="skipped",
                    result=result.model_dump(mode="json"),
                )
                return result

            delivery_result = self.notification_service.deliver_daily_digest(
                profile=profile,
                digest=digest,
                profile_id=profile_id,
            )
            self.repository.finish_job_run(
                job_run_id=job_run_id,
                status="success" if delivery_result.status == "completed" else "skipped",
                result=delivery_result.model_dump(mode="json"),
            )
            return delivery_result
        except Exception as exc:
            self.repository.finish_job_run(
                job_run_id=job_run_id,
                status="failed",
                error_message=str(exc),
            )
            raise

    def run_monitoring_spotlight_delivery(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> SpotlightDeliveryResult:
        job_run_id = self.repository.start_job_run("monitoring_spotlight")

        try:
            stored_profile = self.repository.get_profile(profile_id)
            if stored_profile is None:
                result = SpotlightDeliveryResult(
                    status="skipped",
                    profile_id=profile_id,
                    message="No saved profile is available for spotlight delivery yet.",
                )
                self.repository.finish_job_run(
                    job_run_id=job_run_id,
                    status="skipped",
                    result=result.model_dump(mode="json"),
                )
                return result

            profile, _updated_at = stored_profile
            spotlight = self.build_monitoring_spotlight_preview(profile_id).spotlight
            result = self.notification_service.deliver_telegram_spotlight(
                profile=profile,
                spotlight=spotlight,
                profile_id=profile_id,
            )
            self.repository.finish_job_run(
                job_run_id=job_run_id,
                status="success" if result.delivery_sent else "skipped",
                result=result.model_dump(mode="json"),
            )
            return result
        except Exception as exc:
            self.repository.finish_job_run(
                job_run_id=job_run_id,
                status="failed",
                error_message=str(exc),
            )
            raise
