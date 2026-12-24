"""Understands plain requests with rules, so the assistant works without any AI.

`parse(text)` returns an Intent or None. It reads one request at a time, in English. It never
guesses a figure: "1.250" can be 1250 or 1.25, so it raises AmbiguousNumber and the person picks.
"""
import calendar
import difflib
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any


@dataclass(frozen=True)
class Intent:
    kind: str
    args: dict[str, Any] = field(default_factory=dict)


class AmbiguousNumber(ValueError):
    def __init__(self, token: str) -> None:
        super().__init__(token)
        self.token = token
        digits = re.sub(r"\D", "", token)
        self.readings = (digits, f"{float(re.sub(r'[.,]', '.', token)):g}")


class CommandError(ValueError):
    """Understood, but not possible as written. The message is shown to the person."""


_NUM = r"\d(?:[\d.,'\u00a0]*\d)?(?:\s?k\b)?"
CURRENCIES = {"€": "EUR", "$": "USD", "£": "GBP", "euro": "EUR", "euros": "EUR", "eur": "EUR",
             "pence": "GBp", "gbx": "GBp", "dollar": "USD", "dollars": "USD", "usd": "USD", "pounds": "GBP", "gbp": "GBP",
             "chf": "CHF", "sek": "SEK", "dkk": "DKK", "nok": "NOK", "hkd": "HKD", "jpy": "JPY"}
CURRENCY = r"(?:[€$£]|\b(?:" + "|".join(k for k in CURRENCIES if k.isalpha()) + r")\b)"
MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}
_MONTH = r"(?P<{}>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"


def to_number(token: str) -> float:
    """Reads 1250 / 1,250.50 / 1.250,50 / 10k. Raises AmbiguousNumber for 1.250 and 1,250."""
    token = token.strip()
    factor = 1000 if token[-1:].lower() == "k" else 1
    raw = re.sub(r"[\s\u00a0'kK]", "", token)
    if re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", raw) and factor == 1:
        raise AmbiguousNumber(raw)
    if re.fullmatch(r"\d{1,3}(?:([.,])\d{3})(?:\1\d{3})+", raw):  # 1.250.000
        raw = re.sub(r"[.,]", "", raw)
    else:
        last = max(raw.rfind("."), raw.rfind(","))
        if last >= 0:
            raw = re.sub(r"[.,]", "", raw[:last]) + "." + raw[last + 1:]
    return float(raw) * factor


_ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_ONES |= {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000}
_WORD = "(?:" + "|".join([*_ONES, *_SCALES]) + ")"
_SPELLED_RE = re.compile(
    rf"\b(?P<run>(?:an?\s+(?=(?:hundred|thousand|million)\b))?{_WORD}"
    rf"(?:(?:\s+and\s+|[\s-]+){_WORD})*)(?=\s+(?:more\s+)?(?:shares?|units?|euros?|dollars?|pounds?|percent|per cent)\b)",
    re.IGNORECASE)


def digits(text: str) -> str:
    """Turns "forty shares" into "40 shares": speech often spells amounts out. English, and only before a
    unit or a currency, so that a name such as Capital One stays as it is."""
    def swap(m: re.Match) -> str:
        total = part = 0
        for word in re.findall(r"[a-z]+", m["run"].lower()):
            if word in _ONES:
                part += _ONES[word]
            elif word == "hundred":
                part = (part or 1) * 100
            elif word in _SCALES:
                total, part = total + (part or 1) * _SCALES[word], 0
        return str(total + part)
    return re.sub(r"(\d) ?(?:percent|per cent)\b", r"\1%", _SPELLED_RE.sub(swap, text), flags=re.IGNORECASE)


# --- Dates -----------------------------------------------------------------------------------

_DATE_PATTERNS = [
    r"(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})",
    r"(?P<d>\d{1,2})[/.](?P<m>\d{1,2})[/.](?P<y>\d{4})",
    r"(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH.format("mon") + r",?\s+(?P<y>\d{4})",
    _MONTH.format("mon") + r"\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y>\d{4})",
    _MONTH.format("mon") + r"\s+(?P<y>\d{4})",
    r"(?P<word>today|yesterday)",
]


