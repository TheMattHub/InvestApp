from datetime import UTC, date, datetime, timedelta
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class TradingStyle(str, Enum):
    long_term_investor = "long_term_investor"
    active_trader = "active_trader"


class RiskTolerance(str, Enum):
    conservative = "conservative"
    balanced = "balanced"
    growth = "growth"
    aggressive = "aggressive"


class InvestmentHorizon(str, Enum):
    short = "short"
    medium = "medium"
    long = "long"


class InvestmentObjective(str, Enum):
    wealth_growth = "wealth_growth"
    income = "income"
    capital_preservation = "capital_preservation"
    diversification = "diversification"
    inflation_protection = "inflation_protection"


class ExperienceLevel(str, Enum):
    beginner = "beginner"
    intermediate = "intermediate"
    advanced = "advanced"


class IncomeStability(str, Enum):
    variable = "variable"
    stable = "stable"
    very_stable = "very_stable"


class LiquidityNeed(str, Enum):
    high = "high"
    medium = "medium"
    low = "low"


class NotificationChannel(str, Enum):
    email = "email"
    telegram = "telegram"


class PlatformAvailability(BaseModel):
    status: str
    label: str
    matched_platforms: list[str] = Field(default_factory=list)
    supported_platforms: list[str] = Field(default_factory=list)


class SuitabilityProfile(BaseModel):
    investing_experience: ExperienceLevel = ExperienceLevel.intermediate
    income_stability: IncomeStability = IncomeStability.stable
    emergency_fund_months: int = Field(default=6, ge=0, le=36)
    liquidity_need: LiquidityNeed = LiquidityNeed.medium
    max_drawdown_comfort: int = Field(default=25, ge=0, le=100)
    needs_portfolio_income: bool = False


class NotificationPreferences(BaseModel):
    email_enabled: bool = False
    email_address: str | None = None
    telegram_enabled: bool = False
    telegram_chat_id: str | None = None
    daily_digest_enabled: bool = True
    instant_alerts_enabled: bool = True


_CURRENCY_WORDS = {"EURO": "EUR", "EUROS": "EUR", "€": "EUR", "$": "USD", "DOLLAR": "USD", "DOLLARS": "USD",
                   "£": "GBP", "POUND": "GBP", "POUNDS": "GBP"}


class UserProfile(BaseModel):
    display_name: str = Field(..., min_length=1)
    age_range: str = Field(..., min_length=2)
    country: str = "Italy"
    base_currency: str = "EUR"
    trading_style: TradingStyle = TradingStyle.long_term_investor
    lump_sum_amount: float = Field(default=0.0, ge=0)
    monthly_budget: float = Field(default=0.0, ge=0)
    risk_tolerance: RiskTolerance
    investment_horizon: InvestmentHorizon
    objectives: list[InvestmentObjective] = Field(default_factory=list)
    preferred_regions: list[str] = Field(default_factory=list)
    preferred_sectors: list[str] = Field(default_factory=list)
    excluded_sectors: list[str] = Field(default_factory=list)
    preferred_assets: list[str] = Field(
        default_factory=lambda: ["etf", "stock", "bond", "index"]
    )
    trading_platforms: list[str] = Field(default_factory=list)
    max_ter_pct: float | None = None  # Hard cap on TER; None = no filter
    dividend_preference: bool = False
    esg_preference: bool = False
    suitability_profile: SuitabilityProfile = Field(default_factory=SuitabilityProfile)
    notification_preferences: NotificationPreferences = Field(
        default_factory=NotificationPreferences
    )

    @field_validator("base_currency")
    @classmethod
    def _as_code(cls, value: str) -> str:
        """"euro" or "eur " would find no exchange rate, and every holding would drop out of the totals."""
        code = value.strip().upper()
        return _CURRENCY_WORDS.get(code, code)


class AllocationSlice(BaseModel):
    sleeve: str
    target_weight: int = Field(..., ge=0, le=100)
    rationale: str


class SuitabilityAssessment(BaseModel):
    risk_capacity_score: int = Field(..., ge=0, le=100)
    recommended_risk_tolerance: RiskTolerance
    liquidity_posture: str
    notes: list[str] = Field(default_factory=list)


class ProfileFitSummary(BaseModel):
    investor_style: str
    suitability_assessment: SuitabilityAssessment
    core_allocations: list[AllocationSlice]
    satellite_allocations: list[AllocationSlice]
    watchlist_themes: list[str]
    recommended_channels: list[str]


