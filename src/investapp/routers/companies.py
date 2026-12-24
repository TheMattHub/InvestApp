"""The two checks on a company, for the chart and deep dive dialogs."""
import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter

from investapp.models import CompanyChecks
from investapp.routers import prices
from investapp.services.company_checks import CompanyCheckService
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/companies", tags=["companies"])

_repository = AppRepository()


def _ensure_recent_price(symbol: str) -> None:
    today = datetime.now(UTC).date()
    last = _repository.get_latest_price_snapshot(symbol)
    if last is not None and last.recorded_at[:10] >= (today - timedelta(days=7)).isoformat():
        return
    try:
        start = (today - timedelta(days=30)).isoformat()
        if rows := prices._yahoo.fetch_historical_prices(symbol, start, today.isoformat()):
            _repository.bulk_save_price_snapshots(rows)
    except Exception:
        logger.warning("No recent price for the checks on %s", symbol, exc_info=True)


@router.get("/{symbol}/checks")
def company_checks(symbol: str) -> CompanyChecks:
    symbol = symbol.strip().upper()
    service = CompanyCheckService(_repository)
    if service.is_company(symbol):
        _ensure_recent_price(symbol)
    return service.run(symbol)
