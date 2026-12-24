"""What each Claude model costs, read from Anthropic's price page.

The API that lists models has no prices, so the price table of the documentation is read instead
(its Markdown edition). Every row is checked before it counts, because the budget cap depends on it:
a price that can't be read or looks wrong is left out, and a built-in or the highest known price is
used in its place. Nothing about the person is sent: it is one plain download of a public page.
"""
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime

import httpx

from investapp.services.app_settings import AppSettingsService
from investapp.storage import AppRepository

logger = logging.getLogger(__name__)

PRICES_URL = "https://platform.claude.com/docs/en/about-claude/pricing.md"
_STORED = "ai_price_list"  # in app_settings; not one of the settings a person can edit


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens. A few models cost more for the whole request once its prompt is
    longer than `long_over` tokens; `long` then holds (input, output, cache read, cache write)."""
    input: float
    output: float
    cache_read: float
    cache_write: float
    long_over: int | None = None
    long: tuple[float, float, float, float] | None = None
    retired: bool = False

    def rates(self, prompt_tokens: int) -> tuple[float, float, float, float]:
        if self.long and self.long_over is not None and prompt_tokens > self.long_over:
            return self.long
        return self.input, self.output, self.cache_read, self.cache_write


# As published on 2026-12-24. Used until the page has been read, and to tell whether it looks right.
# Holds the models a refused request can be passed to, not only those a person would choose.
BUILT_IN: dict[str, ModelPrice] = {
    "claude-haiku-5-5": ModelPrice(0.10, 0.50, 0.01, 0.125, 100_000, (0.50, 2.50, 0.05, 0.625)),
    "claude-sonnet-5": ModelPrice(2.00, 10.00, 0.20, 2.50),
    "claude-sonnet-5-5": ModelPrice(2.00, 10.00, 0.10, 2.50),
    "claude-sonnet-5-6": ModelPrice(2.00, 10.00, 0.10, 2.50),
    "claude-opus-4-8": ModelPrice(5.00, 25.00, 0.50, 6.25),
    "claude-opus-5": ModelPrice(5.00, 25.00, 0.50, 6.25),
    "claude-opus-5-5": ModelPrice(4.00, 20.00, 0.20, 5.00),
    "claude-opus-5-6": ModelPrice(4.00, 20.00, 0.20, 5.00),
    "claude-fable-5-1": ModelPrice(10.00, 50.00, 0.25, 12.50),
    "claude-fable-5-2": ModelPrice(8.00, 40.00, 0.20, 10.00),
}
_MAX_CHANGE = 3.0  # a known model's price moving further than this is taken for a misread page
_MIN_KNOWN = 3  # this many known models must be on the page with a believable price

_COLUMNS = {"input": "base input", "output": "output", "cache_read": "cache hits", "cache_write": "5m cache"}
_PRICE = re.compile(r"\$(\d+(?:\.\d+)?) / MTok")
_NAME = re.compile(r"Claude [A-Z][a-z]+ \d+(?:\.\d+)?")
_LONG = re.compile(r"for prompts over ([\d,]+) tokens")
_DATED = re.compile(r"-\d{8}$")


class PricePageError(Exception):
    """The page could not be read as a price list."""


def find_price(prices: Mapping[str, ModelPrice], model: str) -> ModelPrice | None:
    return prices.get(model) or prices.get(_DATED.sub("", model))


def highest(prices: Mapping[str, ModelPrice]) -> tuple[float, float, float, float]:
    """The highest price of each kind among models still served, for a model with no known price."""
    served = [r for p in prices.values() if not p.retired for r in (p.rates(0), p.long or p.rates(0))]
    return tuple(max(column) for column in zip(*served, strict=True))  # type: ignore[return-value]


def _believable(p: ModelPrice) -> bool:
    return all(0.01 <= i <= 100 and 2 <= o / i <= 15 and 0 < read <= i <= write <= 2 * i
               for i, o, read, write in (p.rates(0), p.long or p.rates(0)))


def _close(new: ModelPrice, known: ModelPrice) -> bool:
    return all(b / _MAX_CHANGE <= a <= b * _MAX_CHANGE
               for a, b in zip(new.rates(0)[:2], known.rates(0)[:2], strict=True))


def parse(page: str) -> tuple[dict[str, ModelPrice], list[str]]:
    """(prices by model id, known models whose price looked wrong). Raises PricePageError."""
    rows: list[list[str]] = []
    for line in page.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.startswith("|") else []
        if rows and not cells:
            break  # the end of the table
        if rows or (cells and cells[0] == "Model" and any("cache" in c.lower() for c in cells)):
            rows.append(cells)
    if not rows:
        raise PricePageError("no price table found")
    titles = [t.lower() for t in rows[0]]
    try:
        where = {k: next(i for i, t in enumerate(titles) if t.startswith(start)) for k, start in _COLUMNS.items()}
    except StopIteration:
        raise PricePageError("the price table has other columns") from None

    found: dict[str, ModelPrice] = {}
    longer: dict[str, tuple[int, ModelPrice]] = {}
    for cells in rows[1:]:
        name = _NAME.match(cells[0])
        matches = {k: _PRICE.match(cells[i]) if i < len(cells) else None for k, i in where.items()}
        if not name or not all(matches.values()):
            continue
        model = name.group().lower().replace(" ", "-").replace(".", "-")
        price = ModelPrice(**{k: float(m.group(1)) for k, m in matches.items() if m},
                           retired="retired" in cells[0].lower())
        if long := _LONG.search(cells[0]):
            longer[model] = (int(long.group(1).replace(",", "")), price)
        elif model in found:  # two rows we can't tell apart: count the dearer one
            a, b = found[model].rates(0), price.rates(0)
            found[model] = ModelPrice(*map(max, a, b), retired=price.retired and found[model].retired)
        else:
            found[model] = price
    for model, (over, price) in longer.items():
        if model in found:
            found[model] = replace(found[model], long_over=over, long=price.rates(0))

    wrong = [m for m, p in found.items() if not _believable(p) or (m in BUILT_IN and not _close(p, BUILT_IN[m]))]
    good = {m: p for m, p in found.items() if m not in wrong}
    if len(BUILT_IN.keys() & good.keys()) < _MIN_KNOWN:
        raise PricePageError("the prices look wrong")
    return good, wrong


class PriceBook:
    """The prices in use: the built-in ones, overruled by those last read from the page."""

    def __init__(self, repo: AppRepository) -> None:
        self._repo = repo

    def _stored(self) -> dict:
        try:
            data = json.loads(self._repo.get_setting(_STORED) or "{}")
            read = {m: ModelPrice(**{**p, "long": tuple(p["long"]) if p["long"] else None})
                    for m, p in data.get("prices", {}).items()}
            return {**data, "prices": read}
        except (ValueError, TypeError, KeyError, AttributeError):
            logger.warning("The stored AI price list can't be read; using the built-in prices")
            return {"prices": {}}

    def prices(self) -> dict[str, ModelPrice]:
        return {**BUILT_IN, **self._stored()["prices"]}

    def refresh(self, transport: httpx.BaseTransport | None = None) -> None:
        """Read the page and keep its prices. A failure keeps the last good ones and says why."""
        now = datetime.now(UTC).isoformat()
        kept = self._stored()
        try:
            with httpx.Client(timeout=15, follow_redirects=True, transport=transport) as http:
                response = http.get(PRICES_URL)
                response.raise_for_status()
            prices, wrong = parse(response.text)
        except (httpx.HTTPError, PricePageError) as exc:
            logger.warning("AI prices not updated: %s", exc)
            problem = ("Anthropic's price page could not be read as expected." if isinstance(exc, PricePageError)
                       else "Anthropic's price page could not be reached.")
            data = {"checked_at": kept.get("checked_at"), "prices": kept["prices"], "problem": problem,
                    "wrong": kept.get("wrong", [])}
        else:
            data = {"checked_at": now, "prices": prices, "problem": None, "wrong": wrong}
        data["prices"] = {m: asdict(p) for m, p in data["prices"].items()}
        self._repo.save_settings({_STORED: json.dumps(data)})

    def overview(self, models: dict[str, str]) -> dict:
        """For the Settings page: the price of each chosen model (`models`: use -> model id)."""
        stored = self._stored()
        prices = {**BUILT_IN, **stored["prices"]}
        chosen = {}
        for use, model in models.items():
            price = find_price(prices, model)
            source = ("highest" if price is None else
                      "page" if find_price(stored["prices"], model) else "built_in")
            rates = price.rates(0) if price else highest(prices)
            chosen[use] = {"model": model, "input": rates[0], "output": rates[1], "source": source,
                           "looks_wrong": _DATED.sub("", model) in stored.get("wrong", []),
                           "long_over": price.long_over if price else None}
        return {"chosen": chosen, "checked_at": stored.get("checked_at"), "problem": stored.get("problem"),
                "models": sorted(m for m, p in prices.items() if not p.retired)}


def run_daily() -> None:
    """Only while Claude is in use: otherwise the app has no reason to contact Anthropic."""
    repo = AppRepository()
    if AppSettingsService(repo).get("ai_provider") == "anthropic":
        PriceBook(repo).refresh()