class NewsItem(BaseModel):
    title: str
    summary: str
    url: str
    published_at: str
    symbols: list[str] = Field(default_factory=list)
    sentiment: str = "neutral"  # "positive", "negative", "neutral"
    source: str = "yahoo_rss"


class NewsCategory(BaseModel):
    id: str
    label: str
    icon: str
    items: list[NewsItem]


class CategorizedNewsResponse(BaseModel):
    categories: list[NewsCategory]
    unavailable: bool = False  # the source did not answer, so an empty list says nothing
    generated_at: str
    total_count: int


class AssetCandidate(BaseModel):
    asset_id: str
    symbol: str
    name: str
    asset_type: str
    regions: list[str]
    sectors: list[str]
    risk_level: RiskTolerance
    themes: list[str] = Field(default_factory=list)
    notes: str
    isin: str | None = None
    ter_pct: float | None = None  # Total Expense Ratio in percent (e.g. 0.07 = 0.07%)
    latest_price: float | None = None
    price_currency: str | None = None
    price_change_percent: float | None = None
    data_source: str = "demo"
    supported_platforms: list[str] = Field(default_factory=list)
    asset_categories: list[str] = Field(default_factory=list)


class ProviderStatus(BaseModel):
    provider_name: str
    quote_source: str
    screening_source: str
    mode: str
    fallback_used: bool = False
    notes: list[str] = Field(default_factory=list)
    consistency_issues: list[str] = Field(default_factory=list)
    active_sources: list[str] = Field(default_factory=list)


class MacroDataPoint(BaseModel):
    name: str
    value: str
    date: str
    unit: str
    source: str


class MarketMover(BaseModel):
    symbol: str
    name: str
    move_percent: float
    direction: str


class DiscoverySummary(BaseModel):
    provider_status: ProviderStatus
    universe_size: int = Field(..., ge=0)
    screened_count: int = Field(..., ge=0)
    quote_coverage_count: int = Field(..., ge=0)
    top_movers: list[MarketMover] = Field(default_factory=list)
    candidates: list[AssetCandidate] = Field(default_factory=list)
    macro_context: list[MacroDataPoint] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Trend & value cycle
# ---------------------------------------------------------------------------


class TrendSignal(str, Enum):
    buy_now    = "buy_now"     # near cycle low, not in confirmed downtrend
    watch_wait = "watch_wait"  # near cycle high, or falling knife
    neutral    = "neutral"     # insufficient data or no strong signal


class TrendContext(BaseModel):
    symbol: str
    days_of_data: int
    position_in_cycle: float | None = None  # 0.0 = at 20-day low, 1.0 = at 20-day high
    position_label: str = "unknown"         # near_low/below_mid/mid_range/above_mid/near_high/unknown
    trend: str = "unknown"                  # uptrend/downtrend/sideways/unknown
    short_momentum: float | None = None     # 5-day price change %
    volatility_pct: float | None = None     # coefficient of variation: std_dev/mean * 100
    signal: TrendSignal = TrendSignal.neutral
    signal_reason: str = ""


class InvestmentStrategySignal(str, Enum):
    lump_sum = "lump_sum"
    pac      = "pac"
    hybrid   = "hybrid"
    wait     = "wait"


class InvestmentStrategy(BaseModel):
    signal: InvestmentStrategySignal
    rationale: str
    suggested_lump_sum_pct: float | None = None  # for hybrid: % of lump_sum to deploy now


class QuantSignal(BaseModel):
    name: Literal["momentum", "quality", "value"]
    conviction: float | None = None  # None = abstain; else clamped to [-1, 1]
    reason: str


class QuantSignalSet(BaseModel):
    symbol: str
    signals: list[QuantSignal] = Field(default_factory=list)
    composite: float | None = None  # mean of non-abstaining convictions


class AnalystView(BaseModel):
    analyst: str
    symbol: str
    as_of: str
    conviction: float | None = None  # -1..+1; None when abstained
    abstained: bool = False
    thesis: str = ""
    horizon_days: int
    data_gaps: list[str] = Field(default_factory=list)
    model: str | None = None
    cost_usd: float = 0.0
    cache_key: str | None = None


class BlendedView(BaseModel):
    symbol: str
    as_of: str
    rating: Literal["Buy", "Overweight", "Hold", "Underweight", "Sell"] | None = None
    conviction: float | None = None
    horizon_days: int | None = None
    views: list[AnalystView] = Field(default_factory=list)
    data_gaps: list[str] = Field(default_factory=list)


class Segment(BaseModel):
    """A slice of the market, same values as the Markets Explorer filters. All None = everything."""
    asset_type: str | None = None
    sector: str | None = None
    region: str | None = None
    index: str | None = None


