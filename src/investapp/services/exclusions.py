"""What the profile leaves out: sectors, by the tags of the asset lists, and topics such as tobacco,
by the industry Yahoo gives for a company.

An industry is a company's main business, so a topic finds tobacco makers but not the shops that
sell their products. Funds have no industry: what they hold is not checked, and the app says so.
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from investapp.config import get_settings
from investapp.models import AssetCandidate, UserProfile
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

# Topic -> the industries it covers.
_TOPICS = {
    "tobacco": re.compile(r"tobacco", re.I),
    "weapons": re.compile(r"defen[sc]e\b", re.I),  # Yahoo has one industry for aerospace and defence
    "gambling": re.compile(r"gambling|casino", re.I),
    "alcohol": re.compile(r"brewer|winer|distiller", re.I),
    "fossil fuels": re.compile(r"oil & gas|\bcoal\b", re.I),
}
_WORDS = {
    "cigarettes": "tobacco", "smoking": "tobacco",
    "weapon": "weapons", "arms": "weapons", "defence": "weapons", "defense": "weapons", "military": "weapons",
    "aerospace and defense": "weapons", "aerospace and defence": "weapons",
    "betting": "gambling", "casinos": "gambling", "alcoholic drinks": "alcohol", "fossil fuel": "fossil fuels",
}
TOPIC_LABELS = {
    "tobacco": "Tobacco", "weapons": "Weapons and defence", "gambling": "Gambling", "alcohol": "Alcohol",
    "fossil fuels": "Oil, gas and coal",
}
HOW_TOPICS_WORK = (
    "Tobacco, weapons, gambling, alcohol and fossil fuels are recognised by a company's main business. "
    "Weapons means the whole aerospace and defence industry. Funds are not checked and may hold such companies.")
_KEEP = timedelta(days=180)
_GIVE_UP_AFTER = 5  # answers missing in a row: Yahoo is down or refuses
_running = threading.Lock()


def topic(word: str) -> str | None:
    word = " ".join(word.lower().replace("-", " ").split())
    word = _WORDS.get(word, word)
    return word if word in _TOPICS else None


def _tag(word: str) -> str:
    return "-".join(word.lower().split())


@lru_cache(maxsize=1)
def _industries(database_path: str) -> dict[str, str]:
    return AppRepository().get_industries()


def _industry(symbol: str) -> str:
    return _industries(str(get_settings().database_path)).get(symbol, "")


def matches(profile: UserProfile, asset: AssetCandidate, *, main_only: bool = False) -> list[str]:
    """What the profile leaves out that applies to this asset. main_only looks at its first sector only."""
    sectors = {_tag(s) for s in (asset.sectors[:1] if main_only else asset.sectors)}
    found = []
    for word in profile.excluded_sectors:
        name = topic(word)
        if _tag(word) in sectors or name and _TOPICS[name].search(_industry(asset.symbol)):
            found.append(word)
    return sorted(found)


def unknown(profile: UserProfile) -> list[str]:
    """Words in the profile that nothing in the app can recognise."""
    from investapp.catalog import load_catalog

    if not profile.excluded_sectors:
        return []
    tags = {_tag(s) for a in load_catalog() for s in a.sectors}
    return [w for w in profile.excluded_sectors if topic(w) is None and _tag(w) not in tags]


def _to_check(repo: AppRepository) -> list[str]:
    from investapp.catalog import load_universe

    assets = {a.symbol: a for a in load_universe()}
    for e in repo.get_watchlist():
        assets.setdefault(e.symbol, None)
    # An asset outside the lists may be a share, so it is looked up too.
    return [s for s, a in assets.items() if a is None or a.asset_type == "stock"]


def unchecked(repo: AppRepository, profile: UserProfile) -> int:
    """How many shares can't be compared with the topics the profile leaves out."""
    if not any(topic(w) for w in profile.excluded_sectors):
        return 0
    return sum(1 for s in _to_check(repo) if not _industry(s))


def _fetch_industry(symbol: str) -> str | None:
    from investapp.services.providers import YahooQuoteProvider

    return YahooQuoteProvider().fetch_industry(symbol)


def refresh(repo: AppRepository) -> int:
    """Look up the industries that are missing or old. Does nothing while no topic is left out."""
    stored = repo.get_profile()
    if stored is None or not any(topic(w) for w in stored[0].excluded_sectors):
        return 0
    if not _running.acquire(blocking=False):
        return 0
    try:
        known = repo.get_industries(since=(datetime.now(UTC) - _KEEP).isoformat())
        missing = [s for s in _to_check(repo) if s not in known]
        saved = silent = 0
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="industry") as pool:
            for i in range(0, len(missing), 40):
                part = missing[i:i + 40]
                found = {}
                for symbol, industry in zip(part, pool.map(_fetch_industry, part)):
                    silent = silent + 1 if industry is None else 0
                    if industry is not None:
                        found[symbol] = industry
                    if silent >= _GIVE_UP_AFTER:
                        break
                repo.save_industries(found)
                _industries.cache_clear()
                saved += len(found)
                if silent >= _GIVE_UP_AFTER:
                    logger.warning("Yahoo gives no industries now; the daily job tries again")
                    break
        return saved
    finally:
        _running.release()


def refresh_soon(repo: AppRepository) -> None:
    """After the profile changed: in the background, since the first time takes about a minute."""
    def run() -> None:
        try:
            refresh(repo)
        except Exception:
            logger.warning("Could not look up industries; the daily job tries again", exc_info=True)

    stored = repo.get_profile()
    if stored and any(topic(w) for w in stored[0].excluded_sectors):
        threading.Thread(target=run, name="industries", daemon=True).start()


def run_daily() -> None:
    refresh(AppRepository())

