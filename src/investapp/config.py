import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# The Windows installer leaves this marker beside the program.
INSTALLED_MARKER = "installed-by-setup.txt"


def _data_root() -> Path:
    """Where `data/` and `.env` live. The Windows installer replaces the program's folder at each
    update and removes it when uninstalled, so there the person's records are kept apart."""
    local = os.getenv("LOCALAPPDATA")
    if local and (PROJECT_ROOT / INSTALLED_MARKER).exists():
        return Path(local) / "InvestApp"
    return PROJECT_ROOT


DATA_ROOT = _data_root()
load_dotenv(DATA_ROOT / ".env")

# The app links here from every page. If you change InvestApp and let others use your version over a
# network, section 13 of the AGPL-3.0 requires offering them its source: point this at your copy.
SOURCE_URL = "https://github.com/TheMattHub/InvestApp"


@dataclass(frozen=True)
class Settings:
    app_name: str
    environment: str
    base_currency: str
    database_path: str
    monitor_interval_minutes: int
    timezone: str
    digest_hour: int
    market_provider: str
    notification_email_from: str
    web_host: str
    web_port: int
    smtp_host: str
    smtp_port: int
    smtp_username: str
    smtp_password: str
    telegram_bot_token: str
    alpha_vantage_key: str
    twelve_data_key: str
    auth_username: str
    auth_password: str
    github_token: str
    github_repo: str
    backup_username: str
    db_backup_keep: int
    backfill_enabled: bool
    fundamentals_enabled: bool
    backfill_top_n: int
    backfill_years: int
    backfill_max_workers: int


def resolve_path(path_value: str) -> Path:
    candidate = Path(path_value)
    if candidate.is_absolute():
        return candidate
    return DATA_ROOT / candidate


@lru_cache
def get_settings() -> Settings:
    return Settings(
        app_name=os.getenv("INVESTAPP_NAME", "InvestApp"),
        environment=os.getenv("INVESTAPP_ENV", "development"),
        base_currency=os.getenv("INVESTAPP_BASE_CURRENCY", "EUR"),
        database_path=os.getenv("INVESTAPP_DATABASE_PATH", "data/investapp.db"),
        monitor_interval_minutes=int(
            os.getenv("INVESTAPP_MONITOR_INTERVAL_MINUTES", "30")
        ),
        timezone=os.getenv("INVESTAPP_TIMEZONE", "Europe/Rome"),
        digest_hour=int(os.getenv("INVESTAPP_DIGEST_HOUR", "18")),
        market_provider=os.getenv("INVESTAPP_MARKET_PROVIDER", "multi"),
        notification_email_from=os.getenv(
            "INVESTAPP_NOTIFICATION_EMAIL_FROM",
            "alerts@example.com",
        ),
        web_host=os.getenv("INVESTAPP_WEB_HOST", "127.0.0.1"),
        web_port=int(os.getenv("INVESTAPP_WEB_PORT", "8765")),
        smtp_host=os.getenv("INVESTAPP_SMTP_HOST", ""),
        smtp_port=int(os.getenv("INVESTAPP_SMTP_PORT", "587")),
        smtp_username=os.getenv("INVESTAPP_SMTP_USERNAME", ""),
        smtp_password=os.getenv("INVESTAPP_SMTP_PASSWORD", ""),
        telegram_bot_token=os.getenv("INVESTAPP_TELEGRAM_BOT_TOKEN", ""),
        alpha_vantage_key=os.getenv("INVESTAPP_ALPHA_VANTAGE_KEY", ""),
        twelve_data_key=os.getenv("INVESTAPP_TWELVE_DATA_KEY", ""),
        auth_username=os.getenv("INVESTAPP_AUTH_USERNAME", ""),
        auth_password=os.getenv("INVESTAPP_AUTH_PASSWORD", ""),
        github_token=os.getenv("INVESTAPP_GITHUB_TOKEN", ""),
        github_repo=os.getenv("INVESTAPP_GITHUB_REPO", ""),
        backup_username=os.getenv("INVESTAPP_BACKUP_USERNAME", ""),
        db_backup_keep=int(os.getenv("INVESTAPP_DB_BACKUP_KEEP") or "0"),
        backfill_enabled=os.getenv("INVESTAPP_BACKFILL_ENABLED", "1").lower() not in ("0", "false", "no"),
        fundamentals_enabled=os.getenv("INVESTAPP_FUNDAMENTALS_ENABLED", "1").lower() not in ("0", "false", "no"),
        backfill_top_n=int(os.getenv("INVESTAPP_BACKFILL_TOP_N", "400")),
        backfill_years=int(os.getenv("INVESTAPP_BACKFILL_YEARS", "10")),
        backfill_max_workers=int(os.getenv("INVESTAPP_BACKFILL_MAX_WORKERS", "4")),
    )
