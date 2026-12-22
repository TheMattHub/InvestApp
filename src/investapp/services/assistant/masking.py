"""Keeps the person's figures out of a cloud AI's sight.

`Vault.mask` replaces amounts and dates in a message with labels such as [N1] and [D1]; the AI
answers with the labels and `Vault.fill` puts the figures back. Percentages, years, durations,
index names ("S&P 500") and numeric tickers stay readable, since they say nothing about amounts.
A vault lives as long as its conversation, in memory only.

Known gap: amounts written as words are recognised in English, Italian, French, German and Spanish.
"""
import ast
import operator
import re

CURRENCIES = r"(?:[€$£]|euros?|eur|dollars?|usd|pounds?|gbp|chf|sterling|franken|francs?|franchi|dólares|dollari)"
_UNIT = r"(?:shares?|units?|pieces?|azioni|quote|actions|parts|aktien|anteile|acciones)"

_KEEP = (
    r"\[[ND]\d+\]"  # already a label
    r"|\d+(?:[.,]\d+)?\s?(?:%|percent\b|per cent\b|per ?cento\b|prozent\b|por ciento\b|pour cent\b)"
    r"|\b(?:S&P|SP|MSCI|FTSE|STOXX|Euro ?Stoxx|Stoxx Europe|Nasdaq|Russell|DAX|CAC|IBEX|Nikkei|AEX|OMX|BEL)"
    r"[ -]?\d{2,4}\b"
    rf"|\b(?:in|of|since|by|until|before|after|during|from|to|for|year)\s+(?:19|20)\d\d\b(?![.,]?\d|\s*{CURRENCIES}|\s*{_UNIT})"
    r"|\b\d{1,2}[ -]?(?:years?|yrs?|months?|weeks?|days?|anni|mesi|ans|mois|jahre|monate|años|meses)\b"
    r"|(?<![\w.,])\d{3,6}\.(?:HK|T|SS|SZ|KS|TW)\b"
    r"|\b[A-Za-z]+\d[A-Za-z0-9]*(?:\.[A-Z]{1,2})?\b|\b\d+[A-Z][A-Z0-9]+(?:\.[A-Z]{1,2})?\b"
)
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATE = (
    r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH},?\s+\d{{4}}\b|\b{_MONTH}\s+(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?\d{{4}}\b"
)
_PRIVATE = r"\b[\w.+-]+@[\w-]+\.[\w.]+\b|\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b"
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
    rf"(?P<private>{_PRIVATE})|(?P<date>{_DATE})|(?P<keep>{_KEEP})|(?P<number>{_NUMBER})|(?P<words>{_WORDS})",
    re.IGNORECASE)
_STRICT_RE = re.compile(rf"(?P<keep>\[[ND]\d+\])|(?P<number>{_NUMBER})")
_LABEL_RE = re.compile(r"\[([ND]\d+)\]")

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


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
            if kind == "keep":
                return m.group()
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
