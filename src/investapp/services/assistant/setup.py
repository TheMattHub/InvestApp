"""Guided setup: a few plain questions that fill the whole profile. No AI needed."""
from typing import Any

from pydantic import BaseModel, Field

from investapp.models import UserProfile
from investapp.services import exclusions
from investapp.services.profile import AGE_RANGE_OPTIONS, REGION_OPTIONS


class Option(BaseModel):
    value: str
    label: str


class Question(BaseModel):
    id: str
    label: str
    type: str  # text | amount | one | many
    help: str = ""
    options: list[Option] = Field(default_factory=list)
    none: str = ""  # for "many": the visible choice that means none of the options
    value: Any = None  # what to start from


class Step(BaseModel):
    title: str
    questions: list[Question]


# How someone says they would react to a 20% fall -> risk level and the fall they accept.
_REACTIONS = {
    "sell_all": ("Sell everything", "conservative", 10),
    "sell_some": ("Sell part of it", "balanced", 20),
    "wait": ("Wait for it to recover", "growth", 35),
    "buy": ("Buy more", "aggressive", 50),
}
_HORIZONS = {
    "short": ("Within 3 years", "high"),
    "medium": ("In 3 to 10 years", "medium"),
    "long": ("In more than 10 years", "low"),
}
_SAVINGS = {"1": "Less than 3 months", "4": "3 to 5 months", "6": "6 months or more"}
_GOALS = {
    "wealth_growth": "Grow my money", "income": "Receive regular income",
    "capital_preservation": "Keep it safe", "diversification": "Spread the risk",
    "inflation_protection": "Keep up with prices",
}
_EXPERIENCE = {"beginner": "New to it", "intermediate": "Some experience", "advanced": "Very experienced"}
# Only what the app can recognise: leaving out anything else would do nothing.
_EXCLUDABLE = {
    "energy": "Energy", "financials": "Banks and insurers", "healthcare": "Healthcare",
    "materials": "Materials and mining", "real-estate": "Real estate", "technology": "Technology",
    **exclusions.TOPIC_LABELS,
}
_CURRENCIES = ("EUR", "USD", "GBP", "CHF", "SEK", "DKK", "NOK", "PLN", "CAD", "AUD", "HKD", "JPY")


def _options(labels: dict[str, str]) -> list[Option]:
    return [Option(value=k, label=v) for k, v in labels.items()]


def _reaction(profile: UserProfile) -> str:
    return next(k for k, (_, risk, _) in _REACTIONS.items() if risk == profile.risk_tolerance.value)