class AnalysisRunReport(BaseModel):
    symbols: int
    analysed: int  # symbols that ended with a rating
    cache_hits: int  # persona views served from the decision log (no AI call)
    abstained: int  # symbols that ended without a rating
    cost_usd: float
    status: Literal["done", "stopped_budget", "not_configured", "error"]
    message: str = ""


class SizingSuggestion(BaseModel):
    symbol: str
    action: Literal["buy", "trim", "hold", "none"]
    amount: float | None = None  # in `currency` (the portfolio's base currency)
    currency: str
    resulting_weight_pct: float | None = None
    horizon_days: int | None = None
    limiting_cap: str | None = None
    notes: list[str] = Field(default_factory=list)


class SegmentRow(BaseModel):
    symbol: str
    name: str = ""
    asset_type: str = ""
    rating: Literal["Buy", "Overweight", "Hold", "Underweight", "Sell"] | None = None
    conviction: float | None = None
    views: list[AnalystView] = Field(default_factory=list)
    horizon_days: int | None = None
    sizing: SizingSuggestion | None = None
    key_risk: str = ""  # first sentence of the most bearish analyst's thesis
    data_gaps: list[str] = Field(default_factory=list)
    held: bool = False


class SegmentReport(BaseModel):
    segment: Segment
    generated_at: str
    rows: list[SegmentRow] = Field(default_factory=list)  # by conviction, highest first
    consider_buying: list[str] = Field(default_factory=list)
    consider_trimming: list[str] = Field(default_factory=list)
    cost_usd: float = 0.0


class Recommendation(BaseModel):
    candidate: AssetCandidate
    match_score: int = Field(..., ge=0, le=100)
    portfolio_role: str
    reasons: list[str]
    platform_availability: PlatformAvailability | None = None
    trend_context: TrendContext | None = None
    quant_signals: QuantSignalSet | None = None
    investment_strategy: InvestmentStrategy | None = None
    # Attached by the routers at read time from the decision log; never stored in snapshots.
    ai_view: BlendedView | None = None
    ai_sizing: SizingSuggestion | None = None


class RecommendationPreviewResponse(BaseModel):
    profile_summary: ProfileFitSummary
    recommendations: list[Recommendation]


class MonitoringBoardEntry(BaseModel):
    overall_rank: int = Field(..., ge=1)
    category_rank: int = Field(..., ge=1)
    asset_type: str
    category_label: str
    recommendation: Recommendation


class MonitoringCategory(BaseModel):
    asset_type: str
    category_label: str
    entries: list[MonitoringBoardEntry] = Field(default_factory=list)


class MonitoringBoard(BaseModel):
    generated_at: str
    provider_status: ProviderStatus
    overall: list[MonitoringBoardEntry] = Field(default_factory=list)
    categories: list[MonitoringCategory] = Field(default_factory=list)


class MonitoringBoardResponse(BaseModel):
    board: MonitoringBoard


class AlertPreview(BaseModel):
    title: str
    severity: str
    message: str
    channels: list[str]


class AlertPreviewResponse(BaseModel):
    alerts: list[AlertPreview]


class SavedProfileResponse(BaseModel):
    profile_id: str
    updated_at: str
    profile: UserProfile
    fit_summary: ProfileFitSummary


class RecommendationSnapshot(BaseModel):
    snapshot_id: int
    profile_id: str
    created_at: str
    profile_summary: ProfileFitSummary
    recommendations: list[Recommendation]


class LatestRecommendationResponse(BaseModel):
    snapshot: RecommendationSnapshot | None = None


class StoredAlert(BaseModel):
    alert_id: int
    dedupe_key: str
    profile_id: str
    created_at: str
    title: str
    severity: str
    message: str
    channels: list[str]


class AlertHistoryResponse(BaseModel):
    alerts: list[StoredAlert]


class NotificationDigestItem(BaseModel):
    label: str
    detail: str


class NotificationDigest(BaseModel):
    profile_id: str
    generated_at: str
    subject: str
    summary: str
    highlights: list[NotificationDigestItem]
    monitoring_board: MonitoringBoard | None = None
    recommendation_count: int
    alert_count: int
    market_headlines: list[str] = Field(default_factory=list)


class NotificationPreviewResponse(BaseModel):
    digest: NotificationDigest


class MonitoringSpotlight(BaseModel):
    profile_id: str
    generated_at: str
    title: str
    body: str
    symbol: str
    provider_link: str
    category_label: str
    overall_rank: int = Field(..., ge=1)
    news_headline: str | None = None


class MonitoringSpotlightResponse(BaseModel):
    spotlight: MonitoringSpotlight | None = None


