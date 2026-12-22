from investapp.models import DiscoverySummary, UserProfile
from investapp.services.app_settings import AppSettingsService
from investapp.services.macro import MacroService
from investapp.services.providers import ProviderRegistry, ScreeningEngine


class DiscoveryService:
    """Returns screened candidate assets, provider metadata, and macro context."""

    def __init__(self) -> None:
        self.provider_registry = ProviderRegistry()
        self.screening_engine = ScreeningEngine()
        self.macro_service = MacroService()

    def get_summary(
        self,
        profile: UserProfile | None = None,
        *,
        live_tiers: set[str] | None = None,
        repo=None,
    ) -> DiscoverySummary:
        provider_name = AppSettingsService().get("market_provider")
        stack = self.provider_registry.resolve(provider_name)
        summary = self.screening_engine.build_summary(
            stack, profile=profile, repo=repo, live_tiers=live_tiers
        )

        # live_tiers=set() asks for stored data only (page loads), so macro must not block either.
        stored_only = live_tiers is not None and not live_tiers
        macro_context = self.macro_service.latest() if stored_only else self.macro_service.get_context()

        return DiscoverySummary(
            provider_status=summary.provider_status,
            universe_size=summary.universe_size,
            screened_count=summary.screened_count,
            quote_coverage_count=summary.quote_coverage_count,
            top_movers=summary.top_movers,
            candidates=summary.candidates,
            macro_context=macro_context,
        )

    def list_candidates(
        self,
        profile: UserProfile | None = None,
        *,
        live_tiers: set[str] | None = None,
        repo=None,
    ):
        return self.get_summary(profile=profile, live_tiers=live_tiers, repo=repo).candidates