def steps(profile: UserProfile | None) -> list[Step]:
    """The questions, filled in from the saved profile. A new user starts from empty answers."""
    p = profile
    months = p.suitability_profile.emergency_fund_months if p else None
    currencies = list(_CURRENCIES)
    if p and p.base_currency not in currencies:
        currencies.insert(0, p.base_currency)
    return [
        Step(title="About you", questions=[
            Question(id="name", label="What should InvestApp call you?", type="text",
                     value=p.display_name if p else ""),
            Question(id="age", label="Your age", type="one", value=p.age_range if p else None,
                     options=[Option(value=a, label=a) for a in AGE_RANGE_OPTIONS]),
            Question(id="country", label="Where do you live?", type="text", value=p.country if p else ""),
            Question(id="currency", label="Your currency", type="one",
                     value=p.base_currency if p else "EUR",
                     options=[Option(value=c, label=c) for c in currencies]),
        ]),
        Step(title="Your money", questions=[
            Question(id="lump_sum", label="How much could you invest now?", type="amount",
                     help="Leave empty if nothing yet. Amounts stay in InvestApp.",
                     value=p.lump_sum_amount if p else None),
            Question(id="monthly", label="How much could you add each month?", type="amount",
                     value=p.monthly_budget if p else None),
            Question(id="savings", label="Without income, how long would your savings last?", type="one",
                     help="Leave out the money you invest.", options=_options(_SAVINGS),
                     value=None if months is None else "1" if months < 3 else "4" if months < 6 else "6"),
        ]),
        Step(title="Your goal", questions=[
            Question(id="goals", label="What is it for?", type="many", help="Choose all that apply.",
                     options=_options(_GOALS), value=[o.value for o in p.objectives] if p else []),
            Question(id="horizon", label="When might you need this money?", type="one",
                     options=[Option(value=k, label=v[0]) for k, v in _HORIZONS.items()],
                     value=p.investment_horizon.value if p else None),
        ]),
        Step(title="Ups and downs", questions=[
            Question(id="reaction", type="one", value=_reaction(p) if p else None,
                     label="If your investments fell 20% in a few months, what would you do?",
                     options=[Option(value=k, label=v[0]) for k, v in _REACTIONS.items()]),
            Question(id="experience", label="Have you invested before?", type="one",
                     options=_options(_EXPERIENCE),
                     value=p.suitability_profile.investing_experience.value if p else None),
        ]),
        Step(title="Your taste", questions=[
            Question(id="regions", label="Which parts of the world interest you?", type="many",
                     help="Choose all that apply.", none="No preference",
                     options=[Option(value=r, label=r) for r in REGION_OPTIONS],
                     value=p.preferred_regions if p else []),
            Question(id="exclude", label="Anything to leave out?", type="many",
                     help=f"Choose all that apply. {exclusions.HOW_TOPICS_WORK}", none="Nothing",
                     options=_options(_EXCLUDABLE),
                     value=[s for s in p.excluded_sectors if s in _EXCLUDABLE] if p else []),
            Question(id="likes", label="Anything you prefer?", type="many", none="No preference",
                     options=_options({"esg": "Sustainable funds (ESG)", "dividends": "Dividends"}),
                     value=[k for k, on in (("esg", p.esg_preference), ("dividends", p.dividend_preference))
                            if on] if p else []),
        ]),
    ]


class SetupAnswers(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    age: str
    country: str = Field(min_length=1, max_length=60)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    lump_sum: float = Field(default=0, ge=0)
    monthly: float = Field(default=0, ge=0)
    savings: str
    goals: list[str] = Field(default_factory=list)
    horizon: str
    reaction: str
    experience: str
    regions: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    likes: list[str] = Field(default_factory=list)

    def check(self) -> str | None:
        """The label of the first answer that is not one of the options, or None."""
        given = self.model_dump()
        for step in steps(None):
            for q in step.questions:
                if not q.options or q.id == "currency":
                    continue
                values = given[q.id] if q.type == "many" else [given[q.id]]
                if not set(values) <= {o.value for o in q.options}:
                    return q.label
        return None


def profile_values(answers: SetupAnswers, current: UserProfile | None) -> dict[str, Any]:
    """The profile fields the answers decide. Finer details an existing profile already holds
    are kept when the answer still means the same."""
    _, risk, fall = _REACTIONS[answers.reaction]
    same_reaction = current is not None and _reaction(current) == answers.reaction
    kept_exclusions = [s for s in current.excluded_sectors if s not in _EXCLUDABLE] if current else []
    months = int(answers.savings)
    if current is not None:
        have = current.suitability_profile.emergency_fund_months
        if ("1" if have < 3 else "4" if have < 6 else "6") == answers.savings:
            months = have
    same_horizon = current is not None and current.investment_horizon.value == answers.horizon
    values: dict[str, Any] = {
        "display_name": answers.name.strip(),
        "age_range": answers.age,
        "country": answers.country.strip(),
        "base_currency": answers.currency,
        "lump_sum_amount": answers.lump_sum,
        "monthly_budget": answers.monthly,
        "objectives": answers.goals,
        "investment_horizon": answers.horizon,
        "risk_tolerance": risk,
        "preferred_regions": answers.regions,
        "excluded_sectors": kept_exclusions + answers.exclude,
        "esg_preference": "esg" in answers.likes,
        "dividend_preference": "dividends" in answers.likes,
        "suitability_profile.investing_experience": answers.experience,
        "suitability_profile.emergency_fund_months": months,
        "suitability_profile.needs_portfolio_income": "income" in answers.goals,
    }
    if not same_reaction:
        values["suitability_profile.max_drawdown_comfort"] = fall
    if not same_horizon:
        values["suitability_profile.liquidity_need"] = _HORIZONS[answers.horizon][1]
    return values