class NotificationDeliveryRecord(BaseModel):
    delivery_id: int
    profile_id: str
    created_at: str
    channel: str
    delivery_kind: str
    recipient: str
    status: str
    subject: str
    body: str
    error_message: str | None = None


class NotificationHistoryResponse(BaseModel):
    deliveries: list[NotificationDeliveryRecord]


class NotificationSetupItem(BaseModel):
    channel: str
    status: str
    title: str
    detail: str


class NotificationSetupResponse(BaseModel):
    items: list[NotificationSetupItem]


class MonitoringCycleResult(BaseModel):
    status: str
    profile_id: str
    message: str
    snapshot_id: int | None = None
    recommendations_count: int = 0
    alerts_created: int = 0
    alerts_suppressed: int = 0
    provider_status: ProviderStatus | None = None


class JobRunRecord(BaseModel):
    job_run_id: int
    job_name: str
    started_at: str
    finished_at: str | None = None
    status: str
    result: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None


class JobHistoryResponse(BaseModel):
    jobs: list[JobRunRecord]


class DigestDeliveryResult(BaseModel):
    status: str
    profile_id: str
    message: str
    deliveries_created: int = 0
    deliveries_sent: int = 0
    deliveries_skipped: int = 0


class SpotlightDeliveryResult(BaseModel):
    status: str
    profile_id: str
    message: str
    delivery_created: bool = False
    delivery_sent: bool = False


class SystemStatusResponse(BaseModel):
    app_name: str
    environment: str
    database_path: str
    monitor_interval_minutes: int
    has_saved_profile: bool
    provider_status: ProviderStatus
    last_job_run: JobRunRecord | None = None
    recent_alert_count: int = 0


class WatchlistEntry(BaseModel):
    entry_id: int
    profile_id: str
    symbol: str
    asset_id: str
    name: str
    entry_price: float | None = None
    price_currency: str | None = None
    notes: str = ""
    added_at: str
    quantity: float | None = None
    purchase_date: str | None = None


class WatchlistResponse(BaseModel):
    entries: list[WatchlistEntry]


class WatchlistAddRequest(BaseModel):
    symbol: str
    asset_id: str = ""
    name: str
    entry_price: float | None = None
    price_currency: str | None = None
    notes: str = ""
    quantity: float | None = None
    purchase_date: str | None = None
    is_external: bool = False
    asset_type: str = ""
    regions: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)


class TransactionInput(BaseModel):
    """One buy, sell, dividend, fee or share split. An opening buy may lack its date or price."""

    symbol: str = Field(min_length=1)
    kind: Literal["buy", "sell", "dividend", "fee", "split"]
    traded_at: str | None = None  # ISO date, or timestamp (kept in UTC)
    # Buy and sell: units, may be fractional. Split: new units for each old one; 1 when the recorded
    # numbers already counted it.
    quantity: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    price: float | None = Field(default=None, ge=0, allow_inf_nan=False)  # per unit
    fee: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    amount: float | None = Field(default=None, gt=0, allow_inf_nan=False)  # dividend and fee: cash
    currency: str | None = None
    note: str = ""
    source: str = "manual"
    import_ref: str | None = None  # e.g. the broker's trade id; a repeat is skipped
    # What the asset is; needed only on the first buy, and only for assets outside the catalog.
    name: str = ""
    asset_id: str = ""
    is_external: bool = False
    asset_type: str = ""
    regions: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)

    @field_validator("symbol", "note", "name", "asset_id", "source")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("currency", "import_ref")
    @classmethod
    def _blank_is_none(cls, v: str | None) -> str | None:
        return (v or "").strip() or None

    @field_validator("traded_at")
    @classmethod
    def _iso(cls, v: str | None) -> str | None:
        v = (v or "").strip()
        if not v:
            return None
        if len(v) == 10:
            day = date.fromisoformat(v)
            # One day of slack: the user's evening can be tomorrow in UTC terms.
            if day > datetime.now(UTC).date() + timedelta(days=1):
                raise ValueError("The date is in the future.")
            return day.isoformat()
        moment = datetime.fromisoformat(v)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        if moment > datetime.now(UTC) + timedelta(days=1):
            raise ValueError("The date is in the future.")
        return moment.astimezone(UTC).isoformat()

    @model_validator(mode="after")
    def _complete(self) -> "TransactionInput":
        if self.kind in ("buy", "sell"):
            if self.quantity <= 0:
                raise ValueError("Enter how many units.")
        elif self.kind == "split":
            if self.quantity <= 0 or not self.traded_at:
                raise ValueError("Enter the day of the split and the new shares for each old one.")
            self.price, self.fee, self.amount = None, 0.0, None
        elif self.amount is None:
            raise ValueError("Enter the amount.")
        return self


