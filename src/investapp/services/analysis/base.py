"""Analyst interface, run context and the regional benchmark mapping."""
from abc import ABC, abstractmethod
from dataclasses import dataclass

from investapp.models import AnalystView, FundamentalsSnapshot
from investapp.services.ai_client import AiClient
from investapp.storage import AppRepository

# Order matters: the first region of the asset found here wins. All four are curated
# UCITS ETFs in data/universes/etfs_ucits.csv, so they always have price history.
_BENCHMARKS: list[tuple[str, str]] = [
    ("United States", "CSPX.L"),
    ("Europe", "EXSA.DE"),
    ("Emerging Markets", "EIMI.L"),
]
DEFAULT_BENCHMARK = "SWDA.L"


def benchmark_for(regions: list[str]) -> str:
    """Benchmark symbol for an asset's regions (mapping order, not the asset's tag order)."""
    for region, symbol in _BENCHMARKS:
        if region in regions:
            return symbol
    return DEFAULT_BENCHMARK


@dataclass
class AnalysisContext:
    repo: AppRepository
    client: AiClient | None  # None when AI is not configured
    as_of: str


class Analyst(ABC):
    name: str
    horizon_days: int
    prompt_version: str

    @abstractmethod
    def analyse(
        self, symbol: str, snapshot: FundamentalsSnapshot, context: AnalysisContext
    ) -> AnalystView:
        """Return a view for one symbol; abstain (abstained=True) rather than guess."""
