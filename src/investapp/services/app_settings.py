import math
import os

from investapp.storage import AppRepository

# Configurable keys: (env_var_name, hardcoded_default)
_KEY_MAP: dict[str, tuple[str, str]] = {
    "market_provider":        ("INVESTAPP_MARKET_PROVIDER",         "multi"),
    "telegram_bot_token":     ("INVESTAPP_TELEGRAM_BOT_TOKEN",      ""),
    "telegram_chat_id":       ("INVESTAPP_TELEGRAM_CHAT_ID",        ""),
    "github_token":           ("INVESTAPP_GITHUB_TOKEN",            ""),
    "github_repo":            ("INVESTAPP_GITHUB_REPO",             ""),
    "backup_username":        ("INVESTAPP_BACKUP_USERNAME",         ""),
    "smtp_host":              ("INVESTAPP_SMTP_HOST",               ""),
    "smtp_port":              ("INVESTAPP_SMTP_PORT",               "587"),
    "smtp_username":          ("INVESTAPP_SMTP_USERNAME",           ""),
    "smtp_password":          ("INVESTAPP_SMTP_PASSWORD",           ""),
    "notification_email_from":("INVESTAPP_NOTIFICATION_EMAIL_FROM", "alerts@example.com"),
    "alpha_vantage_key":      ("INVESTAPP_ALPHA_VANTAGE_KEY",       ""),
    "twelve_data_key":        ("INVESTAPP_TWELVE_DATA_KEY",         ""),
    # Universe tiering: max active symbols and how many belong to each tier.
    "active_universe_budget": ("INVESTAPP_ACTIVE_UNIVERSE_BUDGET",  "2500"),
    "tier_hot_size":          ("INVESTAPP_TIER_HOT_SIZE",           "500"),
    "tier_warm_size":         ("INVESTAPP_TIER_WARM_SIZE",          "1500"),
    # AI tier: provider, models and the hard monthly spend cap (USD).
    "ai_provider":            ("INVESTAPP_AI_PROVIDER",             "none"),
    "anthropic_api_key":      ("INVESTAPP_ANTHROPIC_API_KEY",       ""),
    "ai_local_base_url":      ("INVESTAPP_AI_LOCAL_BASE_URL",       "http://localhost:11434/v1"),
    "ai_local_model":         ("INVESTAPP_AI_LOCAL_MODEL",          ""),
    "ai_model_default":       ("INVESTAPP_AI_MODEL_DEFAULT",        "claude-sonnet-5-6"),
    "ai_model_thorough":      ("INVESTAPP_AI_MODEL_THOROUGH",       "claude-opus-5-6"),
    "ai_monthly_budget_usd":  ("INVESTAPP_AI_MONTHLY_BUDGET_USD",   "90"),
    "ai_tier3_share_pct":     ("INVESTAPP_AI_TIER3_SHARE_PCT",      "0"),
    "ai_share_portfolio_weights": ("INVESTAPP_AI_SHARE_PORTFOLIO_WEIGHTS", "0"),
    "ai_etf_thesis":          ("INVESTAPP_AI_ETF_THESIS",           "1"),
    # Weekly analysis: pinned segments (JSON list of Segment dicts) and shortlist size per segment.
    "ai_pinned_segments":     ("INVESTAPP_AI_PINNED_SEGMENTS",      "[]"),
    "ai_segment_shortlist_size": ("INVESTAPP_AI_SEGMENT_SHORTLIST_SIZE", "20"),
    # Assistant: "ask" shows every list of changes first, "full" applies what can be undone at once.
    "assistant_web_search":   ("INVESTAPP_ASSISTANT_WEB_SEARCH",    "1"),
    "assistant_weekly_checkup": ("INVESTAPP_ASSISTANT_WEEKLY_CHECKUP", "1"),
    "assistant_mode":         ("INVESTAPP_ASSISTANT_MODE",          "ask"),
    # Outer cap bounds (fractions of the portfolio): user-only, the AI can never cross them.
    # Defaults mirror caps.OUTER_DEFAULT.
    "cap_outer_single_stock": ("INVESTAPP_CAP_OUTER_SINGLE_STOCK",  "0.10"),
    "cap_outer_sector_fund":  ("INVESTAPP_CAP_OUTER_SECTOR_FUND",   "0.25"),
    "cap_outer_sector":       ("INVESTAPP_CAP_OUTER_SECTOR",        "0.40"),
    "cap_outer_region":       ("INVESTAPP_CAP_OUTER_REGION",        "0.85"),
}

ALL_KEYS: list[str] = list(_KEY_MAP.keys())

# Secrets are never sent to the browser: the API shows SECRET_PLACEHOLDER when one is stored,
# and a save that echoes the placeholder back leaves the stored value alone.
CONNECTION_KEY = "connection_key"  # with what it may see; written by services/assistant/connection only
SECRET_KEYS: frozenset[str] = frozenset(
    {
        CONNECTION_KEY,
        "anthropic_api_key", "smtp_password", "telegram_bot_token", "github_token",
        "alpha_vantage_key", "twelve_data_key",
    }
)
SECRET_PLACEHOLDER = "__set__"


class AppSettingsService:
    """Priority: DB (UI-saved) > .env / env var > hardcoded default."""

    def __init__(self, repository: AppRepository | None = None) -> None:
        self._repo = repository or AppRepository()

    def get(self, key: str) -> str:
        db_value = self._repo.get_setting(key)
        if db_value is not None:
            return db_value
        env_var, default = _KEY_MAP.get(key, ("", ""))
        if env_var:
            env_value = os.getenv(env_var)
            if env_value is not None:
                return env_value
        return default

    def get_bool(self, key: str) -> bool:
        return self.get(key).strip().lower() in ("1", "true", "yes", "on")

    def get_float(self, key: str, default: float | None = None) -> float:
        """The setting as a finite float. Unparseable, NaN or infinite values fall back to
        `default`, which itself defaults to the key's built-in default (so it lives only in _KEY_MAP)."""
        if default is None:
            default = float(_KEY_MAP[key][1])
        try:
            value = float(self.get(key))
        except (TypeError, ValueError):
            return default
        return value if math.isfinite(value) else default

    def get_int(self, key: str, default: int | None = None) -> int:
        """The setting as an int; unparseable values fall back like `get_float`."""
        if default is None:
            default = int(_KEY_MAP[key][1])
        try:
            return int(self.get(key).strip())
        except (TypeError, ValueError):
            return default

    def get_all(self) -> dict[str, str]:
        db_values = self._repo.get_all_settings()
        result: dict[str, str] = {}
        for key, (env_var, default) in _KEY_MAP.items():
            if key in db_values:
                result[key] = db_values[key]
            else:
                env_value = os.getenv(env_var)
                result[key] = env_value if env_value is not None else default
        return result

    def save(self, settings: dict[str, str]) -> None:
        filtered = {k: v for k, v in settings.items() if k in _KEY_MAP}
        self._repo.save_settings(filtered)
