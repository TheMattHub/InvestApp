import re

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


# EU, EEA and UK, as people type them: English name, local name, ISO code.
_PRIIPS_COUNTRIES = frozenset("""
austria,österreich,at,belgium,belgique,belgië,be,bulgaria,bg,croatia,hrvatska,hr,cyprus,cy,
czechia,czech republic,česko,cz,denmark,danmark,dk,estonia,eesti,ee,finland,suomi,fi,france,fr,
germany,deutschland,de,greece,gr,el,hungary,magyarország,hu,ireland,ie,italy,italia,it,
latvia,latvija,lv,lithuania,lietuva,lt,luxembourg,luxemburg,lu,malta,mt,netherlands,
the netherlands,nederland,nl,poland,polska,pl,portugal,pt,romania,românia,ro,slovakia,slovensko,
sk,slovenia,slovenija,si,spain,españa,es,sweden,sverige,se,iceland,ísland,is,liechtenstein,li,
norway,norge,no,united kingdom,great britain,england,scotland,wales,northern ireland,uk,gb
""".replace("\n", "").split(","))

# Brokers that take private clients only from the EU, EEA or UK, so they follow the rule for
# everyone. The other platforms also serve clients elsewhere, who may buy US ETFs.
_EU_UK_ONLY_PLATFORMS = frozenset(
    {"trade_republic", "scalable_capital", "fineco", "directa", "euromobiliare", "moneyfarm"})

NOT_SOLD_LABEL = (
    "Usually not sold to private investors in the EU and UK: US funds have no EU information "
    "sheet (KID). Look for a UCITS ETF on the same index."
)


def is_us_fund(symbol: str, isin: str | None, categories: list[str]) -> bool:
    """A US ETF or mutual fund. European ones in the lists carry an exchange suffix, a European ISIN or
    a Morningstar number (0P...)."""
    if "etf" not in categories and "fund" not in categories:
        return False
    if isin:
        return isin.upper().startswith("US")
    if "etf" in categories:
        return "." not in symbol or symbol.upper().endswith(".US")
    return re.fullmatch(r"[A-Z]{4}X(\.US)?", symbol.upper()) is not None  # how the US names mutual funds


def not_sold_to(
    profile: UserProfile, symbol: str, isin: str | None, categories: list[str]
) -> bool:
    """True when this person's brokers may not sell them this asset (PRIIPs rules): they live in
    the EU, EEA or UK, or every platform they use serves only those countries."""
    platforms = set(profile.trading_platforms)
    covered = profile.country.strip().casefold() in _PRIIPS_COUNTRIES or (
        bool(platforms) and platforms <= _EU_UK_ONLY_PLATFORMS)
    return covered and is_us_fund(symbol, isin, categories)


def candidate_not_sold(profile: UserProfile, c: AssetCandidate) -> bool:
    return not_sold_to(profile, c.symbol, c.isin, c.asset_categories or [c.asset_type])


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
        if candidate_not_sold(profile, candidate):
            return PlatformAvailability(
                status="restricted", label=NOT_SOLD_LABEL, supported_platforms=supported,
            )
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