def _take_date(text: str, today: date, future: bool = False) -> tuple[str, str | None, bool]:
    """(text without the date, ISO date, whether the day was assumed)."""
    for pattern in _DATE_PATTERNS:
        m = re.search(r"(?:,?\s*\b(?:on|in|since)\s+)?(?<![\w.,/-])" + pattern + r"(?![\w/-])",
                      text, re.IGNORECASE)
        if m is None:
            continue
        g = m.groupdict()
        assumed = False
        if g.get("word"):
            found = today - timedelta(days=g["word"].lower() == "yesterday")
        else:
            month = MONTHS[g["mon"].lower()] if g.get("mon") else int(g["m"])
            assumed = not g.get("d")
            try:
                found = date(int(g["y"]), month, int(g.get("d") or 1))
            except ValueError as exc:
                raise CommandError(f"{m.group().strip()} is not a date. Write it as 2024-03-31.") from exc
        if found > today and not future:
            raise CommandError("The purchase date is in the future.")
        return (text[:m.start()] + " " + text[m.end():]).strip(), found.isoformat(), assumed
    return text, None, False


def _take_price(text: str) -> tuple[str, float | None, str | None]:
    m = re.search(rf"\s*(?:\bat\b|@)\s*(?P<a>{CURRENCY})?\s*(?P<n>{_NUM})\s*(?P<b>{CURRENCY})?"
                  r"(?:\s*(?:each|a share|per share|per unit))?", text, re.IGNORECASE)
    if m is None:
        return text, None, None
    cur = m["a"] or m["b"]
    return ((text[:m.start()] + " " + text[m.end():]).strip(), to_number(m["n"]),
            CURRENCIES[cur.lower()] if cur else None)


# --- Requests --------------------------------------------------------------------------------

_SHARES = r"(?:shares?|units?|pieces?|pcs)?\s*(?:of\s+|in\s+)?(?:my\s+)?"
_PORTIONS = {"half": 0.5, "a half": 0.5, "a third": 1 / 3, "a quarter": 0.25, "all": 1.0,
             "everything": 1.0}
_RISKS = ("conservative", "balanced", "growth", "aggressive")
_CAP_WORDS = {"stock": "single_stock", "company": "single_stock", "share": "single_stock",
              "sector fund": "sector_fund", "sector": "sector", "region": "region"}
_PAGES = {"portfolio": "portfolio", "holdings": "portfolio", "watchlist": "watchlist",
          "markets": "markets", "news": "news", "profile": "profile", "alerts": "system",
          "dashboard": "dashboard", "plan": "dashboard", "settings": "config", "backup": "data",
          "backups": "data", "practice": "practice", "notifications": "notifications", "system": "system"}
# The words requests are made of, to find the one meant by a slip of the keys.
_VOCABULARY = ("watch follow unwatch unfollow bought sold remind reminder reminders remove delete show open import "
               "exclude avoid prefer invest undo portfolio watchlist holdings settings profile markets practice "
               "every month week monthly weekly tomorrow shares price change correct").split()


def _m(pattern: str, text: str) -> re.Match | None:
    return re.fullmatch(pattern, text, re.IGNORECASE)


