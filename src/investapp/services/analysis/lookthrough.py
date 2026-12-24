"""ETF look-through analyst.

Conviction = weight-averaged conviction of the fund's top holdings (their latest blended
view, else their quant composite), minus fee and size penalties. Concentration and profile
fit (spec 6.3) are deferred. The conviction is always the math value; an optional tier-2 AI
call (setting ai_etf_thesis) only rewrites the thesis text from public fund data.
"""
import hashlib
import logging

from investapp import catalog
from investapp.models import AiRequest, AnalystView, FundamentalsSnapshot
from investapp.services.ai_payload import render
from investapp.services.analysis.base import AnalysisContext, Analyst
from investapp.services.analysis.blend import price_info_for, should_record
from investapp.services.analysis.personas import input_estimate
from investapp.services.app_settings import AppSettingsService
from investapp.services.quant_signals import compute_quant_signals

MIN_COVERAGE = 0.30
TER_LIMIT_PCT = 0.50
TER_PENALTY = 0.2
SMALL_FUND_ASSETS = 100_000_000
SMALL_FUND_PENALTY = 0.1
_FUND_TYPES = {"etf", "fund", "bond"}
_THESIS_SYSTEM = (
    "You write a two-to-three sentence investment thesis for an ETF from the public data given. "
    "Use only that data; do not invent figures. The conviction is already decided; explain it, "
    "do not change it. Reply in plain text, no markdown.")
_THESIS_MAX_CHARS = 700

logger = logging.getLogger(__name__)


def _base(symbol: str) -> str:
    return symbol.split(".")[0].upper()


