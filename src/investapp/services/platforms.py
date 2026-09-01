from investapp.models import AssetCandidate, PlatformAvailability, UserProfile

TRADING_PLATFORM_OPTIONS = [
    "degiro",
    "interactive_brokers",
    "fineco",
    "trading_212",
    "scalable_capital",
    "etoro",
    "trade_republic",
    "revolut",
    "xtb",
    "freedom24",
    "directa",
    "euromobiliare",
    "moneyfarm",
]


PLATFORM_LABELS = {
    "degiro": "DEGIRO",
    "interactive_brokers": "Interactive Brokers",
    "fineco": "Fineco",
    "trading_212": "Trading 212",
    "scalable_capital": "Scalable Capital",
    "etoro": "eToro",
    "trade_republic": "Trade Republic",
    "revolut": "Revolut",
    "xtb": "XTB",
    "freedom24": "Freedom24",
    "directa": "Directa",
    "euromobiliare": "Euromobiliare (CREDEM)",
    "moneyfarm": "Moneyfarm",
}


class TradingPlatformService:
    def label(self, platform_name: str) -> str:
        return PLATFORM_LABELS.get(platform_name, platform_name.replace("_", " ").title())

    def labels(self, platform_names: list[str]) -> list[str]:
        return [self.label(name) for name in platform_names]

    def build_availability(
        self,
        profile: UserProfile,
        candidate: AssetCandidate,
    ) -> PlatformAvailability:
        supported = list(dict.fromkeys(candidate.supported_platforms))
        user_platforms = list(dict.fromkeys(profile.trading_platforms))
        matched = [name for name in user_platforms if name in supported]

        if matched:
            return PlatformAvailability(
                status="available",
                label=f"Available on {', '.join(self.labels(matched))}",
                matched_platforms=matched,
                supported_platforms=supported,
            )

        if not user_platforms:
            if supported:
                return PlatformAvailability(
                    status="needs_profile",
                    label=(
                        "Add your trading platforms to verify broker availability. "
                        f"Catalog coverage includes {', '.join(self.labels(supported[:3]))}."
                    ),
                    matched_platforms=[],
                    supported_platforms=supported,
                )
            return PlatformAvailability(
                status="unknown",
                label="Add your trading platforms to verify broker availability.",
                matched_platforms=[],
                supported_platforms=[],
            )

        if supported:
            return PlatformAvailability(
                status="unavailable",
                label=(
                    "Not mapped on your selected platforms. "
                    f"Catalog coverage includes {', '.join(self.labels(supported[:3]))}."
                ),
                matched_platforms=[],
                supported_platforms=supported,
            )

        return PlatformAvailability(
            status="unknown",
            label="Platform availability is not mapped for this instrument yet.",
            matched_platforms=[],
            supported_platforms=[],
        )
