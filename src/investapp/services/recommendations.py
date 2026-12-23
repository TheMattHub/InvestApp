from dataclasses import dataclass

from investapp.models import (
    AssetCandidate,
    InvestmentHorizon,
    InvestmentObjective,
    InvestmentStrategy,
    InvestmentStrategySignal,
    NewsItem,
    PortfolioAllocationContext,
    ProfileFitSummary,
    QuantSignalSet,
    Recommendation,
    RiskTolerance,
    TradingStyle,
    TrendContext,
    UserProfile,
)
from investapp.services import exclusions
from investapp.services.platforms import TradingPlatformService

RISK_ORDER = {
    RiskTolerance.conservative: 0,
    RiskTolerance.balanced: 1,
    RiskTolerance.growth: 2,
    RiskTolerance.aggressive: 3,
}

# Quant signals nudge the fast ranking by at most this many points either way:
# well below region (+14) / primary sector (+12) so they refine, never override, profile fit.
QUANT_MAX_POINTS = 8


@dataclass(frozen=True)
class _ScoringConfig:
    momentum_pts: int                   # max pts from intraday price change
    dip_bonus_pts: int                  # pts awarded for −3% to −10% dip
    dip_penalty_pts: int                # pts deducted for >−20% crash
    above_high_pts: int                 # pts for trading above 30-day high
    news_pos_pts: int                   # pts for positive news flow
    news_neg_pts: int                   # pts deducted for negative news flow
    min_score: int                      # minimum score to include in results
    trend_low_bonus_pts: int            # pts when price near N-day low (cycle entry signal)
    trend_high_penalty_pts: int         # pts deducted when near N-day high (0 for long-term)
    trend_divergence_pts: int           # pts for news-trend divergence (0 for long-term)
    sustained_downtrend_penalty_pts: int  # extra penalty when downtrend not near low


_STYLE_CONFIG: dict[TradingStyle, _ScoringConfig] = {
    TradingStyle.active_trader: _ScoringConfig(
        momentum_pts=6,
        dip_bonus_pts=10,
        dip_penalty_pts=7,
        above_high_pts=4,
        news_pos_pts=6,
        news_neg_pts=6,
        min_score=35,
        trend_low_bonus_pts=6,
        trend_high_penalty_pts=7,
        trend_divergence_pts=3,
        sustained_downtrend_penalty_pts=2,
    ),
    TradingStyle.long_term_investor: _ScoringConfig(
        momentum_pts=0,       # daily noise is irrelevant for buy-and-hold
        dip_bonus_pts=2,      # entry timing barely matters over a 10-year horizon
        dip_penalty_pts=3,    # only flag really severe drawdowns
        above_high_pts=1,
        news_pos_pts=0,       # positive headlines don't change fundamentals
        news_neg_pts=3,       # but negative news (fraud, recall, downgrade) still matters
        min_score=45,         # only high-confidence profile fits make the cut
        trend_low_bonus_pts=2,
        trend_high_penalty_pts=0,   # 20-day high is noise over a 10-year horizon
        trend_divergence_pts=0,     # short-term news flow doesn't change fundamentals
        sustained_downtrend_penalty_pts=6,  # structural weakness matters more for LT
    ),
}