class LookThroughAnalyst(Analyst):
    name = "etf_lookthrough"
    horizon_days = 252
    prompt_version = "m1"

    def analyse(
        self, symbol: str, snapshot: FundamentalsSnapshot | None, context: AnalysisContext
    ) -> AnalystView:
        def abstain(gap: str) -> AnalystView:
            return AnalystView(analyst=self.name, symbol=symbol, as_of=context.as_of,
                               abstained=True, horizon_days=self.horizon_days, data_gaps=[gap])

        entries = catalog.load_catalog()
        own = next((e for e in entries if e.symbol.upper() == symbol.upper()), None)
        # Route by what the data says it is; the catalog type only decides without a snapshot.
        is_fund = (snapshot.kind == "fund") if snapshot is not None else (
            own is not None and own.asset_type in _FUND_TYPES)
        if not is_fund:
            return abstain("not_a_fund")
        fund = snapshot.fund if snapshot is not None else None
        holdings = [h for h in (fund.top_holdings if fund else []) if (h.get("weight") or 0) > 0]
        if not holdings:
            return abstain("no_holdings_data")

        # Yahoo lists "ASML", the catalog has "ASML.AS": exact symbol first, then the part
        # before the first dot. Unmatched holdings count as uncovered.
        exact = {e.symbol.upper(): e.symbol for e in entries}
        by_base: dict[str, str] = {}
        for e in entries:
            by_base.setdefault(_base(e.symbol), e.symbol)
        matched: dict[str, str] = {}
        for h in holdings:
            sym = exact.get(str(h["symbol"]).upper()) or by_base.get(_base(str(h["symbol"])))
            if sym:
                matched[h["symbol"]] = sym

        wanted = sorted(set(matched.values()))
        blends = context.repo.latest_decisions(wanted, source="blend")
        convictions: dict[str, tuple[float, str]] = {}  # catalog symbol -> (conviction, origin)
        for sym in wanted:
            row = blends.get(sym)
            if row and row.get("conviction") is not None:
                convictions[sym] = (row["conviction"], "blend")
        missing = [s for s in wanted if s not in convictions]
        if missing:
            quant = compute_quant_signals(missing, context.repo)  # keyed by upper case
            for sym in missing:
                qs = quant.get(sym.upper())
                if qs is not None and qs.composite is not None:
                    convictions[sym] = (qs.composite, "quant")

        total_w = sum(h["weight"] for h in holdings)
        covered = [(h, matched[h["symbol"]]) for h in holdings
                   if matched.get(h["symbol"]) in convictions]
        covered_w = sum(h["weight"] for h, _ in covered)
        coverage = covered_w / total_w
        if coverage < MIN_COVERAGE:
            return abstain("low_holdings_coverage")

        avg = sum(h["weight"] * convictions[s][0] for h, s in covered) / covered_w
        # Catalog ter_pct is in percent; Yahoo's expense_ratio is a fraction.
        if own is not None and own.ter_pct is not None:
            ter_pct = own.ter_pct
        else:
            ter_pct = fund.expense_ratio * 100 if fund.expense_ratio is not None else None
        penalties = []
        if ter_pct is not None and ter_pct > TER_LIMIT_PCT:
            penalties.append(("TER above 0.50%", TER_PENALTY))
        if fund.total_assets is not None and fund.total_assets < SMALL_FUND_ASSETS:
            penalties.append(("assets below 100M", SMALL_FUND_PENALTY))
        conviction = max(-1.0, min(1.0, avg - sum(p for _, p in penalties)))

        top = sorted(covered, key=lambda t: -abs(t[0]["weight"] * convictions[t[1]][0]))[:3]
        thesis = (f"Holdings coverage {coverage:.0%}. Top contributors: "
                  + ", ".join(f"{s} ({convictions[s][0]:+.2f}, {h['weight']:.1%})" for h, s in top)
                  + ". Penalties: "
                  + (", ".join(f"{n} -{p}" for n, p in penalties) or "none") + ".")
        key = hashlib.sha256("\n".join(
            [self.name, self.prompt_version, symbol, f"{conviction:.4f}"]
            + sorted(f"{s}|{convictions[s][1]}|{convictions[s][0]:.4f}" for _, s in covered)
        ).encode()).hexdigest()
        # Only a new cache_key pays for an AI thesis: with the same inputs the latest row's thesis
        # is reused, also when that row is re-inserted because it is older than REINSERT_AFTER.
        latest = context.repo.latest_decisions([symbol], source=self.name).get(symbol)
        record = should_record(context.repo, symbol, self.name, key)
        if latest is not None and latest["cache_key"] == key and latest.get("thesis"):
            thesis = latest["thesis"]
        else:  # a new key, so should_record is True
            thesis = self._ai_thesis(symbol, context, thesis, conviction, coverage, ter_pct, fund,
                                     [(h, s, convictions[s][0]) for h, s in top])
        if record:
            info = price_info_for(context.repo, symbol, list(own.regions) if own else [])
            context.repo.insert_ai_decision({
                "symbol": symbol, "source": self.name, "conviction": conviction,
                "horizon_days": self.horizon_days, "thesis": thesis,
                "price_at_decision": info["price"], "price_currency": info["currency"],
                "benchmark": info["benchmark"], "benchmark_price": info["benchmark_price"],
                "prompt_version": self.prompt_version, "cache_key": key,
                "data_gaps": [] if coverage > 0.999 else ["partial_holdings_coverage"],
                "cost_usd": 0.0,
            })
        return AnalystView(analyst=self.name, symbol=symbol, as_of=context.as_of,
                           conviction=conviction, thesis=thesis, horizon_days=self.horizon_days,
                           cache_key=key)

    def _ai_thesis(self, symbol, context, template, conviction, coverage, ter_pct, fund, top):
        """The AI-written thesis, or `template` when the setting is off, AI is unavailable, the
        budget is spent or the call fails. A failure keeps the template and is not retried until
        the inputs change (the cache_key does not include the thesis text)."""
        if context.client is None or not AppSettingsService(context.repo).get_bool("ai_etf_thesis"):
            return template
        # Public data only; weights are percentages, never portfolio amounts.
        payload = {
            "symbol": symbol,
            "conviction": round(conviction, 2),
            "holdings_coverage_pct": round(coverage * 100, 1),
            "ter_pct": None if ter_pct is None else round(ter_pct, 2),
            "fund_assets_millions": (None if fund.total_assets is None
                                     else round(fund.total_assets / 1e6)),
            "top_holdings": [
                {"name": h.get("name") or h["symbol"], "weight_pct": round(h["weight"] * 100, 1),
                 "holding_conviction": round(c, 2)} for h, _, c in top],
        }
        req = AiRequest(tier=2, job_type="etf_thesis", system=_THESIS_SYSTEM, prompt=render(payload),
                        max_output_tokens=1400, effort="low")  # mostly for thinking
        try:
            reply = context.client.complete(req, input_tokens_estimate=input_estimate(req))
        except Exception:  # budget, not configured, refusal, privacy or provider error
            logger.info("etf_thesis AI call unavailable for %s; using template", symbol,
                        exc_info=True)
            return template
        if reply.stop_reason in ("max_tokens", "length"):  # cut off in mid-sentence
            return template
        text = " ".join((reply.text or "").split())[:_THESIS_MAX_CHARS]
        return text or template
