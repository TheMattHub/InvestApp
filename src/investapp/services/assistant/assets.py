"""Find the asset a person means by a ticker, an ISIN or (part of) its name. Local only."""
import difflib
import re
from collections.abc import Iterable

from investapp.models import AssetCandidate

MAX_MATCHES = 5

_ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")
# Endings people leave out: "Apple" means "Apple Inc.".
_NAME_ENDINGS = frozenset({
    "inc", "incorporated", "corp", "corporation", "plc", "spa", "ag", "sa", "nv", "se", "co",
    "company", "ltd", "limited", "holdings", "group", "the",
})


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower().replace(".", "").replace("&", " "))


def _core_name(name: str) -> list[str]:
    return [w for w in _words(name) if w not in _NAME_ENDINGS]


def find_assets(phrase: str, pool: Iterable[AssetCandidate], best_first: bool = False) -> list[AssetCandidate]:
    """Best matches first, at most MAX_MATCHES + 1 so a caller can tell that there are more.

    One result means the phrase names that asset; several mean the person has to pick. An exact
    ticker or ISIN wins over names, and an exact name over names that only contain the words. `best_first`
    says that the pool is already in a good order, such as bigger companies first."""
    phrase = phrase.strip().strip(".,;\"'")
    if not phrase:
        return []
    assets = list({a.symbol.upper(): a for a in pool}.values())
    upper = phrase.upper()

    if _ISIN_RE.fullmatch(upper):
        return [a for a in assets if (a.isin or "").upper() == upper][: MAX_MATCHES + 1]
    exact = [a for a in assets if a.symbol.upper() == upper]
    if exact:
        return exact
    # "VWCE" for "VWCE.DE". Several listings of one ticker are a real choice.
    same_ticker = [a for a in assets if a.symbol.upper().split(".")[0] == upper]
    if same_ticker:
        return sorted(same_ticker, key=lambda a: a.symbol)[: MAX_MATCHES + 1]

    wanted = _core_name(phrase) or _words(phrase)
    if not wanted:
        return []
    same_name = [a for a in assets if _core_name(a.name) == wanted]
    if same_name:
        return same_name[: MAX_MATCHES + 1]
    partial = [
        a for a in assets
        if all(any(w.startswith(x) for w in _words(a.name)) for x in wanted)
    ]
    partial.sort(key=lambda a: (_core_name(a.name)[: len(wanted)] != wanted,
                                *(() if best_first else (len(a.name), a.symbol))))
    return partial[: MAX_MATCHES + 1]


def similar_assets(phrase: str, pool: Iterable[AssetCandidate]) -> list[AssetCandidate]:
    """Close spellings, for a typo or a misheard name ("Volkswagon", "enell"). These are guesses:
    offer them as a question and never act on one."""
    wanted = " ".join(_core_name(phrase) or _words(phrase))
    if len(wanted) < 3:
        return []
    joined = wanted.replace(" ", "")  # a ticker spelled out loud: "V W C E"
    scored = []
    for a in {a.symbol.upper(): a for a in pool}.values():
        name = _core_name(a.name)
        parts = [" ".join(name), " ".join(name[: len(wanted.split())])]
        score = max(difflib.SequenceMatcher(None, wanted, p).ratio() for p in parts)
        if joined.upper() == a.symbol.upper().split(".")[0]:
            score = 1.0
        if score >= 0.75:
            scored.append((-score, len(a.name), a.symbol, a))
    return [s[-1] for s in sorted(scored, key=lambda s: s[:3])[:MAX_MATCHES]]