class Transaction(TransactionInput):
    tx_id: int
    profile_id: str
    created_at: str
    # Base currency per 1 unit of the trade's currency on the trade date, for the pair fx_pair.
    fx_rate: float | None = None
    fx_date: str | None = None
    fx_pair: str | None = None


class TypedPrice(BaseModel):
    """What the person read at their broker, in percent of the nominal value."""

    price: float = Field(gt=0, le=1000, allow_inf_nan=False)
    day: date | None = None  # today when left out


class SplitChoice(BaseModel):
    """One answer to "how many shares does your broker show now?"."""

    count: int  # how many of the splits, latest first, the recorded numbers still lack
    quantity: float  # units owned today with that answer


class PendingSplit(BaseModel):
    symbol: str
    name: str
    splits: list[str]  # such as "10 for 1 on 2024-06-10", oldest first
    choices: list[SplitChoice]


class TransactionChange(BaseModel):
    """What one call changed. Undo it with TransactionService.undo(change)."""

    created_ids: list[int] = Field(default_factory=list)
    before: list[Transaction] = Field(default_factory=list)  # changed or deleted entries, as they were
    after: list[Transaction] = Field(default_factory=list)  # new or changed entries, as they are
    skipped: list[int] = Field(default_factory=list)  # positions in `add` whose import_ref is known
    symbols: list[str] = Field(default_factory=list)
    new_entries: list[str] = Field(default_factory=list)  # not on the watchlist before this call
    removed_entries: list[dict[str, Any]] = Field(default_factory=list)  # watchlist rows taken off


# ---------------------------------------------------------------------------
# ISIN lookup
# ---------------------------------------------------------------------------


class IsinListing(BaseModel):
    """One exchange a product trades on."""
    symbol: str
    exchange: str
    price_currency: str | None = None


class IsinLookupResult(BaseModel):
    isin: str
    found: bool
    source: str  # "catalog", "listing", "yahoo", "openfigi", "not_found"
    listings: list[IsinListing] = Field(default_factory=list)  # the person's own exchange first
    symbol: str | None = None
    name: str | None = None
    asset_type: str | None = None
    regions: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)
    price_currency: str | None = None
    confidence: str = "low"  # "high" (catalog, listing), "medium" (yahoo, openfigi), "low" (unknown)
    notes: str = ""


# ---------------------------------------------------------------------------
# Portfolio holdings
# ---------------------------------------------------------------------------


class HoldingMetadata(BaseModel):
    entry_id: int
    quantity: float
    purchase_date: str | None = None
    is_external: bool = False
    asset_type: str = ""
    regions: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)
    # Base per 1 unit of the cost currency on entry_fx_date, for the pair entry_fx_pair.
    entry_fx_rate: float | None = None
    entry_fx_date: str | None = None
    entry_fx_pair: str | None = None


class EnrichedHolding(BaseModel):
    entry_id: int
    profile_id: str
    symbol: str
    asset_id: str
    name: str
    entry_price: float | None
    price_currency: str | None
    notes: str
    added_at: str
    quantity: float
    purchase_date: str | None
    is_external: bool
    asset_type: str
    regions: list[str]
    sectors: list[str]
    themes: list[str]
    risk_level: str = ""
    current_price: float | None = None
    current_value: float | None = None
    cost_basis: float | None = None
    unrealized_pnl: float | None = None
    unrealized_pnl_pct: float | None = None
    fx_rate: float | None = None  # multiplier into the base currency
    entry_fx_rate: float | None = None
    entry_fx_date: str | None = None
    entry_fx_pair: str | None = None
    # True when the cost basis used today's rate because no purchase-date rate is stored yet.
    cost_at_today_fx: bool = False
    in_percent: bool = False  # a single bond: shown in percent, stored per 1 of nominal
    price_day: str | None = None  # of a price typed in by hand
    price_is_old: bool = False


class PortfolioValuePoint(BaseModel):
    date: str
    value: float


class PortfolioValueHistory(BaseModel):
    """Today's holdings priced on past days, at today's exchange rates."""

    base_currency: str
    points: list[PortfolioValuePoint]
    missing_symbols: list[str] = Field(default_factory=list)


class DividendYear(BaseModel):
    year: int
    amount: float


