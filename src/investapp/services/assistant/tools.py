"""The functions the AI may call in a conversation.

Few and coarse on purpose: each one answers a whole question in a short text, because every
definition and every result is paid for again on each later call. Results are read-only facts;
`request_change` takes a sentence that goes through the same rules, name check and review as one the
person types, and `request_trade` asks the trading rules for a trade with pretend money. There is no tool that approves a change,
loosens a limit, or touches settings, keys or the AI budget.
"""
import json
import re
import uuid
from datetime import date, timedelta
from typing import Any

from investapp.catalog import load_catalog
from investapp.services import listings, market_context
from investapp.services.ai_payload import profile_view, weights_view
from investapp.services.assistant import checkup, commands, reminders
from investapp.services.assistant.assets import MAX_MATCHES, find_assets, similar_assets
from investapp.services.assistant.masking import Vault
from investapp.services.assistant.service import AssistantService, Reply, outcome
from investapp.services.company_checks import CompanyCheckService, ai_view
from investapp.services.news import NewsService
from investapp.services.portfolio import PortfolioService
from investapp.services.trading import agent
from investapp.storage import AppRepository

_news = NewsService()  # shared, so its cache serves the whole conversation

_KEY_FIGURES = ("pe_trailing", "pe_forward", "price_to_book", "roe", "operating_margin", "profit_margin",
                "debt_to_equity", "revenue_growth", "earnings_growth")


def _tool(name: str, description: str, **params: str) -> dict:
    return {
        "name": name, "description": description, "strict": True,
        "input_schema": {
            "type": "object", "additionalProperties": False, "required": list(params),
            "properties": {k: {"type": "string", "description": v} for k, v in params.items()},
        },
    }


# The order and the wording are part of the cached prefix: keep them fixed.
TOOLS = [
    _tool("find_asset", "Look up a share, ETF, fund or bond by ticker, ISIN or name. Use it before you name a "
          "product, so the ticker is right.", query="Ticker, ISIN or name"),
    _tool("get_asset", "Facts about one asset: what it is, cost, returns, key company figures, checks on its "
          "profits and on the growth its price needs, InvestApp's rating.",
          symbol="Exact ticker from find_asset"),
    _tool("get_situation", "The person's profile, holdings, portfolio limits and reminders. Amounts come as labels."),
    _tool("get_markets", "Economic figures, regional market returns and recent headlines, with dates.",
          symbol="A ticker for its headlines, or an empty text for general ones"),
    _tool("calculate", "Work out + - * / on labels and numbers. The result is a new label.",
          expression="For example: [N1] * 0.05 / [N2]"),
    _tool("request_change", "Ask for one change to the person's records. They review it before it counts. Only when "
          "they asked for it.",
          command="One short request in this form: 'I own [N1] VWCE.DE at [N2] on [D1]', 'bought [N1] AAPL at [N2]', "
                  "'sold [N1] AAPL', 'sold half of my AAPL', 'remove AAPL', 'watch ENEL.MI', 'stop watching ENEL.MI', "
                  "'correct the price of AAPL to [N1]', 'less risk', 'risk to growth', 'monthly budget [N1]', "
                  "'no energy stocks', 'prefer technology', 'max 4% per stock', 'remind me every month to invest', 'remind me to rebalance on [D1]', "
                  "'remove the reminder to invest', "
                  "'pause trading'"),
    _tool("get_practice", "The practice portfolios (pretend money) you may trade in: id, goal, holdings and result in "
          "percent, and whether trading is on."),
    _tool("request_trade", "Ask for one trade with pretend money in a practice portfolio. Its rules decide: done, "
          "waiting for the person, or refused.",
          portfolio="Id from get_practice", symbol="Exact ticker from find_asset", side="buy or sell",
          size="'10%' (of the free cash for a buy, of the position for a sale), '[N1] shares', or '[N1]' for that much "
               "money in the portfolio's currency", reason="One short sentence"),
]

CHANGES = {"profile", "risk_step", "exclude", "allow", "prefer", "cap", "watch", "unwatch", "correct",
            "remove", "sell", "own", "buy", "remind", "unremind", "pause_trading"}
MAX_TRADES = 5  # in one message


# Results built from the person's own data. The others hold public facts only, where a chance match
# with a figure of theirs (the 80 in an ISIN) would block a harmless answer.
PERSONAL = {"get_situation", "calculate", "request_change", "get_practice", "request_trade"}


def compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def pct(value: float | None) -> str | None:
    # With the % sign the privacy check reads it as a share, not as an amount.
    return None if value is None else f"{value:.1f}%"


