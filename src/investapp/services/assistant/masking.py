"""Keeps the person's figures out of a cloud AI's sight.

`Vault.mask` replaces amounts and dates in a message with labels such as [N1] and [D1]; the AI
answers with the labels and `Vault.fill` puts the figures back. Percentages, years, durations,
index names ("S&P 500") and listed tickers stay readable, since they say nothing about amounts. When a
number could be an amount, it is hidden.
A vault lives as long as its conversation, in memory only.

Known gap: amounts written as words are recognised in English, Italian, French, German and Spanish.
"""
import ast
import operator
import re

from investapp.catalog import load_catalog
from investapp.services import listings

CURRENCIES = r"(?:[€$£]|euros?|eur|dollars?|usd|pounds?|pence|gbx|gbp|chf|sterling|franken|francs?|franchi|dólares|dollari)"
_UNIT = r"(?:shares?|units?|pieces?|azioni|quote|actions|parts|aktien|anteile|acciones)"

_KEEP = (
    r"\[[ND]\d+\]"  # already a label
    r"|\d+(?:[.,]\d+)?\s?(?:%|percent\b|per cent\b|per ?cento\b|prozent\b|por ciento\b|pour cent\b)"
    # Only the numbers these indices really have: "sell DAX 5000" is an amount.
    r"|\b(?:(?:S&P|SP) ?(?:100|400|500|600|1500)|FTSE ?(?:100|250|350)|(?:Euro ?)?Stoxx ?(?:Europe ?)?(?:50|600)"
    r"|Nasdaq[ -]?100|Russell ?(?:1000|2000|3000)|DAX ?[34]0|CAC ?40|IBEX ?35|Nikkei ?225|AEX ?25|OMX ?30|BEL ?20)\b"
    r"|\b\d{1,2}[ -]?(?:years?|yrs?|months?|weeks?|days?|anni|mesi|ans|mois|jahre|monate|años|meses)\b"
    r"|\b(?:Q[1-4]|H[12])\b"
)
# "in 2030" is a year; "to 2000", "for 2000" and "put in 2000" are as likely amounts.
_YEAR = (rf"\b(?:in|since|before|after|until|during|year)\s+(?:19|20)\d\d\b(?![.,]?\d|\s*{CURRENCIES}|\s*{_UNIT}"
         r"|\s*(?:a|an|per|each|every|more|of|al|pro|par|cada|ogni)\b)")
_PUTS_IN = re.compile(r"\b(?:put|puts|putting|pay|pays|paid|paying|invest|invests|invested|investing|add|added|throw|threw|"
                      r"bring|brought|bringing|chip|chipped|get|got|save|saved|move|moved|transfer|transferred|deposit|deposited)"
                      r"(?:\s+\w+)?\s+$", re.IGNORECASE)
# Letters and digits in one word: a ticker or an ISIN, or an amount ("5000EUR", "x20", "2mila").
_MIXED = (r"(?<![\w.,])\d{3,6}\.(?:HK|T|SS|SZ|KS|TW)\b"
          r"|\b(?=\w*\d)(?=\w*[^\W\d_])\w+(?:[.,']\d+\w*)*(?:\.[A-Za-z]{1,2}\b)?")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATE = (
    r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH},?\s+\d{{4}}\b|\b{_MONTH}\s+(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?\d{{4}}\b"
)
_PRIVATE = r"\b[\w.+-]+@[\w-]+\.[\w.]+\b|\b(?![A-Z]{2}[A-Z0-9]{9}\d\b)[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b"
_NUMBER = r"\d(?:[\d.,'\u00a0]*\d)?(?:\s?[kKmM]\b)?"

_SMALL = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
          "seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety "
          "due tre quattro cinque sei sette otto nove dieci venti trenta quaranta cinquanta sessanta settanta "
          "ottanta novanta deux trois quatre cinq sept huit neuf dix vingt trente quarante cinquante soixante "
          "zwei drei vier fünf sechs sieben acht neun zehn zwanzig dreißig vierzig fünfzig "
          "dos tres cuatro cinco seis siete ocho nueve diez veinte treinta cuarenta cincuenta").split()