class TrueReturns(BaseModel):
    """Money-weighted result of the recorded trades, next to the same money in a world ETF."""

    base_currency: str
    since: str | None = None  # first counted trade; None when nothing can be counted
    value: float | None = None  # today, counted assets only
    gain: float | None = None  # with sales, dividends and fees
    return_pct: float | None = None
    per_year: bool = False  # False: growth since the first trade, under a year ago
    benchmark_symbol: str
    benchmark_value: float | None = None
    benchmark_pct: float | None = None
    dividends_12m: float = 0.0
    dividends: list[DividendYear] = Field(default_factory=list)
    # symbol -> no_date | no_price | no_value | no_rate
    left_out: dict[str, str] = Field(default_factory=dict)


class SavingsGoal(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    amount: float = Field(gt=0, le=1e12, allow_inf_nan=False)  # base currency, in today's money
    target_date: date

    @field_validator("name", mode="before")
    @classmethod
    def _strip(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v


class GoalProgress(BaseModel):
    goal: SavingsGoal
    base_currency: str
    value: float  # the whole portfolio today
    monthly: float  # the profile's monthly budget
    months: int  # until the target date
    status: Literal["reached", "ahead", "on_track", "behind", "missed"]
    expected: float  # at average growth, in today's money
    cautious: float  # when markets do worse than in about 5 of 6 cases
    growth_pct: float  # yearly, after inflation
    monthly_needed: float
    soon: bool  # needed within five years
    unpriced: int = 0  # holdings counted at cost
    unconverted: list[str] = Field(default_factory=list)  # holdings not counted


class SplitIdea(BaseModel):
    symbol: str
    name: str
    asset_id: str = ""
    asset_type: str = ""
    owned: bool
    currency: str | None = None
    units: float | None = None  # None without a price or exchange rate


class SplitPart(BaseModel):
    part: str  # an AllocationSlice sleeve
    target_pct: float
    current_pct: float | None  # None when unknown
    amount: float
    idea: SplitIdea | None = None  # None: nothing suitable is held or ranked


class MoneySplit(BaseModel):
    """New money divided between the parts of the plan, by how far each is below target."""

    base_currency: str
    amount: float
    parts: list[SplitPart] = Field(default_factory=list)
    cash_unknown: bool = False  # no cash is recorded, so its current share is not known
    left_out: dict[str, str] = Field(default_factory=dict)  # symbol -> no_value | not_in_plan


class PortfolioSummary(BaseModel):
    profile_id: str
    generated_at: str
    holdings_count: int
    holdings_with_quantity: int
    total_cost_basis: float
    total_current_value: float
    total_unrealized_pnl: float
    total_unrealized_pnl_pct: float
    holdings: list[EnrichedHolding]
    price_data_coverage: int
    base_currency: str = "EUR"
    unconverted_symbols: list[str] = Field(default_factory=list)
    # Holdings whose cost basis fell back to today's rate (0 -> "at purchase-date rate").
    cost_at_today_fx_count: int = 0
    cost_at_today_fx_symbols: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Allocation dashboard
# ---------------------------------------------------------------------------


class AllocationBucket(BaseModel):
    label: str
    allocation_pct: float
    market_value: float
    cost_basis: float
    holdings_count: int


class AllocationBreakdown(BaseModel):
    profile_id: str
    generated_at: str
    total_market_value: float
    by_asset_type: list[AllocationBucket]
    by_region: list[AllocationBucket]
    by_sector: list[AllocationBucket]
    by_theme: list[AllocationBucket]
    by_risk_level: list[AllocationBucket]
    base_currency: str = "EUR"
    unconverted_symbols: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Allocation-aware recommendation context
# ---------------------------------------------------------------------------


class PortfolioAllocationContext(BaseModel):
    total_value: float
    region_weights: dict[str, float] = Field(default_factory=dict)
    sector_weights: dict[str, float] = Field(default_factory=dict)
    asset_type_weights: dict[str, float] = Field(default_factory=dict)
    theme_weights: dict[str, float] = Field(default_factory=dict)
    overweight_threshold_region: float = 40.0
    overweight_threshold_asset_type: float = 50.0
    underweight_threshold: float = 10.0


# ---------------------------------------------------------------------------
# Virtual portfolios
# ---------------------------------------------------------------------------


class VirtualPortfolio(BaseModel):
    portfolio_id: int
    profile_id: str
    name: str
    description: str
    created_at: str
    is_active: bool
    strategy_notes: str


class VirtualPortfolioCreateRequest(BaseModel):
    name: str
    description: str = ""
    strategy_notes: str = ""


class VirtualHolding(BaseModel):
    holding_id: int
    portfolio_id: int
    symbol: str
    name: str
    asset_type: str
    regions: list[str]
    sectors: list[str]
    themes: list[str]
    quantity: float
    entry_price: float
    entry_date: str | None
    currency: str


class VirtualHoldingAddRequest(BaseModel):
    symbol: str
    name: str
    asset_type: str
    regions: list[str] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)
    quantity: float
    entry_price: float
    entry_date: str | None = None
    currency: str = "USD"


class VirtualHoldingUpdateRequest(BaseModel):
    name: str | None = None
    quantity: float | None = None
    entry_price: float | None = None
    entry_date: str | None = None
    currency: str | None = None
    regions: list[str] | None = None
    sectors: list[str] | None = None
    themes: list[str] | None = None


class VirtualPortfolioWithHoldings(BaseModel):
    portfolio: VirtualPortfolio
    holdings: list[VirtualHolding]


class CloneFromRealRequest(BaseModel):
    name: str
    description: str = ""
    strategy_notes: str = ""


# ---------------------------------------------------------------------------
# Historical simulation
# ---------------------------------------------------------------------------


class SimulationDataPoint(BaseModel):
    date: str
    portfolio_value: float
    cost_basis: float
    total_return_pct: float


class SimulationResult(BaseModel):
    portfolio_id: int | None
    portfolio_name: str
    start_date: str
    end_date: str
    initial_cost_basis: float
    final_value: float
    total_return_pct: float
    data_points: list[SimulationDataPoint]
    missing_price_symbols: list[str]
    data_source_notes: list[str]


class WhatIfRequest(BaseModel):
    name: str = "What-If Scenario"
    assets: list[VirtualHoldingAddRequest]
    start_date: str
    end_date: str | None = None


class AssetPriceSnapshot(BaseModel):
    snapshot_id: int
    symbol: str
    recorded_at: str
    price: float
    price_currency: str
    change_percent: float | None = None
    data_source: str


class TestNotificationResult(BaseModel):
    channel: str
    status: str
    message: str
    error: str | None = None


class PeriodFigures(BaseModel):
    period_end: str
    revenue: float | None = None
    net_income: float | None = None
    free_cash_flow: float | None = None


class StatementYear(BaseModel):
    """Lines of a company's statements for twelve months, as reported; share_pay is pay in shares."""
    period_end: str
    revenue: float | None = None
    net_income: float | None = None
    operating_cash: float | None = None
    free_cash: float | None = None
    investments: float | None = None  # negative, as Yahoo gives it
    share_pay: float | None = None
    total_assets: float | None = None
    receivables: float | None = None
    inventory: float | None = None
    shares: float | None = None
    minorities: float | None = None
    leases: float | None = None


class CompanyStatements(BaseModel):
    """What the company checks need (services/company_checks.py)."""
    symbol: str
    fetched_at: str
    currency: str | None = None
    sector: str | None = None
    industry: str | None = None
    has_current_assets: bool = False  # banks and insurers don't report them
    annual: list[StatementYear] = Field(default_factory=list)
    latest: StatementYear | None = None  # the last twelve months, when newer than the last full year
    shares: float | None = None
    value_then: float | None = None  # market value on value_day, by Yahoo's own ratios
    value_day: str | None = None


class CheckPoint(BaseModel):
    key: str
    status: Literal["good", "watch", "weak"]
    title: str
    text: str
    value: str  # a percentage, for the AI


class EarningsCheck(BaseModel):
    verdict: Literal["solid", "mixed", "weak", "losses", "unknown"]
    label: str
    text: str = ""
    points: list[CheckPoint] = Field(default_factory=list)


class GrowthCheck(BaseModel):
    level: Literal["low", "medium", "high", "extreme", "unknown"]
    label: str
    text: str = ""
    caveats: list[str] = Field(default_factory=list)
    assumed_pct: float | None = None  # a year, for ten years; held between the ends of the search
    sales_growth_pct: float | None = None


class CompanyChecks(BaseModel):
    symbol: str
    status: Literal["ok", "not_a_company", "not_suited", "no_figures"]
    reason: str = ""
    figures_to: str | None = None
    earnings: EarningsCheck | None = None
    growth: GrowthCheck | None = None


class FundProfile(BaseModel):
    expense_ratio: float | None = None
    total_assets: float | None = None
    family: str | None = None
    top_holdings: list[dict] = Field(default_factory=list)  # {"symbol", "name", "weight"}
    sector_weights: dict[str, float] = Field(default_factory=dict)
    asset_mix: dict[str, float] = Field(default_factory=dict)


class EtfLine(BaseModel):
    """One share position of an ETF; weight is a percentage of the fund."""

    name: str
    weight: float
    isin: str | None = None
    ticker: str | None = None
    country: str | None = None  # as the issuer writes it


class EtfHoldings(BaseModel):
    isin: str
    issuer: str
    as_of: str | None = None
    fetched_at: str | None = None  # None: never downloaded successfully
    error: str | None = None  # why the last attempt failed
    lines: list[EtfLine] = Field(default_factory=list)


class FundamentalsSnapshot(BaseModel):
    symbol: str
    fetched_at: str
    kind: Literal["stock", "fund"]
    sector: str | None = None
    industry: str | None = None
    country: str | None = None
    currency: str | None = None
    metrics: dict[str, float | None] = Field(default_factory=dict)
    annual: list[PeriodFigures] = Field(default_factory=list)
    quarterly: list[PeriodFigures] = Field(default_factory=list)
    fund: FundProfile | None = None
    data_gaps: list[str] = Field(default_factory=list)
    half_yearly_reporter: bool = False
    content_hash: str = ""


class FundamentalsRefreshReport(BaseModel):
    fetched: int = 0
    changed: int = 0
    failed: list[str] = Field(default_factory=list)
    refused: int = 0  # of `failed`: Yahoo would not answer
    skipped_fresh: int = 0


class AiUsage(BaseModel):
    tier: int
    job_type: str
    provider: Literal["anthropic", "local"]
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    batch: bool = False
    cost_usd: float


class AiResult(BaseModel):
    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    stop_reason: str


class AiRequest(BaseModel):
    tier: int
    job_type: str
    system: str
    prompt: str
    uses_portfolio_weights: bool = False
    uses_personal_data: bool = False
    model_role: Literal["default", "thorough"] = "default"
    max_output_tokens: int = 2000
    effort: Literal["low", "medium", "high"] = "medium"


class RebalancingArea(BaseModel):
    dimension: Literal["region", "sector", "asset_type", "currency"]
    label: str  # one of the labels sent in the weights payload for that dimension


class RebalancingIdea(BaseModel):
    area: RebalancingArea
    direction: Literal["increase", "decrease"]
    target_pct: float  # % of holdings + deployable money, already clamped to the current caps
    reason: str = ""


class DeepDive(BaseModel):
    """One debate about an asset: a case for it, a case against it, then a decision.

    done: decided. incomplete: a later call failed and the finished parts are kept.
    unparseable: both cases are there but the decision could not be read.
    """
    deep_dive_id: int | None = None
    created_at: str
    symbol: str
    name: str = ""
    status: Literal["done", "incomplete", "unparseable"]
    rating: Literal["Buy", "Overweight", "Hold", "Underweight", "Sell"] | None = None
    confidence: float | None = None  # 0-100, how sure the judge is of the rating
    conviction: float | None = None  # signed, inside the rating's band (blend.rating_for)
    horizon_days: int | None = None  # trading days
    thesis: str = ""
    bull_points: list[str] = Field(default_factory=list)
    bear_points: list[str] = Field(default_factory=list)
    key_risks: list[str] = Field(default_factory=list)
    would_change_my_mind: list[str] = Field(default_factory=list)
    bull_case: str = ""
    bear_case: str = ""
    headlines: list[dict] = Field(default_factory=list)  # {"title", "published"}
    data_gaps: list[str] = Field(default_factory=list)
    thorough: bool = False
    models: list[str] = Field(default_factory=list)
    cost_usd: float = 0.0  # of the finished calls
    detail: str | None = None  # why a run is incomplete


class DeepDiveRequest(BaseModel):
    symbol: str = Field(pattern=r"^\s*[A-Za-z0-9.\-=^]{1,24}\s*$")
    thorough: bool = False


class PracticeRequest(BaseModel):
    portfolio: str = Field(max_length=40)


class PortfolioAssessment(BaseModel):
    """One whole-portfolio review (spec §13a). Amounts are computed locally, never by the AI.

    `rebalancing_amounts` rows: {area, direction, target_pct, current_pct, amount, currency}.
    `cap_changes` are the cap_changes rows that the proposals inserted.
    """
    assessment_id: int | None = None
    created_at: str
    status: Literal["done", "unparseable"]
    diagnosis: str = ""
    scores: dict[str, int] = Field(default_factory=dict)
    proposed_caps: list[dict] = Field(default_factory=list)
    rebalancing: list[RebalancingIdea] = Field(default_factory=list)
    rebalancing_amounts: list[dict] = Field(default_factory=list)
    cap_changes: list[dict] = Field(default_factory=list)
    base_currency: str = "EUR"
    model: str | None = None
    cost_usd: float = 0.0