class ToolBox:
    """Runs the calls of one message. `replies` collects what the person has to see or decide."""

    def __init__(self, repo: AppRepository, vault: Vault, share_weights: bool, outside_text: bool,
                 spoken: bool = False, amounts: bool = True) -> None:
        self._repo = repo
        self._amounts = amounts  # False leaves them out altogether, labels included
        self._vault = vault
        self._share = share_weights
        self.outside_text = outside_text  # headlines or web pages were read in this conversation
        self._spoken = spoken
        self.replies: list[Reply] = []
        self._trades: dict[tuple[str, ...], str] = {}  # what was asked -> its request id, so a repeat never trades twice

    def run(self, name: str, args: dict) -> str:
        known = {t["name"]: t["input_schema"]["required"] for t in TOOLS}
        if name not in known or set(args) != set(known[name]) or not all(isinstance(v, str) for v in args.values()):
            return "error: unknown function or wrong arguments"
        return getattr(self, f"_{name}")(**args)

    def _find_asset(self, query: str) -> str:
        found = find_assets(query, load_catalog()) or find_assets(
            query, [listings.candidate(h) for h in listings.search(query, limit=200)])
        note = {}
        if not found:
            found, note = similar_assets(query, load_catalog()), {"note": "no exact match; ask which one is meant"}
        if not found:
            return "nothing found"
        return compact(note | {"matches": [
            [a.symbol, a.name, a.asset_type, a.isin or ""] for a in found[:MAX_MATCHES]]})

    def _get_asset(self, symbol: str) -> str:
        listings.adopt(self._repo, symbol)
        asset = next((a for a in load_catalog() if a.symbol.upper() == symbol.strip().upper()), None)
        if asset is None:
            return "unknown ticker; use find_asset"
        today = date.today()
        history = self._repo.get_price_history_bulk(
            [asset.symbol], (today - timedelta(days=1100)).isoformat(), today.isoformat()).get(asset.symbol, [])
        out: dict[str, Any] = {
            "symbol": asset.symbol, "name": asset.name, "type": asset.asset_type, "regions": asset.regions,
            "sectors": asset.sectors, "risk": asset.risk_level, "currency": asset.price_currency,
            "yearly_cost": None if asset.ter_pct is None else f"{asset.ter_pct}%",
            "returns": {k: pct(market_context._return_pct(history, today, d))
                        for k, d in (("3m", 91), ("1y", 365), ("3y", 1095))},
        }
        facts = self._repo.get_fundamentals([asset.symbol]).get(asset.symbol)
        if facts:
            out["figures"] = {k: round(v, 3) for k in _KEY_FIGURES if (v := facts.metrics.get(k)) is not None}
            out["figures_as_of"] = facts.fetched_at[:10]
        if asset.asset_type == "stock":
            service = CompanyCheckService(self._repo)
            checks = service.run(asset.symbol) if self._amounts else service.stored(asset.symbol)
            if checks and checks.status in ("ok", "not_suited"):
                out["company_checks"] = ai_view(checks)
        view = self._repo.latest_decisions([asset.symbol], "blend").get(asset.symbol)
        if view:
            out["investapp_rating"] = {"rating": view.get("rating"), "date": str(view.get("created_at"))[:10]}
        return compact({k: v for k, v in out.items() if v not in (None, [], {})})

    def _get_situation(self) -> str:
        from investapp.services import caps
        from investapp.services.app_settings import AppSettingsService

        stored = self._repo.get_profile()
        service = PortfolioService()
        summary = service.get_portfolio_summary("default", self._repo)
        out: dict[str, Any] = {
            "profile": profile_view(stored[0]) if stored else "not set up",
            "limits": {k: f"{v * 100:g}%" for k, v in caps.current_caps(self._repo, AppSettingsService(self._repo)).items()},
        }
        if stored and self._amounts:
            p = stored[0]
            out["to_invest_now"] = self._amount(p.lump_sum_amount)
            out["to_invest_monthly"] = self._amount(p.monthly_budget)
        if self._amounts:
            out["reminders"] = [[self._vault.mask(r["text"]), self._vault.mask(reminders.describe(r))]
                                for r in self._repo.list_reminders()] or "none"
        if summary.holdings:
            if self._amounts:
                out["portfolio_value"] = self._amount(summary.total_current_value)
                out["holdings"] = {h.symbol: self._amount(h.current_value) for h in summary.holdings}
            else:
                out["holdings"] = sorted(h.symbol for h in summary.holdings)  # by size would tell the largest
            if self._share:
                weights = weights_view(summary, service.get_allocation_breakdown("default", self._repo))
                out["weights"] = {k: {n: f"{v}%" for n, v in part.items()} for k, part in weights.items()}
            else:
                out["weights"] = "not shared; the person can allow percentages under Settings"
            out["to_check"] = [
                f.title for f in checkup.check(self._repo)
                # "above your limit" next to the limits gives away a least weight.
                if self._share or not f.key.startswith("over:")][:6]
        else:
            out["holdings"] = "none recorded"
        return compact(out)

    def _amount(self, value: float | None) -> str | None:
        return None if not value else self._vault.label(f"{value:,.2f}")

    def _get_markets(self, symbol: str) -> str:
        context = market_context.build(self._repo)
        items = _news.fetch_news_for_symbols([symbol.strip().upper()]) if symbol.strip() else _news.fetch_market_news()
        if items:
            self.outside_text = True
        return compact({
            "economy": context["macro"],
            "regions": {r: {"3m": pct(v["return_3m"]), "1y": pct(v["return_12m"])}
                        for r, v in context["regions"].items()},
            "headlines": [[i.published_at[:16], i.title[:160]] for i in items[:8]] or "none available",
        })

    def _calculate(self, expression: str) -> str:
        try:
            return self._vault.calculate(expression, commands.to_number)
        except (ValueError, KeyError, SyntaxError, ZeroDivisionError, RecursionError):
            return "error: could not work that out"

    def _request_change(self, command: str) -> str:
        text = self._vault.fill(command)
        try:
            intent = commands.parse(text)
        except commands.AmbiguousNumber:
            pass  # handled below: the person is asked which number they mean
        except ValueError as exc:
            return f"not done: {self._vault.mask(str(exc))}"
        else:
            if intent is None or intent.kind not in CHANGES:
                return "error: not one of the forms above, or not possible from here"
        # Text from the web could talk the AI into a change, so after reading any the person confirms.
        reply = AssistantService(self._repo, from_ai=True, always_ask=self.outside_text,
                                 spoken=self._spoken).handle(text)
        if reply.done:
            self.replies.append(reply)
            return "Done and shown to the person."
        if reply.change_set is None and not reply.choices:
            return f"not done: {self._vault.mask(reply.text)}"
        self.replies.append(reply)
        if reply.change_set is None:
            return f"{self._vault.mask(outcome(reply))} You can't press it for them. Don't list the options again."
        if reply.change_set.status == "applied":
            return "Done and shown to the person, with Undo."
        return "Shown to the person for review. It is not done until they confirm."

    def _get_practice(self) -> str:
        found = []
        for p in (agent.portfolio_overview(x["portfolio"]) for x in agent.portfolios()):
            if p is None:
                continue
            out = {"id": p["portfolio"], "name": self._vault.mask(p["name"]), "goal": self._vault.mask(p["goal"])}
            if p["companies"]:
                out |= {"trades_only": [c["symbol"] for c in p["companies"]], "ends": p["ends_on"]}
            if p["copy_of_real_holdings"] and not self._share:
                out["holdings"] = "a copy of their real ones; not shared, the person can allow percentages under Settings"
            else:
                out |= {"cash": pct(p["cash_pct"]), "result": pct(p["result_pct"]),
                        "world_index_result": pct(p["index_result_pct"]),
                        "holdings": {h["symbol"]: {"weight": pct(h["weight_pct"]), "gain": pct(h["gain_pct"])}
                                     for h in p["positions"]}}
            found.append(out)
        status = agent.trading_status()
        return compact({"trading": "on" if status["ready"] else "paused" if status["paused"] else "off",
                        "portfolios": found or "none; the person can start one on the Practice page"})

    def _request_trade(self, portfolio: str, symbol: str, side: str, size: str, reason: str) -> str:
        asset = next((a for a in load_catalog() if a.symbol.upper() == symbol.strip().upper()), None)
        names = {p["portfolio"]: p["name"] for p in agent.portfolios()}
        if asset is None:
            return "error: unknown ticker; use find_asset"
        if portfolio not in names:
            return "error: unknown portfolio; use get_practice"
        if side not in ("buy", "sell"):
            return "error: side is buy or sell"
        given = self._vault.fill(size).strip()
        try:
            wanted = _trade_size(given, side)
        except (ValueError, commands.AmbiguousNumber):
            return "error: size is not in one of the forms above, or can be read in two ways; ask the person"
        key = (portfolio, asset.symbol, side, str(wanted))
        if key not in self._trades and len(self._trades) >= MAX_TRADES:
            return f"error: at most {MAX_TRADES} trades in one message"
        repeated = key in self._trades
        request_id = self._trades.setdefault(key, f"chat-{uuid.uuid4().hex}")
        # Text from the web could talk the AI into a trade, and a spoken name may be misheard.
        answer = agent.request_trade(request_id, asset.symbol, side, self._vault.fill(reason), portfolio=portfolio,
                                     ask_first=self.outside_text or self._spoken, **wanted)
        if not repeated:
            kind = next(iter(wanted))
            what = (f"{given} of the {'free cash' if side == 'buy' else 'position'}" if kind.startswith("percent")
                    else given if kind == "quantity" else f"{given} in the portfolio's currency")
            isin = f", {asset.isin}" if asset.isin else ""
            state = {"waiting": "It waits for your yes on the Automatic trading page.", "filled": "Done.",
                     "sending": "It is on its way.", "refused": f"Not done. {answer['message']}"}.get(answer["status"], answer["message"])
            self.replies.append(Reply(
                text=f"**Practice trade, pretend money.** {side.capitalize()} {asset.name} ({asset.symbol}{isin}) in "
                     f"“{names[portfolio]}”: {what}. {state}", open="trading", done=True))
        return f"{answer['status']}: {answer['message']} The person sees it."


_SIZE_RE = re.compile(r"([\d.,' ]+k?)\s*(%|shares?)?")


def _trade_size(text: str, side: str) -> dict[str, float]:
    found = _SIZE_RE.fullmatch(text)
    if not found:
        raise ValueError("not a size")
    value = commands.to_number(found[1])
    if found[2] == "%":
        return {"percent_of_cash" if side == "buy" else "percent_of_position": value}
    return {"quantity" if found[2] else "amount": value}