_SCALE = (r"(?:hundred|thousand|million|grand|cent|cents|mille|mil|cien|ciento|millones|millionen?|milion[ei]|quinientos"
          r"|(?!per)[a-zßäöü]*(?:mila|cento|tausend|hundert)[a-zßäöü]*|[a-z]+cientos)")
_SMALL_RE = "(?:" + "|".join(_SMALL) + ")"
_JOIN = r"[\s-]+(?:and\s+|y\s+|et\s+|e\s+)?"
_WORDS = (rf"\b(?:(?:an?\s+)?{_SMALL_RE}{_JOIN})*(?:an?\s+)?{_SCALE}(?:{_JOIN}(?:{_SCALE}|{_SMALL_RE}))*\b"
          rf"|\b{_SMALL_RE}(?:{_JOIN}{_SMALL_RE})*(?=\s+(?:{CURRENCIES}|{_UNIT})\b)")

_TOKEN_RE = re.compile(
    rf"(?P<private>{_PRIVATE})|(?P<date>{_DATE})|(?P<keep>{_KEEP})|(?P<year>{_YEAR})"
    rf"|(?P<mixed>{_MIXED})|(?P<number>{_NUMBER})|(?P<words>{_WORDS})",
    re.IGNORECASE)
_STRICT_RE = re.compile(rf"(?P<keep>\[[ND]\d+\])|(?P<number>{_NUMBER})")
_LABEL_RE = re.compile(r"\[([ND]\d+)\]")

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _is_listed(token: str) -> bool:
    """Whether a word is the ticker or ISIN of an asset in the lists."""
    wanted = token.upper()
    # Of the wide list only ISINs count: many of its tickers are plain numbers, like an amount.
    if listings.valid_isin(wanted) and listings.by_isin(wanted):
        return True
    return any(wanted in (a.symbol.upper(), a.symbol.upper().split(".")[0], (a.isin or "").upper())
               for a in load_catalog())


class Vault:
    def __init__(self) -> None:
        self._raw: dict[str, str] = {}

    def label(self, raw: str, kind: str = "N") -> str:
        """The label for a figure; the same text always gets the same one."""
        for name, known in self._raw.items():
            if known == raw and name[0] == kind:
                return f"[{name}]"
        name = f"{kind}{sum(k[0] == kind for k in self._raw) + 1}"
        self._raw[name] = raw
        return f"[{name}]"

    def mask(self, text: str, strict: bool = False) -> str:
        """strict hides every number, for when the ordinary rules let a known figure through."""
        def swap(m: re.Match) -> str:
            kind = m.lastgroup
            if kind == "keep" or (kind == "mixed" and _is_listed(m.group())):
                return m.group()
            if kind == "year":
                if not _PUTS_IN.search(text, max(0, m.start() - 60), m.start()):
                    return m.group()
                return re.sub(r"\d+$", lambda n: self.label(n.group()), m.group())
            if kind == "private":
                return "[private]"
            return self.label(m.group(), "D" if kind == "date" else "N")
        return (_STRICT_RE if strict else _TOKEN_RE).sub(swap, text)

    @staticmethod
    def without_labels(text: str) -> str:
        """For the privacy check, which would read the 7 in "[N7] VWCE" as seven shares."""
        return _LABEL_RE.sub("", text)

    def fill(self, text: str) -> str:
        return _LABEL_RE.sub(lambda m: self._raw.get(m[1], m.group()), text)

    def calculate(self, expression: str, to_number) -> str:
        """Work out + - * / on labels and numbers; the result comes back as a new label."""
        filled = _LABEL_RE.sub(lambda m: repr(float(to_number(self._raw[m[1]]))), expression)
        if len(filled) > 400:
            raise ValueError("too long")
        value = _evaluate(ast.parse(filled.replace("%", "/100"), mode="eval").body)
        return self.label(f"{value:,.2f}" if abs(value) >= 100 else f"{value:.4f}".rstrip("0").rstrip("."))


def _evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_evaluate(node.left), _evaluate(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_evaluate(node.operand)
    raise ValueError("only + - * / on numbers")