def _split_names(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", text) if p.strip()]


def without_slips(text: str) -> str | None:
    """The request with misspelt command words put right ("whatch enel"), or None when none is found. A guess:
    offer it, never act on it."""
    def right(m: re.Match) -> str:
        word = m[0].lower()
        if len(word) < 4 or word in _VOCABULARY or m[0].isupper():
            return m[0]
        return next(iter(difflib.get_close_matches(word, _VOCABULARY, 1, 0.8)), m[0])
    fixed = re.sub(r"[^\W\d_]+", right, text)
    return fixed if fixed != text else None


def parse(text: str, today: date | None = None) -> Intent | None:
    today = today or date.today()
    t = re.sub(r"\s+", " ", text).strip().rstrip(".!?").strip()
    if _m(r"(?:hi|hello|hey|ciao|good (?:morning|afternoon|evening))(?: there)?", t):
        return Intent("help")
    t = re.sub(r"^(?:hi|hello|hey|ciao|good (?:morning|afternoon|evening))(?: there)?\s*[,!.]\s*", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^(?:please|can you|could you|i want to|i would like to|i'd like to)\s+", "", t,
               flags=re.IGNORECASE)
    t = re.sub(r",?\s+please$", "", t, flags=re.IGNORECASE)
    if not t:
        return None
    for reader in (_general, _remind, _profile, _cap, _cannot, _watch, _correct, _trade):
        intent = reader(t, today)
        if intent is not None:
            return intent
    return None


def _cannot(t: str, today: date) -> Intent | None:
    """Requests that are clear but have to be made another way, so that they don't end as "I didn't understand"."""
    money = rf"(?:{CURRENCY}\s*{_NUM}|{_NUM}\s*{CURRENCY})"
    if _m(r"(?:i(?:'ve| have)? )?(?:just )?(?:received|got|record|add)?(?: an?| my| the)? ?(?:dividend|coupon)\b.*"
          r"|.+ paid (?:me )?.*\b(?:dividend|coupon)\b.*", t):
        return Intent("hint", {"about": "dividend"})
    if _m(r"(?:alert|warn|notify|tell|message) me (?:when|if|once) .+", t):
        return Intent("hint", {"about": "price_alert"})
    if _m(rf"(?:i(?:'ve| have)? )?(?:just )?(?:add|buy|bought|put|invested|invest|own|have) (?:another |about )?{money} (?:worth )?(?:of|in|into) .+", t):
        return Intent("hint", {"about": "amount"})
    return None


_WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_REPEATS = {"daily": "day", "weekly": "week", "monthly": "month", "quarterly": "quarter", "yearly": "year"}


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


_NO_CLUE = frozenset("the my a an to about of for that this me one all every on in it".split())


def _unremind(t: str) -> Intent | None:
    """"remove the reminder to invest", "cancel all my reminders", "stop reminding me to invest"."""
    every, number = False, None
    if m := _m(r"(?:stop reminding me|don'?t remind me)(?: any ?more)?(?: (.+?))?(?: any ?more)?", t):
        clue = m[1] or ""
    else:
        m = _m(r"(?:ok(?:ay)?,? )?(?:now |then )?(?:remove|delete|cancel|clear|drop|forget|stop|turn off) (.+)", t)
        if m is None:
            return None
        words = m[1].split(",")[0].split()  # "remove the reminder, it was just a test"
        # A slip of the keys such as "reminedr" is still a reminder.
        spot = next((i for i, w in enumerate(words[:4])
                     if difflib.get_close_matches(w.lower(), ["reminder", "reminders"], 1, 0.85)), None)
        if spot is None:
            return None
        every = words[spot].lower().endswith("s") or "all" in (w.lower() for w in words[:spot])
        if spot + 1 < len(words) and (found := re.fullmatch(r"#(\d{1,9})", words[spot + 1])):
            number = int(found[1])
        clue = " ".join(words[:spot] + words[spot + 1:])
    found = [_REPEATS.get(w, w) for w in re.findall(r"\w+", clue.lower()) if w not in _NO_CLUE]
    return Intent("unremind", {"words": found, "every": every, "number": number})


def _remind(t: str, today: date) -> Intent | None:
    """"remind me to rebalance on 1 March 2027", "remind me every month on the 5th to invest"."""
    if removal := _unremind(t):
        return removal
    m = _m(r"(?:set (?:a |me a )?reminder|remind me)\b[:,]? ?(.*)", t)
    if m is None:
        return None
    text, due, repeat, day = m[1], None, None, None

    def take(pattern: str) -> re.Match | None:
        nonlocal text
        found = re.search(rf"(?:^|(?<=\s))(?:{pattern})(?=\s|,|$)", text, re.IGNORECASE)
        if found:
            text = f"{text[:found.start()]} {text[found.end():]}".strip(" ,")
        return found

    if found := take(r"(?:every|each) (day|week|month|quarter|year)|(daily|weekly|monthly|quarterly|yearly)"):
        repeat = (found[1] or _REPEATS[found[2].lower()]).lower()
    if found := take(rf"(every|each|on|next) ({'|'.join(_WEEKDAYS)})"):
        due = today + timedelta(days=(_WEEKDAYS.index(found[2].lower()) - today.weekday() - 1) % 7 + 1)
        if found[1].lower() in ("every", "each"):
            repeat = "week"
    elif found := take(r"on the (\d{1,2})(?:st|nd|rd|th)?(?: of (?:every|each|the) month)?"):
        day = int(found[1])
        if not 1 <= day <= 31:
            raise CommandError("The day of the month goes from 1 to 31.")
        due = today.replace(day=1)
        while (candidate := due.replace(day=min(day, calendar.monthrange(due.year, due.month)[1]))) <= today:
            due = _add_months(due, 1)
        due = candidate
        if "every" in found[0].lower() or "each" in found[0].lower():
            repeat = "month"
    elif take(r"tomorrow"):
        due = today + timedelta(days=1)
    elif found := take(r"in (\d{1,3}|an?|one|two|three|six) (day|week|month|year)s?"):
        count = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "six": 6}.get(found[1].lower()) or int(found[1])
        unit = found[2].lower()
        due = today + timedelta(days=count * (7 if unit == "week" else 1)) if unit in ("day", "week") \
            else _add_months(today, count * (12 if unit == "year" else 1))
    elif found := take(r"next (week|month|year)"):
        due = {"week": today + timedelta(days=7 - today.weekday()), "month": _add_months(today.replace(day=1), 1),
               "year": date(today.year + 1, 1, 1)}[found[1].lower()]
    else:
        text, iso, _ = _take_date(text, today, future=True)
        due = date.fromisoformat(iso) if iso else None
    text = re.sub(r"^(?:(?:to|about|that|of) )+", "", re.sub(r"\s+", " ", text).strip(" ,:"), flags=re.IGNORECASE)
    if not text:
        raise CommandError("What should I remind you of? For example: remind me every month to invest.")
    if due is None and repeat is None:
        raise CommandError("When should I remind you? For example: tomorrow, in two weeks, every month, "
                           "or on 1 March 2027.")
    if due is None:
        due = {"day": today + timedelta(days=1), "week": today + timedelta(days=7 - today.weekday()),
               "month": _add_months(today.replace(day=1), 1), "quarter": _add_months(today.replace(day=1), 3),
               "year": _add_months(today, 12)}[repeat]
    if due <= today:
        raise CommandError("That day has passed. Choose a later one.")
    return Intent("remind", {"what": text[:200], "due": due.isoformat(), "repeat": repeat, "day": day or due.day})


def _general(t: str, today: date) -> Intent | None:
    if _m(r"undo(?: that| it| this| the last(?: change| one)?)?", t):
        return Intent("undo")
    if _m(r"(?:start|run|redo)?\s*(?:the |my )?(?:guided )?(?:set ?up|start over|get started)(?: again)?"
          r"|set (?:me|this|it|my profile) up|set up (?:my )?(?:profile|investapp)", t):
        return Intent("setup")
    if _m(r"(?:import|upload|paste|load)(?: (?:my|a|the))?(?: (?:holdings|portfolio|list|file|csv|csv file|broker file))?", t):
        return Intent("import")
    if _m(r"(?:show |list )?(?:my |all )?reminders|what are my reminders", t):
        return Intent("reminders")
    if _m(r"(?:run |do )?(?:a |the |my )?(?:weekly )?check[- ]?up|check my (?:records|portfolio|data)|what needs (?:my )?attention", t):
        return Intent("checkup")
    if _m(r"(?:please )?(?:pause|stop|halt)(?: all| automatic| the)* trad(?:ing|es)(?: now| please)?", t):
        return Intent("pause_trading")
    if _m(r"thanks|thank you(?: very much| so much)?|thx|grazie", t):
        return Intent("thanks")
    if _m(r"(?:help(?: me)?|what can (?:you|i) do(?: here)?)", t):
        return Intent("help")
    if _m(r"how am i doing|how is my portfolio(?: doing)?|what do i own|how much (?:do i have|have i got|is my portfolio worth)"
          r"|what(?: is|'s) my portfolio worth", t):
        return Intent("show", {"page": "portfolio"})
    m = _m(r"(?:show|open|go to)(?: me)?(?: my| the)? (\w+)(?: page)?", t)
    if m and m[1].lower() in _PAGES:
        return Intent("show", {"page": _PAGES[m[1].lower()]})
    return None


def _profile(t: str, today: date) -> Intent | None:
    m = _m(r"(?:take |i want )?(less|lower|reduce|more|higher|increase)(?: my)? risk", t)
    if m:
        return Intent("risk_step", {"step": 1 if m[1].lower() in ("more", "higher", "increase") else -1})
    m = _m(rf"(?:(?:set|change) )?(?:my )?risk(?: tolerance| level)?(?: to| is)? ({'|'.join(_RISKS)})", t)
    if m:
        return Intent("profile", {"risk_tolerance": m[1].lower()})
    m = (_m(rf"(?:(?:set|change) )?(?:my )?monthly (?:budget|amount|savings|plan)(?: to| is|:)? {CURRENCY}?\s*({_NUM})\s*{CURRENCY}?", t)
         or _m(rf"(?:(?:set|change) )?(?:my )?budget(?: to| is|:)? {CURRENCY}?\s*({_NUM})\s*{CURRENCY}? (?:a|per|every|each) month", t)
         or _m(rf"(?:i )?(?:can |will )?(?:invest|save|put in) {CURRENCY}?\s*({_NUM})\s*{CURRENCY}? (?:a|per|every|each) month", t))
    if m:
        return Intent("profile", {"monthly_budget": to_number(m[1])})
    m = (_m(rf"(?:i have |i've got )?{CURRENCY}?\s*({_NUM})\s*{CURRENCY}? to invest(?: now)?", t)
         or _m(rf"(?:(?:set|change) )?(?:my )?lump sum(?: to| is|:)? {CURRENCY}?\s*({_NUM})\s*{CURRENCY}?", t))
    if m:
        return Intent("profile", {"lump_sum_amount": to_number(m[1])})
    m = _m(r"(?:(?:set|change) )?(?:my )?(?:horizon(?: to| is)? )?(short|medium|long)(?:[- ]term)?(?: horizon)?", t)
    if m and "horizon" in t.lower():
        return Intent("profile", {"investment_horizon": m[1].lower()})
    m = _m(r"(?:no(?: more)?|exclude|avoid|leave out) ([a-z][a-z, -]{2,60}?)(?: stocks| companies| shares)?", t)
    if m:
        return Intent("exclude", {"tag": m[1].strip().lower()})
    m = _m(r"(?:allow|include) ([a-z][a-z -]{2,30}?)(?: stocks| companies| shares)?(?: again)?", t)
    if m:
        return Intent("allow", {"tag": m[1].strip().lower()})
    m = _m(r"(?:prefer|focus on|i like) ([a-z][a-z -]{2,30}?)(?: stocks| companies| shares)?", t)
    if m:
        return Intent("prefer", {"tag": m[1].strip().lower()})
    return None


def _cap(t: str, today: date) -> Intent | None:
    m = _m(rf"(?:set )?(?:a )?(?:max(?:imum)?|no more than|at most|never more than|limit)(?: of)? "
           rf"({_NUM})\s?% (?:per|in|in any|in a|in one|for one|for each)(?: one| single)? "
           r"(sector fund|stock|company|share|sector|region)", t)
    if m:
        return Intent("cap", {"key": _CAP_WORDS[m[2].lower()], "value": to_number(m[1]) / 100})
    return None


def _watch(t: str, today: date) -> Intent | None:
    m = _m(r"(?:stop (?:watching|following)|unwatch|unfollow) (.+)", t) \
        or _m(r"(?:remove|delete|take) (.+?) (?:from|off) (?:my |the )?watchlist", t)
    if m:
        return Intent("unwatch", {"assets": _split_names(m[1])})
    m = _m(r"(?:watch|follow|keep an eye on) (.+)", t) \
        or _m(r"(?:add|put) (.+?) (?:to|on) (?:my |the )?watchlist", t)
    if m:
        return Intent("watch", {"assets": _split_names(m[1])})
    return None


def _correct(t: str, today: date) -> Intent | None:
    head = r"(?:change|set|correct|fix|update) (?:the |my )?"
    m = _m(head + rf"(?:number of shares|quantity|shares)(?: of| for| in)? (.+?) to ({_NUM})", t)
    if m:
        return Intent("correct", {"asset": m[1], "quantity": to_number(m[2])})
    m = _m(head + rf"(?:purchase |buying |entry )?price(?: of| for)? (.+?) to {CURRENCY}?\s*({_NUM})\s*{CURRENCY}?", t)
    if m:
        return Intent("correct", {"asset": m[1], "price": to_number(m[2])})
    m = _m(head + r"(?:purchase |buying )?date(?: of| for)? (.+?) to (.+)", t)
    if m:
        rest, found, _ = _take_date(m[2], today)
        if found is None or rest:
            raise CommandError("I could not read that date. Write it as 2024-03-31.")
        return Intent("correct", {"asset": m[1], "date": found})
    return None


def _trade(t: str, today: date) -> Intent | None:
    m = _m(r"(?:remove|delete) (.+?)(?: from (?:my )?(?:portfolio|holdings))?", t)
    if m and _m(r"(?:it|this|that|them|these|those)(?: one| ones)?(?:,.*)?", m[1]):
        return None  # only the conversation can tell what is meant
    if m:
        return Intent("remove", {"asset": m[1]})
    selling = re.match(r"(?:i(?:'ve| have)? )?(?:just )?(?:sold|sell)\b", t, re.IGNORECASE)
    owning = re.match(r"(?:i(?:'ve| have)? )?(?:just )?(add|buy|bought|purchased|own|hold|have|got)\b",
                      t, re.IGNORECASE) or re.match(r"i (have)\b", t, re.IGNORECASE)
    if not selling and not owning:
        return None
    rest, found_date, assumed = _take_date(t, today)
    rest, price, currency = _take_price(rest)
    rest = re.sub(r",?\s*\b(?:bought|purchased)$", "", rest.strip(" ,"), flags=re.IGNORECASE).strip(" ,")
    if selling:
        body = rest[selling.end():].strip()
        terms = {"price": price, "currency": currency, "date": found_date, "day_assumed": assumed}
        for word, share in _PORTIONS.items():
            m = _m(rf"{word}(?: of)? {_SHARES}(.+)", body)
            if m:
                return Intent("sell", {"asset": m[1], "portion": share, **terms})
        m = _m(rf"({_NUM}) {_SHARES}(.+)", body)
        return Intent("sell", {"asset": m[2], "quantity": to_number(m[1]), **terms}) if m else None
    verb = owning[1].lower()
    m = _m(rf"(?:another |more )?({_NUM}) (?:more )?{_SHARES}(.+)", rest[owning.end():].strip())
    if m is None:
        return None
    # "I own 40" states a total; "I bought 40" adds to what is there.
    kind = "own" if verb in ("own", "hold", "have", "got") else "buy"
    return Intent(kind, {"asset": m[2], "quantity": to_number(m[1]), "price": price,
                         "currency": currency, "date": found_date, "day_assumed": assumed})