class RecommendationService:
    def __init__(self) -> None:
        self.trading_platform_service = TradingPlatformService()

    def build_recommendations(
        self,
        profile: UserProfile,
        profile_summary: ProfileFitSummary,
        candidates: list[AssetCandidate],
        limit: int | None = 5,
        news_items: list[NewsItem] | None = None,
        price_positions: dict[str, float] | None = None,
        portfolio_context: PortfolioAllocationContext | None = None,
        trend_contexts: dict[str, TrendContext] | None = None,
        quant_signals: dict[str, QuantSignalSet] | None = None,
    ) -> list[Recommendation]:
        """Score and rank candidates.

        price_positions: symbol → pct deviation from 30-day high (negative = below high).
        news_items: current news cycle items used for a small sentiment nudge.
        portfolio_context: when provided, boosts underweight and penalises overweight categories.
        trend_contexts: symbol → TrendContext computed from accumulated price history.
        """
        cfg = _STYLE_CONFIG[profile.trading_style]
        news_by_symbol: dict[str, list[NewsItem]] = {}
        for item in (news_items or []):
            for sym in item.symbols:
                news_by_symbol.setdefault(sym.upper(), []).append(item)

        scored: list[Recommendation] = []
        for candidate in candidates:
            dip_pct = (price_positions or {}).get(candidate.symbol.upper())
            symbol_news = news_by_symbol.get(candidate.symbol.upper(), [])
            trend_ctx = (trend_contexts or {}).get(candidate.symbol.upper())
            quant = (quant_signals or {}).get(candidate.symbol.upper())
            score, reasons = self._score_candidate(
                profile, profile_summary, candidate, dip_pct, symbol_news, cfg,
                portfolio_context, trend_ctx, quant,
            )
            if score < cfg.min_score:
                continue

            scored.append(
                Recommendation(
                    candidate=candidate,
                    match_score=max(0, min(score, 100)),
                    portfolio_role=self._infer_portfolio_role(candidate, profile_summary),
                    reasons=reasons,
                    platform_availability=self.trading_platform_service.build_availability(
                        profile,
                        candidate,
                    ),
                    trend_context=trend_ctx,
                    quant_signals=quant,
                    investment_strategy=self._compute_investment_strategy(
                        profile, candidate, trend_ctx
                    ),
                )
            )

        scored.sort(
            key=lambda item: (
                # A watched asset the user may not buy is still followed, but never a top pick.
                item.platform_availability.status == "restricted",
                -item.match_score,
                item.candidate.asset_type,
                item.candidate.name,
            )
        )
        if limit is None:
            return scored
        return scored[:limit]

    def _score_candidate(
        self,
        profile: UserProfile,
        profile_summary: ProfileFitSummary,
        candidate: AssetCandidate,
        dip_pct: float | None = None,
        symbol_news: list[NewsItem] | None = None,
        cfg: _ScoringConfig | None = None,
        portfolio_context: PortfolioAllocationContext | None = None,
        trend_context: TrendContext | None = None,
        quant: QuantSignalSet | None = None,
    ) -> tuple[int, list[str]]:
        if cfg is None:
            cfg = _STYLE_CONFIG[profile.trading_style]
        score = 30
        reasons: list[str] = []
        target_risk = profile_summary.suitability_assessment.recommended_risk_tolerance

        if candidate.asset_type in profile.preferred_assets:
            score += 18
            reasons.append(f"Matches preferred asset type: {candidate.asset_type}.")

        if not profile.preferred_regions or set(profile.preferred_regions) & set(candidate.regions):
            score += 14
            reasons.append("Geographic exposure fits the target region preferences.")

        sector_overlap = set(profile.preferred_sectors) & set(candidate.sectors)
        if sector_overlap:
            # Primary sector (sectors[0]) is the canonical domain; the rest are
            # cross-cutting tags. A primary match earns full credit; a match
            # only on a cross-tag earns half, so cross-tagging helps an item
            # survive screening without artificially inflating its rank.
            primary_sector = candidate.sectors[0] if candidate.sectors else None
            if primary_sector in profile.preferred_sectors:
                score += 12
                reasons.append(f"Matches primary sector: {primary_sector}.")
            else:
                score += 6
                reasons.append(
                    f"Matches secondary sector tag: {', '.join(sorted(sector_overlap))}."
                )

        excluded_overlap = exclusions.matches(profile, candidate)
        if excluded_overlap:
            score -= 25
            reasons.append(
                f"Conflicts with what you left out: {', '.join(excluded_overlap)}."
            )

        risk_distance = abs(RISK_ORDER[target_risk] - RISK_ORDER[candidate.risk_level])
        risk_bonus = {0: 18, 1: 10, 2: 2}.get(risk_distance, -10)
        score += risk_bonus
        if risk_bonus > 0:
            reasons.append("Risk level is compatible with the questionnaire-based plan.")
        else:
            reasons.append("Risk level is likely too aggressive for the current suitability plan.")

        objective_hits = self._objective_hits(profile, candidate)
        if objective_hits:
            score += min(18, objective_hits * 6)
            reasons.append("Supports at least one of the user's investment objectives.")

        if profile.esg_preference and "esg" in candidate.themes:
            score += 8
            reasons.append("Aligned with the user's ESG preference.")

        if profile.dividend_preference and "income" in candidate.themes:
            score += 8
            reasons.append("Fits the user's income and dividend preference.")

        if profile.suitability_profile.needs_portfolio_income and (
            "income" in candidate.themes or candidate.asset_type == "bond"
        ):
            score += 6
            reasons.append("Supports the portfolio income requirement from the suitability questionnaire.")

        # --- TER cost signal ---
        if candidate.ter_pct is not None:
            if candidate.ter_pct <= 0.10:
                score += 6
                reasons.append(f"Very low cost (TER {candidate.ter_pct:.2f}%) — minimal drag on long-term returns.")
            elif candidate.ter_pct <= 0.30:
                score += 2
                reasons.append(f"Reasonable cost (TER {candidate.ter_pct:.2f}%).")
            elif candidate.ter_pct > 0.50:
                score -= 5
                reasons.append(f"Higher cost (TER {candidate.ter_pct:.2f}%) — monitor fee impact on net returns.")

        # --- Intraday momentum ---
        if cfg.momentum_pts > 0 and candidate.price_change_percent is not None:
            if candidate.price_change_percent > 1.5:
                score += cfg.momentum_pts
                reasons.append(
                    f"Positive intraday momentum: +{candidate.price_change_percent:.1f}%."
                )
            elif candidate.price_change_percent < -2.5:
                score -= cfg.momentum_pts
                reasons.append(
                    f"Weak intraday momentum: {candidate.price_change_percent:.1f}%."
                )

        # --- Dip-from-30-day-peak signal ---
        if dip_pct is not None:
            if -10.0 <= dip_pct <= -3.0:
                score += cfg.dip_bonus_pts
                reasons.append(
                    f"Pulled back {abs(dip_pct):.1f}% from its 30-day high — potential entry point."
                )
            elif dip_pct < -20.0:
                score -= cfg.dip_penalty_pts
                reasons.append(
                    f"Down {abs(dip_pct):.1f}% from its 30-day high — elevated downside risk."
                )
            elif dip_pct > 5.0 and cfg.above_high_pts > 0:
                score += cfg.above_high_pts
                reasons.append("Trading above its 30-day high — strong recent momentum.")

        # --- News sentiment signal ---
        if symbol_news:
            pos = sum(1 for n in symbol_news if n.sentiment == "positive")
            neg = sum(1 for n in symbol_news if n.sentiment == "negative")
            if pos > neg and cfg.news_pos_pts > 0:
                score += cfg.news_pos_pts
                reasons.append("Recent news flow is broadly positive for this asset.")
            elif neg > pos and cfg.news_neg_pts > 0:
                score -= cfg.news_neg_pts
                reasons.append("Recent news flow raises caution for this asset.")

        # --- Portfolio allocation context ---
        if portfolio_context is not None and portfolio_context.total_value > 0:
            total_boost = 0
            total_penalty = 0

            # Region diversification
            for region in candidate.regions:
                w = portfolio_context.region_weights.get(region, 0.0)
                if w < portfolio_context.underweight_threshold:
                    if total_boost < 12:
                        boost = min(8, 12 - total_boost)
                        total_boost += boost
                        score += boost
                        reasons.append(
                            f"Your portfolio is underweight in {region} — this adds needed diversification."
                        )
                elif w > portfolio_context.overweight_threshold_region:
                    if total_penalty < 20:
                        penalty = min(10, 20 - total_penalty)
                        total_penalty += penalty
                        score -= penalty
                        reasons.append(
                            f"Your portfolio is already overweight in {region} — adding more increases concentration."
                        )

            # Asset type diversification
            at_weight = portfolio_context.asset_type_weights.get(candidate.asset_type, 0.0)
            if at_weight < portfolio_context.underweight_threshold:
                if total_boost < 12:
                    boost = min(8, 12 - total_boost)
                    total_boost += boost
                    score += boost
                    reasons.append(
                        f"Your portfolio is underweight in {candidate.asset_type}s — this fills a gap."
                    )
            elif at_weight > portfolio_context.overweight_threshold_asset_type:
                if total_penalty < 20:
                    penalty = min(10, 20 - total_penalty)
                    total_penalty += penalty
                    score -= penalty
                    reasons.append(
                        f"Your portfolio is already overweight in {candidate.asset_type}s."
                    )

        # --- Trend / value cycle signal ---
        if trend_context is not None and trend_context.position_in_cycle is not None:
            pos = trend_context.position_in_cycle

            if pos < 0.30:
                score += cfg.trend_low_bonus_pts
                reasons.append(
                    f"Price near its {trend_context.days_of_data}-day low "
                    f"({pos:.0%} of range) — potential entry opportunity."
                )
            elif pos > 0.75 and cfg.trend_high_penalty_pts > 0:
                score -= cfg.trend_high_penalty_pts
                reasons.append(
                    f"Price near its {trend_context.days_of_data}-day high "
                    f"({pos:.0%} of range) — consider waiting for a pullback."
                )
                if trend_context.trend == "uptrend":
                    score -= 3
                    reasons.append(
                        "Uptrend extended near recent high — elevated short-term reversal risk."
                    )
            elif pos > 0.75 and cfg.trend_high_penalty_pts == 0:
                reasons.append(
                    f"Near recent high ({pos:.0%} of {trend_context.days_of_data}-day range) "
                    f"— for long-term positions, consider PAC to smooth entry timing."
                )

            # Sustained structural downtrend penalty (matters more for long-term investors).
            if trend_context.trend == "downtrend" and pos > 0.40:
                score -= cfg.sustained_downtrend_penalty_pts
                reasons.append(
                    "Sustained downtrend not near a low — possible structural weakness; "
                    "monitor before committing capital."
                )

            # News-trend divergence (only meaningful for active traders).
            if cfg.trend_divergence_pts > 0 and symbol_news:
                pos_count = sum(1 for n in symbol_news if n.sentiment == "positive")
                neg_count = sum(1 for n in symbol_news if n.sentiment == "negative")
                if trend_context.trend == "uptrend" and neg_count > pos_count:
                    score -= cfg.trend_divergence_pts
                    reasons.append(
                        "Negative news may interrupt the current uptrend — monitor closely."
                    )
                elif trend_context.trend == "downtrend" and pos_count > neg_count:
                    score += cfg.trend_divergence_pts
                    reasons.append(
                        "Positive news flow against the current downtrend — potential reversal forming."
                    )

        # --- Quant signals (momentum / quality / value) ---
        if quant is not None and quant.composite is not None:
            score += round(quant.composite * QUANT_MAX_POINTS)
            reasons.extend(sig.reason for sig in quant.signals if sig.conviction is not None)

        return score, reasons

    def _compute_investment_strategy(
        self,
        profile: UserProfile,
        candidate: AssetCandidate,
        trend_context: TrendContext | None,
    ) -> InvestmentStrategy | None:
        has_lump_sum = profile.lump_sum_amount > 0
        has_pac      = profile.monthly_budget > 0

        if not has_lump_sum and not has_pac:
            return None

        is_volatile  = candidate.risk_level in {RiskTolerance.growth, RiskTolerance.aggressive}
        is_long_term = profile.investment_horizon == InvestmentHorizon.long

        pos   = trend_context.position_in_cycle if trend_context else None
        trend = trend_context.trend if trend_context else "unknown"

        # Sustained downtrend not near bottom → wait.
        if trend == "downtrend" and (pos is None or pos > 0.40):
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.wait,
                rationale=(
                    "Asset is in a sustained downtrend — wait for trend reversal "
                    "before deploying capital."
                ),
            )

        # Near high on volatile asset → PAC or wait.
        if pos is not None and pos > 0.75 and is_volatile:
            if has_pac:
                return InvestmentStrategy(
                    signal=InvestmentStrategySignal.pac,
                    rationale=(
                        "Near recent high on a volatile asset — start a PAC to average "
                        "your entry price over time rather than committing all at once."
                    ),
                )
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.wait,
                rationale=(
                    "Near recent high on a volatile asset and no monthly budget available "
                    "— wait for a better entry."
                ),
            )

        # Near high on stable asset + lump sum available → lump sum is fine.
        if pos is not None and pos > 0.75 and not is_volatile and has_lump_sum:
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.lump_sum,
                rationale=(
                    "Near recent high, but stable asset and long-term horizon "
                    "make entry timing less critical."
                ),
            )

        # Near low (good entry) → prefer lump sum, supplement with PAC.
        if pos is not None and pos < 0.30 and trend != "downtrend":
            if has_lump_sum and has_pac and is_long_term:
                return InvestmentStrategy(
                    signal=InvestmentStrategySignal.hybrid,
                    suggested_lump_sum_pct=60.0,
                    rationale=(
                        "Near cycle low: deploy 60% of your lump sum now to capture the entry, "
                        "then continue PAC contributions monthly."
                    ),
                )
            if has_lump_sum:
                return InvestmentStrategy(
                    signal=InvestmentStrategySignal.lump_sum,
                    rationale=(
                        "Near cycle low and not in downtrend: favourable conditions "
                        "to deploy your lump sum."
                    ),
                )
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.pac,
                rationale=(
                    "Near cycle low: start PAC contributions now for a strong "
                    "long-term cost basis."
                ),
            )

        # Volatile + long-term + both funding sources → hybrid.
        if is_volatile and is_long_term and has_lump_sum and has_pac:
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.hybrid,
                suggested_lump_sum_pct=40.0,
                rationale=(
                    "Volatile growth asset and long investment horizon: invest 40% of your "
                    "lump sum now and spread the rest via monthly PAC to reduce timing risk."
                ),
            )

        # Volatile + only PAC → PAC.
        if is_volatile and has_pac:
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.pac,
                rationale=(
                    "Volatile asset: regular PAC contributions reduce entry-price risk "
                    "through cost averaging."
                ),
            )

        # Stable + lump sum → lump sum.
        if not is_volatile and has_lump_sum:
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.lump_sum,
                rationale="Stable, lower-volatility asset — lump sum investment is appropriate.",
            )

        # Fallback.
        if has_pac:
            return InvestmentStrategy(
                signal=InvestmentStrategySignal.pac,
                rationale="Regular PAC contributions are suitable for steady portfolio building.",
            )
        return InvestmentStrategy(
            signal=InvestmentStrategySignal.lump_sum,
            rationale="Deploy your available lump sum when entry conditions are aligned.",
        )

    def _objective_hits(self, profile: UserProfile, candidate: AssetCandidate) -> int:
        objective_map = {
            InvestmentObjective.wealth_growth: {"growth", "innovation", "trend"},
            InvestmentObjective.income: {"income", "cash-flow"},
            InvestmentObjective.capital_preservation: {"stability", "capital-preservation"},
            InvestmentObjective.diversification: {"diversification", "core"},
            InvestmentObjective.inflation_protection: {"inflation-protection"},
        }

        return sum(
            1
            for objective in profile.objectives
            if objective_map[objective] & set(candidate.themes)
        )

    def _infer_portfolio_role(
        self,
        candidate: AssetCandidate,
        profile_summary: ProfileFitSummary,
    ) -> str:
        core_sleeves = {slice_.sleeve for slice_ in profile_summary.core_allocations}

        if "core" in candidate.themes and "global_equities" in core_sleeves:
            return "Core allocation candidate"
        if "income" in candidate.themes or candidate.asset_type == "bond":
            return "Stability or income sleeve"
        if "growth" in candidate.themes or "innovation" in candidate.themes:
            return "Satellite growth idea"
        return "Diversifier or watchlist candidate"
