# InvestApp — Claude Context

Personal investment monitoring app. Stack: FastAPI + Uvicorn, SQLite (WAL), Pydantic v2, Jinja2, APScheduler, httpx. Venv `.venv/`. Lint (public CI gate): `.venv/Scripts/python.exe -m ruff check src/`. Tests: `.venv/Scripts/python.exe -m pytest tests/ -q` (**1453 tests**; 6 deselected). Optional AI SDK: `pip install -e .[ai]`.

Licence: `AGPL-3.0-only`, with commercial licences sold separately by the owner. So never copy GPL, LGPL, AGPL, MPL or EPL code, and add no GPL or AGPL dependency; MIT, BSD, ISC and Apache-2.0 are fine with a notice in `THIRD_PARTY_NOTICES.md`. Outside contributions need `CLA.md` accepted first. The "Source code" link in the app (`SOURCE_URL` in `config.py`) must stay.

`README.md` is for newcomers (what it does, limits, install); setup details go in `docs/guide.md`. Keep "What is not proven yet" true: change a line there when something has been tried for real.

---

## Architecture (`src/investapp/`)

- `app.py` — FastAPI app, routers, APScheduler jobs
- `auth.py` — `AuthMiddleware` (sign-in page `/login`, signed cookie, Basic for scripts, cross-site POST refusal even with no login set), `check_auth_config()` (no start in production without a login). Public paths: `/health`, `/login`, `/static/*` only; `/mcp` skips the login and checks its own key
- `manage.py` — the `investapp` command. `_server_pid()` checks that the recorded process is ours before it is trusted or stopped; `_code_stamp()` makes `start` and `open` restart a server that predates an update. CI runs it on Windows (`windows` job)
- `windows_app.py` — what the installed Windows app's shortcuts and its installer run (`pythonw -m investapp.windows_app open|start|stop|release|backup`): no console, so failures show in a window. `installer/windows/`: `build.py` (python.org's embeddable Python + packages + source), `investapp.iss` (Inno Setup, per user), `check.ps1` (install, use, update, uninstall); workflow `windows-installer.yml` runs them and attaches the file to a published release. Embedded Python ignores `PYTHON*` variables. New folders read at run time must be added to `build.py` as to the `Dockerfile`
- `static/` — manifest, icons, vendored Chart.js (no CDN); everything here is public
- `config.py` — `get_settings()` cached, env-driven; `PROJECT_ROOT` (program files) and `DATA_ROOT` (`data/`, `.env`): the same folder, except in the installed Windows app (`installed-by-setup.txt`), where records are in `%LOCALAPPDATA%\InvestApp`
- `models.py` — `AssetCandidate` (asset_id, symbol, name, asset_type, regions, sectors, risk_level, themes, notes, isin, ter_pct, latest_price, price_currency, price_change_percent, data_source, supported_platforms, asset_categories), `UserProfile`, `SuitabilityProfile`, `WatchlistAddRequest`
- `storage.py` — `AppRepository`, `init_db()`, `get_connection()` cm
- `catalog.py` — `load_universe()` (DB-backed active); `load_catalog()` (full, for portfolio.py / isin_lookup.py enrichment — must NOT be the active subset). Both `@lru_cache(maxsize=1)`; cleared by `recompute_active_universe()`. `canonical_symbol("AAPL")` → `AAPL.US`: both add endpoints use it, and `by_symbol()` lets US listings answer to the plain ticker.
- `services/listings.py` — the wide list: ~126,000 shares, ETFs and funds with ISIN and exchange, to search in, not to follow. Ships as `data/universes/_listings.csv.gz` (`scripts/build_listings.py`, from FinanceDatabase, MIT; rebuild before a release; wrong ISINs of the source are corrected in `scripts/listing_isin_fixes.csv`, found with `check_listing_isins.py`), unpacked into `listings.db` beside the database (not in backups). `search`, `by_isin` (every exchange, the person's own first: `home_exchange(country)`), `search_online` (Yahoo's search, no crumb). `adopt(repo, symbol)` copies one into the catalog (source `listing`, verified) and belongs at every door where a person picks an asset: view, watch, buy, deep dive, Assistant, import. `meanings(q)` turns what people call a company into the words the lists use ("credem", "Eni Spa"). `typed_ticker(repo, typed, currency)` reads a ticker typed without its exchange ("ENEL" is `ENEL.MI` for someone in Italy); both add endpoints use it. Never load the whole list into `asset_catalog`: `load_catalog()` is read everywhere. `fill_isins` gives catalog rows without an ISIN theirs at start-up; the app's own ISINs always win (`without_mistakes`), since the source mixes up a few share classes. The demo loads it after its start (`engine.add_wide_list`); tests start without it (`conftest.py`)
- `services/bonds.py` — single bonds such as BTPs. The symbol is the ISIN, the quantity is the nominal value, and every stored price is **per 1 of nominal** (101.08% is 1.0108), so quantity × price is money everywhere. Percent exists only where a person types or reads a price: `unit_price` / `price_text`, `_inPercent` / `_percent` / `_fromPercent` in `_script.html`; `TransactionService.apply` refuses a bond price of 10 or more. `in_percent(symbol, asset_type)` is the only test (type `bond` and a valid ISIN; bond ETFs have tickers). Prices are typed (`PUT /api/prices/{symbol}`, source `typed`), marked old after 31 days on the Portfolio page and by the check-up; Yahoo is never asked for an ISIN symbol, and single bonds are not ranked. The list, `data/universes/_bonds.csv.gz` (`scripts/build_bonds.py`, from ESMA's FIRDS register; rebuild before a release), is loaded into `listings.db` with exchange `BOND`; certificates, credit-linked notes and securitisations are left out, since many are quoted per piece. Never fetch prices from Borsa Italiana or Euronext: their terms forbid it
- `services/universe_loader.py` — reads `data/universes/*.csv`, thread-safe; `_slugify(symbol) = re.sub(r"[^a-z0-9]+", "-", symbol.lower())`
- `services/providers.py` — `YahooBatchedQuoteProvider` (100/batch, 4 workers), `YahooQuoteProvider`, `ScreeningEngine`, `_CANDIDATE_LIMIT=400`
- `services/yahoo_health.py` — last Yahoo refusal (401/403/429) per area (`quotes`, `prices`, `fundamentals`), in memory; `warnings()` feeds the Dashboard and Provider Stack card; 15 min pause after a refused crumb. Batched quotes with no answer fall back to the chart endpoint (one request per symbol, 20 s limit, answers shared 5 min). `fetch_quotes_checked(symbols) → (quotes, unanswered)`: unanswered says nothing about the symbol, so `verify_batch` never counts it as a failure
- `services/platforms.py` — broker availability; `not_sold_to(profile, …)`: US ETFs and mutual funds (`is_us_fund`) brokers may not sell to private investors in the EU/EEA/UK (PRIIPs). Applies when the profile's country is there, or when every chosen platform serves only those countries (`_EU_UK_ONLY_PLATFORMS`). Left out of the ranking for those people, ranked last when watched, marked "Not sold in EU" (`not_sold` in `/api/universe/search`). Everyone else gets no restriction
- `services/recommendations.py` — `_score_candidate()` (Scoring table below)
- `services/discovery.py` — `DiscoveryService.get_summary(profile, *, live_tiers, repo)`
- `services/runtime.py` — monitoring cycle, tier refresh, catalog build/verify, `recompute_active_universe()`
- `services/trend.py` — `analyze_all()` bulk history + per-symbol analysis
- `services/history_backfill.py` — `HistoryBackfillService.backfill_symbols(symbols, years=10, max_workers=4)` daemon-thread post-monitoring. Env: `INVESTAPP_BACKFILL_ENABLED=1`, `_TOP_N=400`, `_YEARS=10`, `_MAX_WORKERS=4`.
- `services/app_settings.py` — DB-backed: `active_universe_budget=2500`, `tier_hot_size=500`, `tier_warm_size=1500`, `market_provider="multi"`, AI keys (`ai_provider=none|anthropic|local`, `anthropic_api_key`, `ai_local_base_url`, `ai_local_model`, `ai_model_default`, `ai_model_thorough`, `ai_monthly_budget_usd=90`, `ai_tier3_share_pct=0`, `ai_share_portfolio_weights=0`)
- `routers/data.py` — the JSON backup holds what can't be found again, bond prices typed by hand (`typed_prices`) included. After an import `_complete` adopts each listing and fetches prices and exchange rates in the background
- `services/news.py` — Yahoo's headlines, kept 4 h; a failed request is kept 5 min and shown as such (`unavailable()`), never as "no news"
- `services/db_backup.py` — `create_backup(keep)`: full gzip copy in `<db dir>/backups` minus `SECRET_KEYS`; new secrets must be added to `SECRET_KEYS`. `write_copy(target)` also serves `GET /api/data/full-copy`. CLI `investapp backup`
- `services/transactions.py` — `TransactionService`: the record of buys, sells, dividends and fees, and the source of truth for what is owned. `apply(add=, correct=, delete=, restore=, unlist=) → TransactionChange` is the only way to change it: all or none, then `position()` replays each touched asset at average cost (buying fees included) and stores quantity, average price, first purchase date and the cost-weighted purchase FX rate in `holding_metadata` / `watchlist_entries`, where everything else reads them. Never write those two for an owned asset directly: the next trade would overwrite it. `undo(change)` reverses one call; `remove_holding(symbol)` forgets a mistake, a sale is a `sell` entry. A known `import_ref` is skipped and listed. Holdings without entries become one opening buy (`OPENING_BUYS_SQL`, at start-up and before each change). Request handlers use `routers/transactions.save()`, which also fetches the price and FX rate
- `services/exclusions.py` — what the profile leaves out (`excluded_sectors`): asset-list sector tags, and topics (tobacco, weapons, gambling, alcohol, fossil fuels) by Yahoo's industry for a company (`asset_industries`; search endpoint, no crumb). `matches(profile, asset)` is the only test for it: used by screening (never brought back by the fallback), scoring and the check-up. Industries are looked up only while a topic is left out: after saving a profile (about a minute, in the background) and by the daily job `refresh_industries`; kept 180 days. Funds are not checked, and `unknown()` / `unchecked()` say on the profile page what can't be. Never add topics as sector tags: caps and allocation read those
- `services/share_splits.py` — splits of followed assets from Yahoo (`asset_splits`; job `check_splits`, and after each change to the record). A holding never changes by itself, because a broker shows old purchases in today's shares: `pending()` asks how many shares the broker shows now (Portfolio, Holdings; the check-up), and the answer becomes one `split` entry per split (`quantity` = new shares per old one, 1 = already counted). `known()` tells the file import which splits lie between a trade and today: `new_trades` recognises a trade in the shares of that time or in today's, and asks (`Answers.shares_are`) when no recorded trade shows which the file uses. `import_ref` `split:SYMBOL:DAY` keeps it from counting twice; deleting the entry brings the question back. Stored closes from before a split are downloaded again (`replace_prices_before`), never multiplied. An asset with an open question is left out of the true returns. Practice portfolios book splits by themselves (`trading/payouts.py`)
- `services/true_returns.py` — `true_returns(repo)`: money-weighted return of the recorded trades (yearly rate, or growth so far under a year) next to the same money in `DEFAULT_BENCHMARK` on the same days; dividends per year. Index and FX closes come dividend-adjusted from Yahoo into memory (6 h), never into the database. An asset with an undated or unpriced trade is left out whole and listed
- `services/money_split.py` — `split_money(repo, profile, amount)`: new money divided between the plan's core parts (`CORE_ALLOCATIONS`: shares, bonds, cash) by how far each is below target, never selling; one idea per part (largest broad fund held, else a broad fund that fits: `_best`). No AI. With no cash recorded, cash takes its plain share, because bank balances are not in the app. Gold and crypto funds are outside the plan (`part_of_plan` → None)
- `services/savings_goal.py` — one goal per profile (`savings_goals` table, in backups), `progress()`: status from the portfolio value, the monthly budget and fixed growth after inflation per part of the plan (`_GROWTH`, `_SWING`); all in today's money. No AI, and the goal is never put in a prompt
- `services/fx.py` — `FxService.rates_to(base, currencies)`; Yahoo pairs `USDEUR=X` cached in `fx_rates`; 15 min cooldown after a failed fetch (stale rates meanwhile); shared module provider
- `services/fundamentals.py` — `FundamentalsService.run_weekly()` Yahoo fundamentals for stocks/ETFs (hot tier); off with `INVESTAPP_FUNDAMENTALS_ENABLED=0`. Yahoo says `TSLA`, the lists `TSLA.US`: every Yahoo request goes through `_to_yahoo_symbol`. When Yahoo refuses the crumb, `fetch_statements` works the key figures out of the published statements (no crumb; never replaces a full snapshot; marked in `data_gaps`)
- `services/company_checks.py` — `CompanyCheckService(repo).run(symbol)` (fetches when missing or a week old) / `.stored(symbol)` (no network) → `CompanyChecks`: earnings quality, and the growth today's price assumes (`assumed_growth`, 8% a year wanted). No AI. Statements come from Yahoo's timeseries without the crumb, on demand, into `company_statements`; never add them to `FundamentalsSnapshot`, since the analysts' cache keys hash it. `_value()` checks price × shares against Yahoo's ratios, because a depositary receipt is not one share. Not for finance and property companies (`_not_suited`); no growth figure for utilities, unsteady currencies or no spare cash: say why, never show a misleading figure. Prompts get `ai_view()` (percentages only). Shown by `loadCompanyChecks()` in the chart and deep dive dialogs
- `services/etf_holdings.py` — `EtfHoldingsService.refresh({isin: name}, max_age)`: full share lists of held ETFs from iShares, Vanguard and Invesco (undocumented website files; a failure keeps the old list and stores the reason). `services/company_exposure.py` — `CompanyExposureService.build()`: each company's weight through ETFs plus direct shares, and ETF overlap (complete lists only); Yahoo's top 10 stands in for a missing list. Lines join on ISIN, cleaned name, or ticker + first word + US/non-US listing
- `services/quant_signals.py` — composite quant signal per candidate (feeds scoring)
- `services/ai_budget.py` — `AiBudget`: monthly cap, tier-2/3 split, `reserve`/`settle`/`release`, `cost_usd()`
- `services/ai_prices.py` — `PriceBook(repo)`: price of each Claude model from the Markdown edition of Anthropic's price page (the Models API has none), stored in `app_settings` as `ai_price_list`; job `refresh_ai_prices` and after saving Settings, only while the provider is Anthropic. `parse()` drops prices that look wrong (known model moved more than 3x from `BUILT_IN`, odd ratios) and refuses a page with fewer than 3 known models; a model with no price counts at the highest known one, when money is held and when use is recorded. A failed check keeps the last prices. Update `BUILT_IN` when models are added
- `services/ai_privacy.py` — `check_cloud_request()`, `forbidden_numbers(repo)`, `held_symbols(repo)`; raises `PrivacyViolation`
- `services/ai_client.py` — `AiClient.complete(req, input_tokens_estimate)` for Anthropic (lazy SDK) and OpenAI-compatible local models; `AiNotConfigured`, `AiRefusal`
- `services/analysis/deep_dive.py` — `DeepDiveService`: bull, bear and judge calls about one asset, on demand; stored in `ai_deep_dives`; `suggestions(repo)` lists held assets whose blend turned negative
- `services/analysis/` — `base` (analyst base, benchmarks; `Segment` itself lives in `models.py`), `personas` (3 stock analysts), `lookthrough` (ETF, math only), `blend` (5-step rating), `runner` (segment jobs, decision log), `segments`, `segment_report`, `scorecard` (settles views at their horizon, per-source track record), `slot` (one AI job at a time + the last job's outcome: `set_last`/`last`)
- `services/sizing.py` — deterministic amounts within caps (AI never outputs amounts); `services/caps.py` — current caps, outer bounds, tighten-now / loosen-on-approval, append-only `cap_changes`
- `services/market_context.py` — macro + regional valuations for the assessment; `services/ai_payload.py` also has `weights_view` (percentages only, by currency too)
- `services/portfolio_assessment.py` — one AI call: diagnosis, 5 scores, proposed caps, rebalancing ideas (amounts computed locally); stored in `portfolio_assessments`
- `services/assistant/` — the Assistant page; works with no AI. `commands` (typed request → `Intent`, by rules; an amount with two readings such as `1.250` is asked, never guessed, and so is a London price without a currency; `without_slips` offers the request meant by a typo, never carries it out; `_cannot` names the way to do what can't be typed), `assets.find_assets` (ISIN, ticker, name; several matches become choices), `service.AssistantService.handle`, `setup` (guided setup: 5 steps → profile values), `changes.ChangeLog` (every change is a `ChangeSet` with exact before/after state: propose → apply → undo; stops when the data changed in the meantime; holdings are written only through `TransactionService`, whose change is kept in `assistant_changes.record_json` and undone with it; the log holds the user's figures and must never enter an AI prompt). `PROFILE_LABELS` is the fail-closed list of profile fields it may change; where alerts are sent is not on it. Whether a change applies at once follows the automation level (`trading.agent.automation_level()`): levels 1 and 2 ask, 3 and up apply with Undo (removing a holding and raising a cap still ask, `Change.needs_ok`; so does anything spoken). The old setting `assistant_mode` is only read to tell a person who had `full` that the level decides now. It has no way to trade real money, or to change keys, the AI budget or the outer cap bounds
- `services/assistant/holding_changes.py` — `buy`, `sell`, `correct`, `remove`: a request about a holding → a `Change` with a `Trade` (entries to add or correct, or forget all) and the row that follows, worked out by replaying the record first. "I own N" corrects the single entry; with several recorded trades it refuses and points to the Portfolio page. An undated buy or sale after the first entry is dated today, and the reply says so
- `services/assistant/chat.py` — `Chat.say()`: what the rules can't answer goes to the chosen AI. Conversations live in memory (2 h idle, 20 at most) and are append-only, since thinking blocks are bound to the history; at most 6 rounds and 3 web searches per message. `note()` keeps what the app did without the AI (typed rules, buttons) and puts it in front of the next message: a new button or endpoint that changes something must call it, with `service.status_text` / `service.outcome`, never with a change's lines. `masking.Vault` swaps typed amounts and dates for labels (`[N1]`, `[D1]`) before a cloud AI sees them (in doubt it hides: a word with digits stays only when it is a listed ticker or ISIN), fills them back into the answer and does sums on them; a local model skips the privacy check. `tools.TOOLS` are the AI's only functions (find_asset, get_asset, get_situation, get_markets, calculate, request_change, get_practice, request_trade). `request_change` takes the same typed command a person would write and only proposes: the AI cannot raise a cap. `request_trade` goes to `trading.agent.request_trade` (pretend money, at most 5 per message, `ask_first` when spoken or after outside text was read, so it then waits at every level); the AI sees status and percentages only, and approval stays a button on the Automatic trading page. A tool that returns personal data must be listed in `tools.PERSONAL`, so its result is privacy-checked
- `AiClient.converse()` / `tool_results()` — one round of a tool conversation, Anthropic or local, budgeted like `complete()` plus $0.01 per web search
- **Voice** (`toggleListening`, `_listen` in `_script.html`): browser speech recognition, on the device where the browser offers it, otherwise only after the person agrees to the browser maker's service. The text lands in the box to check, never sent by itself; `spoken: true` makes every change ask first and repeat symbol, name and ISIN, at every level. Needs HTTPS or localhost
- `services/assistant/holdings_import.py` — `HoldingsImport.run(text, answers)`: a pasted list or a broker's CSV (titles in en/it/de/fr/es in `_TITLES`), positions or trades. When every trade of an asset has its day and price, each is recorded by itself with a reference made from its contents (`import_ref` `file:…`), so a longer or later file adds only what is new. A trade with the same day, side and shares as an entry from any source, at a price within 1%, is taken as that entry (one to one); a larger price gap is recorded and pointed out; otherwise they are netted to one buy at the average price. Fees, dividends and taxes come from the columns in `_MONEY_TITLES` and the type words `_DIVIDEND` / `_FEE`: a fee in the trade's currency goes in its `fee`, one in another currency becomes a `fee` entry; a dividend is stored as received, after tax (a tax line of the same asset and day is taken off it). Lines with a status such as cancelled or pending (`_NOT_DONE`) are left out and named, and so is a column that looks like a fee but isn't known. They need a recorded buy on or before their day. `holding_changes.new_payments` keeps them single: same amount (1%) within 4 days is the same dividend, another amount in that time is held back and named, never added. A trade's reference leaves the fee out, so a file read before fees were known only gets its fees added. Stateless: it returns questions (decimal sign, day or month first, whether tax is already off a dividend, today's price or price paid, which listing, what to do with holdings already here) or the finished change set; the page sends the same text again with the `Answers`. Always proposed, at every level; lines it can't use are named in `left_out`. No AI sees the list. Above `changes.FX_AT_ONCE` assets the entry exchange rates come from the backfill
- `services/assistant/screenshot.py` — `read(words) → Reading(rows, decimal)`: rows out of a broker's screenshot (table, app list, single asset, or names only). The browser reads the picture with Tesseract from `static/ocr/` (`_readShots`) and posts only words and their places to `/screenshot`; the picture must never be uploaded, and no AI reads it. The person checks the rows beside the picture (`_checkShots`), then they go to `/import` as a list. Only a price labelled average or paid is taken; ISIN look-alikes (O/0, S/5) are repaired from the catalog
- `services/assistant/checkup.py` — `check(repo) → list[Finding]`: missing prices and dates, purchase prices far from the market's of that day (pence taken for pounds, a slipped decimal sign; splits are allowed for), two listings of one product, limits, contradictions in the profile; rules only. Titles hold no amounts and no percentages, since they are sent by email or Telegram and read by the AI
- `services/assistant/reminders.py` — `run_hourly()` (job `assistant_reminders`): sends due reminders (table `assistant_reminders`; also an alert in the app; a failed send is retried the same day) and the weekly check-up (setting `assistant_weekly_checkup`, once a week from Monday 08:00, only what is new since the last run in `job_runs`). It looks at what is due, so it needs no entry in `_CATCH_UP_JOBS`. `NotificationService.deliver_text()` sends to the channels that are on. Setting and removing one go through `ChangeLog` (change kind `reminder`, `reminders.change()`), so both can be undone; setting applies at every level
- `services/assistant/connection.py`, `routers/connection.py` — `POST /mcp`: another AI assistant of the person's (such as Claude Code) can use InvestApp over MCP, tools only, no SDK; protocol 2026-07-28 plus the `initialize` versions 2025-11-25 and 2025-06-18. Off (404) until a key is made in Settings, after accepting a warning (`/api/connection`: GET, POST `{accepted: true}`, DELETE; PUT `/shares`); only its hash is stored (`CONNECTION_KEY`). InvestApp can't tell which AI is connected, so treat every answer as sent to that AI's company. No amounts ever (`ToolBox(amounts=False)`, personal results always privacy-checked). `Shares`: profile, holdings (names), weights, all off at first and separate from `ai_share_portfolio_weights`; `_only_shared` lists what may pass. Side ways that must stay closed while holdings are off: stored prices, figures and ratings (they exist mostly for followed assets), copies of the real portfolio, refusals of a trade, the order of holdings. `request_change` stores the wording in `assistant_requests` and answers the same whatever the records hold, since a different answer would let it work out amounts by trying; never evaluate a request while answering it. The person reviews it on the Assistant page, always as a proposal. Trades are practice only, sized in percent, always wait, and are also answered the same whatever happens
- `routers/assistant.py` — `/api/assistant/` (state), `/message` ({text, spoken, ask, conversation} → reply with `choices`, `sources`, `cost_usd`, `also`), `/conversations/{id}` (DELETE), `/import` ({text, answers} → {questions} or {change_set, left_out}; 422 when unreadable), `/screenshot` ({words} → {rows, decimal}), `/upkeep` ({findings, reminders, requests, weekly}), `/requests/{id}/review` (POST) and `/requests/{id}` (DELETE), `/reminders/{id}` (DELETE), `/weekly`, `/setup`, `/old-mode` (DELETE), `/changes/{id}/apply|dismiss|undo`
- `services/trading/` — automated trading, **simulated money only**. AI code may import `trading.agent` only (`request_trade`, `trade_status`, `trading_status`, `portfolios`, `portfolio_overview`, `automation_level`, `pause_trading`); a test enforces it. `checkpoint.py` holds the rules (pure; refuse, ask or send), `engine.py` the order's life and recovery, `controls.py` level/limits/locks (loosening needs the trading password), `ledger.py` the append-only hash-chained `trading_log` from which controls and fills are read, `broker.py` the interface and `SimulatedBroker`. Never add an AI function that approves or loosens, or SQL access for the AI. Messages to the AI contain no amounts. Rules and threat model: `docs/superpowers/specs/2026-12-22-automated-trading-design.md`
- `services/trading/practice.py` — practice portfolios (pretend money): one simulated account each, run by the user (`trade_by_hand`, checked by `check_by_hand`), the AI (accounts listed in the logged `Controls.accounts`) or both; every fill carries `by` (user, assistant, approved). Limits hold per account. `services/practice_ai.py` — `PracticeAdvisor`: one AI call on request proposes up to 5 trades (8 for an experiment) and sends them through `trading.agent`; `run_recorded` keeps each look in `practice_reviews`, `run_due_reviews` makes the regular ones (`review_every` 0, 7 or 28 days). The Practice page has dashed outlines and says "pretend": keep practice money impossible to confuse with real holdings. On screen say only "practice portfolio" and "pretend money", never "virtual" or "simulated"; the Trading page is called "Automatic trading". Lists there use `_tradeRows()`
- `services/trading/experiment.py` — an experiment is a practice portfolio with rows in `practice_companies` (4 to 20, fixed) and `ends_on`: `rivals()` (equal parts, simple rule, 1,000 random picks, same costs; stored in `rivals_json`), forecasts for every company or none (log kinds `forecast`, `forecast_result`), `score()`. After the last day the result is frozen in `final_json` and the AI loses access; the last forecasts still settle. Headlines are in its prompt without forcing `ask_first`: allowed only because the money is pretend and the list is fixed
- `services/trading/payouts.py` — dividends (cash before tax on the ex-day) and splits of practice positions, log kind `payout`. Read holdings and cost through `payouts.timeline()`, not from fills alone
- `routers/trading.py` — `/api/trading/state|controls|locks|pause|password|orders/{id}/approve|decline`, `/practice` (GET, POST), `/practice/companies?index=&count=` (random draw), `/practice/{id}/run-by|close|reviews|trade` (a trade without `seen_unit` only returns a review); for the signed-in user only. 403 with `password_needed` when a change loosens something
- `routers/ai.py` — `/api/ai/status`, `/test`, `/segments/*`, `/jobs/current`, `/assessment/*`, `/caps*`, `/deep-dive/*`, `/practice/estimate|run`
- `routers/universe.py` — `/search`, `/indices`, `/viewed/{symbol}`
- `routers/watchlist.py` — `POST /api/watchlist/` (JSON `WatchlistAddRequest`), `DELETE /api/watchlist/{symbol}`
- `routers/prices.py` — `GET /api/prices/{symbol}?horizon=`
- `routers/companies.py` — `GET /api/companies/{symbol}/checks`
- `routers/system.py` — `/catalog-status`, `/initialize-catalog`
- `templates/` — one served page built from partials: `index.html` (shell: theme script, sidebar, tab bar, More sheet, includes), `_page_<name>.html` (one per page), `_dialogs.html`, `_macros.html` (`ic`, `asset_row`, `empty`, `alert_item`, …), `_icons.html` (Lucide sprite), `_styles.css`, `_script.html` (all JS except `_script_trading.html` and `_script_practice.html`; `.html` so autoescape stays on). A new page needs its id in `_VALID_PAGES`; a form whose page stays needs `data-stays`. No build step. Tablet and phone (≤960 px): bottom tab bar (`tab_ids`: Dashboard/Portfolio/Markets/Assistant, then More) replaces the sidebar. A page added to `invest_pages` or `manage_pages` appears in the sidebar and the More sheet by itself; pages about the person's money go in `invest_pages`. Phone only (≤640 px, JS `_isPhone()`): grids `minmax(0,1fr)`, modals full-screen, 40 px targets. `showPage` pushes history; `hashchange` switches pages. Served-page tests: `tests/test_phone_layout.py`, `tests/test_ui_wiring.py`, `tests/test_portfolio_history.py` (markup balance, unique ids)
- **Look** (an engraved share certificate): colours are tokens in `_styles.css`, light and dark under the same names (`<html data-theme>`, set before first paint; choice in localStorage `investapp-theme`: auto/light/dark, `setTheme()`). Newsreader Display for page titles and headline figures, Geist for the rest; `static/guilloche.svg` only on the dashboard hero and the sign-in page. Rules: assets are one-line rows that open for detail (`.arow`, `toggleRow`), one card level, one primary button per view, icons (`ic()` / `_ic()`) and never emoji, dates through `_day()`, figures and dates in `_LOCALE` (never the browser's language), no hard-coded colours. Screenshots use invented data only
- **Tabs in a page**: `data-form-tabs` on the container, `.form-tab[data-form-tab=x]` and `#ftab-x.form-tab-pane`. Portfolio has Holdings, Returns (`trades`), Mix, Plan, Review and limits; `openPortfolioTab(name)` opens one from elsewhere, and new portfolio features go in a tab, not below the others. `#portfolio-tabs.is-empty` (nothing owned) shows only Holdings, with an invitation, and Plan
- **Adding what you own** has one door: `openHoldingModal()` (By ISIN, By hand, Import a list). `openImport()` opens the import from any page. Setup and import use the Assistant page alone (`_focusAssistant`, class `is-focused`)
- **First start**: with no saved profile the app opens on the Assistant's setup questions. `default_profile()` is neutral (no name, no amounts); ranking needs a saved profile
- **Page load never waits for the network**: `ui.py` calls `get_summary(repo=…, live_tiers=set())` (stored prices; a stored daily move older than 3 days is dropped) and macro comes from `MacroService.latest()` (last known figures, refreshed in a background thread; cache shared by all instances)

---

## Dynamic Universe (3-layer)

```
CATALOG (~11k, FTS-searchable)
  tables: asset_catalog, asset_index_memberships, asset_catalog_fts (FTS5 over symbol/name/isin)
  sources: curated CSVs (verified) + Wikipedia + SEC EDGAR (unverified until quote confirmed)
ACTIVE UNIVERSE (~1304, priced; budget=2500, recomputed daily 06:00)
TIERS (cost partition)
  hot  (~500)  → live fetch every 30-min cycle
  warm (~1500) → daily 04:00 refresh; cached for hot cycles
  cold (rest)  → weekly Sun 03:00
```

`data_quality`: `unverified` → `verified` (1st successful Yahoo quote) or `dead` (3 failures; hidden from search). Source priority: curated > listing > wikipedia > sec_edgar (lower never overwrites higher).

### Repository methods (storage.py)

- `bulk_upsert_catalog(entries)` — batched UPSERT. **Pitfall**: `asset_id=_slugify(symbol)` must be unique. `BT-A.L` and `BT.A.L` both slugify to `bt-a-l` → UNIQUE constraint. Dedup CSVs first; `BT-A.L` lives in `europe_blue_chips.csv` (`ftse100.csv` excludes it).
- `search_catalog(q, index_code=None, asset_type=None, region=None, sector=None, limit=50, verified_only=True)` — additive filters; `region`/`sector` use `LIKE %x%` on `regions_json`/`sectors_json`; returns dicts incl. `active`, `tier`, `index_memberships`, `regions`, `sectors`, `latest_price`; active rows ordered first
- `catalog_tag_spelling(dimension: "region"|"sector", label) → str | None` — exact, case-insensitive element match via `json_each` over `regions_json`/`sectors_json` (non-dead rows); returns the catalog's spelling. Used by `caps.canonical_label_key` to validate label overrides
- `list_index_codes_with_counts()`, `catalog_searchable_count()`, `catalog_type_counts()`, `catalog_region_counts(regions)`, `catalog_size() → (verified, active)`
- `mark_catalog_verified|viewed(symbol)`, `set_catalog_active_tier(symbol, tier)`
- `load_active_catalog(tier=None)`, `load_full_catalog()` → `list[AssetCandidate]` (neither carries `index_memberships`)
- `get_symbol_tiers(symbols)`, `get_latest_price_snapshots_as_dicts(symbols)`
- `bulk_set_catalog_tier({symbol: tier})`, `reset_catalog_all_tiers()`
- FX: `upsert_fx_rates({pair: rate})`, `get_fx_rates(pairs) → {pair: (rate, fetched_at)}`
- Fundamentals: `upsert_fundamentals(snapshot)`, `get_fundamentals(symbols)`, `get_fundamentals_by_sector(sector)`, `get_stale_fundamentals_symbols(symbols, max_age_days)`
- ETF lists: `save_etf_holdings(EtfHoldings)`, `save_etf_holdings_error(isin, issuer, error)`, `get_etf_holdings(isins)`
- AI decisions: `insert_ai_decision(row)`, `latest_decisions(symbols, source)`, `list_ai_decision_outcomes(unsettled_only)`, `settle_ai_decision(id, excess, note) → bool` (False when already settled; the only update on the log)
- Deep dives: `insert_deep_dive(...)`, `latest_deep_dive(symbol, status=None)`, `list_decision_ratings(symbol, source)` (newest first)
- AI usage: `insert_ai_usage(row)`, `sum_ai_cost(since_iso, tier=None)`, `ai_cost_by_job_type(since_iso)`
- `get_symbols_to_verify(limit, cooldown_days)`, `mark_verification_attempt_failed(symbol)`
- `get_curated_symbols()`, `get_recently_viewed_symbols(days=30)`, `get_verified_index_members(limit)`

### `recompute_active_universe()` priority

1. Curated → 2. Watchlist → 3. Profile-matched verified (iterates `load_full_catalog()`) → 4. Recently viewed (30d) → 5. `get_verified_index_members(limit=remaining*2)`. Last, `_take_funds_home` keeps one listing per fund (same ISIN, not shares): the one on the person's own exchange (`listings.at_home`), or the one they follow; the others leave the active set and stay searchable. A listing at home counts only once it has a price. It has source `listing` and takes the fund's facts and indices from the curated row. The setting `home_listings_of` makes the monitoring cycle recompute after a move to another country. Then hot/warm/cold tier assignment + LRU cache clear.

### Tiered screening

`ScreeningEngine.build_summary(stack, profile, *, repo=None, live_tiers=None)`. `_load_quotes()` partitions by `repo.get_symbol_tiers()`: live tiers hit Yahoo; cached read DB and wrap as `QuoteSnapshot(source="db_cache")`. Monitoring cycle passes `live_tiers={"hot"}`; warm/cold crons their own tier.

### Cron jobs (app.py)

| Job | Schedule |
|---|---|
| `recompute_active_universe` | daily 06:00 |
| `refresh_warm_tier` | daily 04:00 |
| `refresh_cold_tier` | Sunday 03:00 |
| `refresh_fundamentals` | Sunday 07:30 |
| `refresh_etf_holdings` | Sunday 07:50 (held ETFs only; off with `INVESTAPP_FUNDAMENTALS_ENABLED=0`) |
| `weekly_ai_analysis` | Sunday 08:30 (skipped if AI not configured) |
| `collect_ai_batches` | every 15 min, and at start-up |
| `refresh_ai_prices` | at start-up, then daily (only with Claude as the AI provider) |
| `settle_ai_views` | daily 01:30, and at start-up |
| `check_splits` | at start-up, then daily |
| `refresh_industries` | at start-up, then daily (only while the profile leaves out a topic) |
| `trading_check` | every 5 min, and at start-up (loss caps, unfinished orders, expired requests) |
| `practice_values` | hourly, and at start-up (prices and today's value of each practice portfolio) |
| `practice_reviews` | hourly: AI looks that are due, only where the user turned them on |
| `assistant_reminders` | hourly, sends from 08:00: due reminders, and once a week the check-up |
| `backfill_entry_fx` | at start-up, then daily (50 holdings/run) |
| `monthly_portfolio_assessment` | day 1, 08:00 (skipped if AI not configured) |
| `build_catalog` | Saturday 02:00 |
| `verify_catalog` | every 2h |
| `database_backup` | daily 05:00, only if `INVESTAPP_DB_BACKUP_KEEP` > 0 (Docker: 7) |

`schedule_missed_jobs()` records the weekly/monthly jobs in `job_runs` and runs a missed one after start-up (`_CATCH_UP_JOBS`); never on a first start.

First start: the start-up thread calls `MonitoringWorkflow.prepare_first_start()` before the first cycle. It loads the built-in lists when the catalog is empty or the CSV files changed (`built_in_lists_stamp`; entries no longer listed are hidden unless followed, `retire_curated`) and fetches a price for active assets that never had one. The first ranking also recomputes the tiers. Saving a holding calls `routers/prices.ensure_price(symbol)`, so its value is right at once.

### Scripts (`scripts/`)

- `build_catalog.py` — seed from CSVs + Wikipedia + EDGAR; `_CSV_TO_INDEX` maps file→index; `_SYMBOL_EXTRA_INDICES` adds per-symbol extras (STOXX 50 trackers: `EXW1.DE`, `SXRT.DE`, `XESC.DE`; STOXX 600 trackers: `EXSA.DE`, `LYP6.DE`, `MEUD.PA`)
- `scrape_wikipedia_indices.py` — `fetch_all_indices()` collects all wikitables, selects via `_select_constituents_table` + `_col_idx`. Covers FTSE_MIB / FTSE_100 / DAX / CAC_40 / AEX / IBEX_35 / SMI / STOXX_50 / NIKKEI_225 / HANG_SENG / OMX_30 / BEL_20.
- `scrape_sec_edgar.py` — `fetch_all()` from SEC company_tickers.json
- `verify_catalog_batch.py` — `verify_batch(repo, batch_size, cooldown_days, _provider=None)` (provider injection for tests)
- `build_demo.py` + `demo/` — the online demo: the real app in the visitor's browser (Pyodide) on an invented person and market, plus recorded first answers (`docs/demo.md`). `demo/engine.py` runs the app without server, threads or network; what needs the outside world goes in its `_REFUSED`; a new dependency goes in `demo/packages.txt`. The app's page lives in a frame there (`demo/inside.js` takes over fetch, forms, downloads and history), so use `location.reload()` only where it is now, or adapt `_page()`. Runs only in a process of its own (`tests/test_demo.py`)
- `build_sp500_csv.py`, `cross_tag_healthcare.py`, `tag_semis_extras.py`, `retag_bond_csvs.py` (idempotent)

---

## Markets Explorer (Markets tab, `_page_markets.html` + `_script.html`)

One card: search input and "Analyse this segment" → sticky filter bar → ranked entries (`#market-board-list`, 25 rows, `#market-board-more` adds 25: `_BOARD_PAGE`, `_capBoard`) → catalog stubs (`#explorer-catalog-divider` + `#explorer-catalog-results`, in catalog mode) → Best in each category below. Side column: biggest moves, economy.

### Filter bar — sticky + folded

`.filter-bar` is sticky; `.is-stuck` adds a shadow. The header row always shows type chips, the Ranked / Full catalog switch, Clear and the Filters button (`#filter-toggle-btn`). `.is-minimized` (the default at every width) hides `.filter-more` (sector, match, risk, dividends, region, index); active filters then show as removable chips in `.filter-active` (`_renderActiveFilters`). `_onMarketsScroll()` folds it once per visit when `scrollY > 240` (not for 900 ms after a smart scroll, `_explorerScrollLockUntil`). Match and Risk carry `.filter-ranked-hint` (ranked assets only).

### State + handlers

```js
_explorerState = {
  query: '',
  view: 'ranked',     // 'ranked' | 'catalog' — drives _scrollToView AND forces needsCatalog
  filters: { type, sector, score, risk, index, region, exchange }  // all 'all' by default
}
_explorerGen = 0                 // race-condition counter for stale API responses
_explorerScrollLockUntil = 0     // suppresses auto-minimize during smart-scroll
_filterAutoMinimizedOnce = false // one-shot per Markets-tab visit
```

- `setExplorerView(value, btn)` — updates `view`, `_applyExplorer().then(_scrollToView)`. View=`catalog` FORCES `needsCatalog=true`.
- `setExplorerFilter(group, value, btn)` — updates filter, `_applyExplorer().then(_scrollToView)`.
- `explorerSearch(query)` — 200 ms debounce → `_applyExplorer()` (no scroll, avoids typing jitter).
- `resetExplorerFilters()` — clears filters, sets `view='ranked'`, clears query.
- `toggleFilterBar()` / `_setFilterBarMinimized(bool)` — fold toggle.
- `_scrollToView()` — scrolls to `#market-board-list` (view='ranked') or `#explorer-catalog-divider` (view='catalog'); falls back to ranked if catalog hidden. Offsets for sticky bar height. Sets `_explorerScrollLockUntil = Date.now() + 900`.
- Backward-compat aliases: `setMarketFilter`, `setUniverseFilter`, `setUniverseIndex`, `resetMarketFilters`, `universeSearch`, `_loadUniverseIndexChips`.

### `_applyExplorer()` pipeline

1. `needsCatalog = view==='catalog' || query || index!=='all' || region!=='all' || exchange!=='all' || sector!=='all'`
2. If `needsCatalog`: fetch `/api/universe/search?limit=500&verified_only=false&q=&asset_type=&sector=&index=&region=`. Race-guard via `_explorerGen` (bail if newer call superseded). Build `apiSymbols = Set(results.symbol.lower)`. On error, `apiSymbols=null` (graceful — ranked list not API-gated).
3. Filter `.market-board-entry` cards client-side: `type` (membership on `data-asset-types`), `sector` (`data-sectors`), `score` (`data-score-tier`), `risk` (`data-risk`), query substring on symbol/name/ISIN, AND `apiSymbols.has(symbol)` when set — **this is how Index/Region/Sector narrow the ranked list**.
4. Dim sections carrying `.filter-ranked-hint` (Score + Risk only) when ranked is empty in catalog mode. Anchored via `hint.closest('.filter-section')` — NOT a `.filter-double` selector, because Asset Type/View is also a `.filter-double`.
5. Render catalog stubs (dedup against visible ranked symbols). Meta `#explorer-search-meta`: `{ranked} ranked · {catalog} catalog`.
6. Hide Category Leaders (`#market-category-card`) when query, sector, score, or risk is active.

### Chips & cards

- **Index/Region chips**: `_loadExplorerDynamicChips()` fetches `/api/universe/indices` on tab open, fills `#explorer-index-chips` and `#explorer-region-chips`. Skips the Type group (static chips already exist).
- **Card data attrs** on `.market-board-entry`: `data-asset-type`, `data-asset-types` (csv), `data-sectors` (csv), `data-score-tier`, `data-risk`, `data-symbol`, `data-isin`, `data-name`. **Filter logic uses membership, not equality** — `bond|etf` items match both Bond and ETF chips.
- **`_renderUniverseResult(r)`** — renders active cards (price/tier/index badges) and catalog stubs (`catalog` pill + "Load prices"). Both include Watch and Portfolio buttons.
- **`loadCatalogPrices(symbol, name, isin, assetType, btn)`** — marks viewed, opens trend modal.

### Quick-action buttons (Dashboard + Markets cards)

- `quickAddToWatchlist(...)` — POST `/api/watchlist/`; success → btn becomes "Watching" (disabled); 409 handled.
- `POST /api/watchlist/` with a `quantity` for an asset that is watched but not owned turns it into a holding by recording a buy (`first_buy`); 409 only when it is owned already. The Watchlist page lists only what is not owned (`_watch_rows` in `ui.py`)
- `openPortfolioModal(symbol, name, assetId, assetType, price, currency)` (first buy) and `openTradeModal({kind, symbol, name, currency, first?, tx?})` (buy more, sell, dividend; with `tx` it corrects or deletes that entry) share `#pam-backdrop` and post to `/api/transactions/`. A refused change shows its reason in the dialog; success → toast + `_portfolioChanged()`. `loadTrades()` fills "Trades and dividends" on the Portfolio page.
- Arguments inside a double-quoted `onclick` need escaping: `{{ x|tojson|forceescape }}` in Jinja, `_esc(JSON.stringify(x))` in JS.
- `showBuildToast(message, type='success'|'error')` — `#build-toast`, auto-hides 8 s.

### System page

- `#catalog-status-line` shows verified/active counts + building state.
- "Load built-in lists" → `initCatalog(false)` → sync POST `/api/system/initialize-catalog`.
- "Build full catalog" → `initCatalog(true)` (background); `_startBuildPoller(statusEl)` polls `/catalog-status` every 15 s; on completion calls `_loadExplorerDynamicChips()` (only if `#explorer-index-chips` exists).
- `system.py`: `_build_active` flag + `_build_lock`; post-build verify loop (60 × 500-symbol batches, 1 s cooldown).

---

## API endpoints

- `GET /api/universe/search?q=&index=&asset_type=&region=&sector=&exchange=&online=&limit=50&verified_only=false`: the catalog, then (without `verified_only` or `index`) the wide list; `exchange` is a ticker suffix or `US`; `online=true` adds Yahoo's search (`online_failed`) → `{total, results:[{symbol, name, active, tier, index_memberships, regions, sectors, verified_at, latest_price, ...}]}`. Markets Explorer passes `limit=500` in catalog mode so the symbol set covers the full active universe for ranked-list gating.
- `GET /api/universe/indices` → `{total, groups:[{label, chips:[{kind, value, label, count}]}]}` — groups Type / Region / Index / Exchange. Region chip values: `"United States"`, `"Europe"`, `"Asia"`, `"Global"`, `"Emerging Markets"`. Index chip values: codes (`"SP500"`, `"FTSE_MIB"`, …).
- `POST /api/universe/viewed/{symbol}` → `{ok: true}`
- `GET /api/system/catalog-status` → `{verified, active, has_catalog, building}`
- `POST /api/system/initialize-catalog?include_web=false` → `{status, verified, active, message}`
- `GET /api/portfolio/history?horizon=` (`1m|3m|6m|1a|3a|5a|ytd|max`, default `1a`) → `{base_currency, points:[{date,value}], missing_symbols}`: today's holdings priced on each past day at today's FX; not a replay of past trades
- `GET /api/portfolio/split?amount=` (default: the profile's monthly budget; 404 without a profile) → `MoneySplit` `{base_currency, amount, parts:[{part, target_pct, current_pct, amount, idea}], cash_unknown, left_out:{symbol: no_value|not_in_plan}}`
- `GET /api/portfolio/goal` → `GoalProgress` or null (404 without a profile), `PUT` ({name, amount, target_date}; 422 for a month that is not in the future), `DELETE`
- `GET /api/portfolio/returns` → `TrueReturns` `{since, value, gain, return_pct, per_year, benchmark_symbol, benchmark_value, benchmark_pct, dividends_12m, dividends:[{year, amount}], left_out:{symbol: no_date|no_price|no_value|no_rate|split}}`; benchmark fields are null when its prices are missing or more was taken out than it would have grown to
- `POST /api/watchlist/` (JSON `WatchlistAddRequest`) → 201 or 409
- `GET /api/transactions/splits` → `[{symbol, name, splits, choices:[{count, quantity}]}]`; `POST /api/transactions/splits/{symbol}` with one of the choices → 201 `TransactionChange`, 409 when the record changed since
- `GET /api/transactions/?symbol=` (newest first), `POST /api/transactions/` (list of `TransactionInput`, all or none → 201 `TransactionChange`), `PUT|DELETE /api/transactions/{tx_id}`; 422 with a plain reason when the change makes no sense, such as selling more than is owned. `DELETE /api/watchlist/{symbol}` on a holding deletes its entries too; `PUT /api/portfolio/holdings/{id}/metadata` answers 409 once there is more than one trade
- `GET /api/ai/status` → `{configured, provider, models, monthly_cap, spent_this_month, remaining_tier2/3, by_job_type, share_portfolio_weights}` (never the key)
- `GET /api/ai/scorecard` → `{sources:[{source, pending, scored, hits, no_direction, unscored, assets, hit_rate, hit_rate_low, hit_rate_high, independent, avg_excess_return}], next_due}`; needs no AI provider
- `GET /api/ai/prices` → `{chosen: {default|thorough: {model, input, output, source: page|built_in|highest, looks_wrong, long_over}}, checked_at, problem, models}`; `POST` reads the price page first
- `POST /api/ai/test` — tiny live call through `AiClient` to check the setup
- `POST /api/ai/segments/estimate|run` (Segment body; run 409 when busy), `GET /api/ai/jobs/current` → `{status, kind: segment_analysis|assessment|weekly_ai_analysis|null, done, total, report, result, detail}` (running job, else the last outcome of any kind); `/segments/estimate` returns `{configured: false, detail}` when AI is not set up
- `POST /api/ai/assessment/estimate|run`, `GET /api/ai/assessment/latest`
- `POST /api/ai/deep-dive/estimate|run` ({symbol, thorough}; run 409 when busy), `GET /api/ai/deep-dive/{symbol}/latest` → `{deep_dive}`, `GET /api/ai/deep-dive/suggestions`; in `/jobs/current` the kind is `deep_dive` and `subject` is the symbol
- `GET /api/portfolio/look-through` → `{companies (top 20), company_count, seen_pct, funds:[{symbol, portfolio_pct, listed_pct, companies, source: issuer|top_holdings|null, as_of, note}], overlaps:[{a, b, overlap_pct}], can_refresh}` (percentages only); `POST .../refresh` downloads lists older than a day (409 when running)
- `GET /api/ai/caps` → `{current, outer, pending, history}`; `POST /api/ai/caps/{id}/approve|reject` (404/409); `PUT /api/ai/caps/outer` ({key: fraction in (0,1]}, 422); `current` also holds label overrides `region:<label>` / `sector:<label>` (catalog tags, same bounds as the dimension; proposed only by the assessment); `DELETE /api/ai/caps/override/{key}` writes a removal sentinel (0), 404 when none
- `GET /api/config` masks secrets (API keys, passwords, tokens) as `"__set__"`; saving `"__set__"` keeps the stored value
- `GET /api/prices/{symbol}?horizon=` → `{symbol, currency, horizon, points:[{date,price}], first_price, last_price, change_percent}`. Horizons: `1d`/`5d` (intraday hourly, ISO UTC, never stored — calls `YahooQuoteProvider.fetch_intraday_prices()`), `1m`/`3m`/`6m`/`1a`/`3a`/`5a`/`ytd`/`max` (daily from `asset_price_snapshots`; lazy backfill via `fetch_historical_prices()`; per-symbol+horizon cooldown 1 h; `max` from `2000-01-01`). Legacy aliases `1y`/`5y`.
- `GET /api/companies/{symbol}/checks` → `CompanyChecks` `{status: ok|not_a_company|not_suited|no_figures, reason, figures_to, earnings: {verdict, label, text, points}, growth: {level, label, text, caveats, assumed_pct, sales_growth_pct}}`; always 200
- `PUT /api/prices/{symbol}` ({price in percent, day?}) → 204: the typed price of a single bond; 422 for anything else or a day in the future. `GET` answers in percent for a bond, with currency `%`

---

## Chart modal (`_dialogs.html` + `_script.html`)

`openTrendModal(cardEl)` — needs `data-symbol`, `data-name`, `data-isin`, `data-asset-type` on the card. Pills: `1D 5D 1M 3M 6M 1Y 3Y 5Y YTD Max` (`_horizonLabel`; the API keeps `1a`/`3a`/`5a`). Crosshair plugin; dotted reference line at `last_price`. Tooltip: Close + Δ vs prev bar + % from period high. Intraday labels: UTC ISO → local time via `new Date("...Z").toLocaleTimeString()`.

---

## Universe CSVs (~1304 symbols, always active)

`data/universes/*.csv` — header: `symbol,name,asset_type,regions,sectors,risk_level,themes,isin,ter_pct,price_currency,supported_platforms,notes`. Multi-value pipe-delimited (`|`). Fees (`ter_pct`) come from the issuer; Yahoo's are often out of date for European funds. Seeded with `source='curated'`, `data_quality='verified'`, `active=1`.

| File | Index code | Count |
|---|---|---|
| sp500.csv | SP500 | 503 |
| ftse_mib.csv | FTSE_MIB | 39 |
| europe_blue_chips.csv | EU_BLUE_CHIP | ~100 |
| etfs_us.csv | ETF_US | ~153 |
| etfs_ucits.csv | ETF_UCITS | ~81 |
| funds.csv | FUND | 94 |
| bonds.csv | BOND | 25 |
| ftse100.csv | FTSE_100 | 74 |
| dax.csv | DAX | 23 |
| cac40.csv | CAC_40 | 18 |
| aex.csv | AEX | 16 |
| ibex35.csv | IBEX_35 | 29 |
| smi.csv | SMI | 12 |
| eurostoxx50.csv | STOXX_50 | 4 |
| hang_seng.csv | HANG_SENG | 85 |
| omx30.csv | OMX_30 | 26 |
| bel20.csv | BEL_20 | 18 |

---

## Scoring (`recommendations._score_candidate`)

| Component | Points |
|---|---|
| Base | +30 |
| Asset type match | +18 |
| Region match | +14 |
| Primary sector (`sectors[0]`) | +12 |
| Secondary/cross-tag sector | +6 |
| Excluded sector or topic | −25 |
| Risk alignment (dist 0/1/2/3+) | +18/+10/+2/−10 |
| Investment objectives (per hit, max 3) | +6 |
| ESG pref + ESG theme | +8 |
| Dividend pref + income theme | +8 |
| Portfolio income need + income/bond | +6 |
| TER ≤0.10% / ≤0.30% / >0.50% | +6/+2/−5 |
| Quant signals composite × 8 (±8 max) | ±8 |

---

## AI tier (Phases A and B)

- **Base currency**: portfolio and recommendations convert holdings into the profile base currency via `FxService`; currencies with no rate are listed as unconverted, never mixed.
- **Privacy** (cloud only; local models skip it): no amounts in prompts. `forbidden_numbers(repo)` (built from `PortfolioService`) collects the user's figures; whole numbers under 100 only count next to a held symbol or a unit word (shares, units, qty), numbers followed by % are ignored. Prompt data comes only from the fail-closed allow-lists in `services/ai_payload.py` (`profile_view`, `snapshot_view`, `weights_view`); fields added to models stay out until listed there. Portfolio weights are allowed only when `ai_share_portfolio_weights=1`. Violation raises before any spend.
- **Budget**: `complete()` reserves the estimated worst-case cost (full `max_output_tokens`), calls, then settles real usage; a failed call releases the reservation. Over the monthly cap or tier share -> `BudgetExceeded`. Local calls cost 0. Models that declined before a fallback answered are counted too (`usage.iterations`).
- **Reply limits**: current models always think and thinking counts towards `max_output_tokens`, so every limit is well above the text asked for. A strict function call can end as `schema_enforcement_failed` (Claude 5.6): `SchemaMismatch`, asked once more by the chat, never run.
- **Tables (Phase B)**: `ai_decisions` (decision log), `cap_changes` (append-only), `portfolio_assessments`, `ai_batches`.
- **Batch (weekly job, Anthropic only)**: `run_weekly_job` submits every uncached persona request as one half-price batch (`AiClient.submit_batch`: privacy-checks each, reserves the summed `batch=True` estimate, writes an `ai_batches` row) and returns; `collect_ai_batches` (every 15 min, and once at start-up) re-creates open batches' in-process reservations, collects ended ones (`collect_batch` settles usage and closes the row in one transaction), writes views through `PersonaAnalyst.view_from_outcome` (same path as sync) and runs look-through + blends via `analyse_symbols(provided=...)`; open batches older than 26 h are `expired` and released. Local provider: synchronous. Collection needs only a stored Anthropic key (any provider); an expired batch is charged at its estimate.
- **ETF thesis**: look-through may ask the AI for the thesis text only (`ai_etf_thesis`, default on; tier 2, 300 tokens); reused while the cache_key is unchanged; template on any error.
- **Deep dive** (`analysis/deep_dive.py`): the worst-case cost of all three calls is held first (`AiClient.hold`, then `complete(..., hold=)` draws from it, then `release_hold`). Missing or old fundamentals and prices are fetched before any AI call; a stock without company figures stops there (`no_data`). Prompts hold no prices, only returns as percentages. Headlines go in as JSON data, and one that trips the privacy check is left out. Only the judge learns that the asset is held (weight only with `ai_share_portfolio_weights` or a local model). The logged conviction is placed inside the rating's band, so it always matches `rating_for`. Incomplete or unreadable runs are stored but log no decision. Current models always think and thinking counts towards `max_output_tokens`, so the limits (4000/4000/6000) are far above the text asked for.
- **Entry-date FX**: `holding_metadata.entry_fx_rate/entry_fx_date/entry_fx_pair`; cost basis at the purchase-date rate (`FxService.rate_on`), so P&L includes currency moves; a missing or stale rate (pair ≠ `<cost cur><base>=X`) falls back to today's and is flagged (`cost_at_today_fx`, summary `cost_at_today_fx_count/_symbols`). Saving never fails on FX. `rate_on` fetches with `raise_errors=True`: an outage raises → FX cooldown → the backfill stops; no bars → None → next holding.
- **Daily bar dates**: `YahooQuoteProvider.fetch_historical_prices` labels every daily bar with its date in the exchange's time zone (`exchangeTimezoneName`), not UTC, for all callers (bars opening before midnight UTC, e.g. London-time FX, ASX). Rows stored before 2026-10-29 keep their UTC dates. Intraday (1d/5d) is unaffected.
- **Sizing base**: `sizing.suggest` weighs against P = holdings value + deployable (lump sum + monthly budget); the assessment's `target_pct`, its caps clamp and its amounts use holdings value only (the weights sent are % of holdings).
- **AI-view freshness**: cards show a blend younger than 30 days (`views.MAX_AGE`); `record_blend` and the look-through compare against the symbol's latest row for that source and write a new row when the key differs or that row is older than 7 days (`blend.REINSERT_AFTER`).
- **Scorecard** (`analysis/scorecard.py`): `horizon_days` are trading days (252 = 365 calendar days). A view settles once its horizon day is over: asset total return converted into the benchmark's currency (`FxService.rate_on` at both dates) minus the stored benchmark's. Both ends come from freshly fetched dividend- and split-adjusted closes (`fetch_historical_prices(adjusted=True)`, never stored), not from `price_at_decision`, which predates later splits. Close on the day or up to 10 days before. Missing data is retried nightly for 30 days past the horizon, then the row is closed with `settlement_note` (`no_price`, `no_benchmark_price`, `no_fx_rate`; at once: `no_horizon`, `is_benchmark`) and no `excess_return`. An outage never closes a row; three in a row stop the run's fetches. `excess_return` is stored unsigned by direction; the summary signs it. Hold-range convictions (|c| < 0.15) take no side and stay out of the hit rate. `hit_rate_low/_high` is a 95% Wilson range over `independent` views: overlapping views on one asset count as one, weighted by Kish's effective sample size.
- **UI**: System page "AI scorecard" card; Markets "Analyse this segment" (report + AI view badges); Portfolio page has the assessment card, caps panel and exposure by currency (computed client-side from holdings). Pollers only react to their own `kind`.
- Missing SDK with a key set -> `AiNotConfigured("Install the AI extra: pip install -e .[ai]")`.

---

## Env

`.env` at repo root (see `.env.example` for the full list):
- `INVESTAPP_MARKET_PROVIDER` (default `multi`)
- `INVESTAPP_DATABASE_PATH`
- `INVESTAPP_ENV` (`production` requires the login), `INVESTAPP_AUTH_USERNAME`, `INVESTAPP_AUTH_PASSWORD` (both or neither)
- `INVESTAPP_DB_BACKUP_KEEP` (default 0 = off)
- `INVESTAPP_ASSISTANT_WEB_SEARCH` (default 1; Anthropic only)
- `INVESTAPP_ALPHA_VANTAGE_KEY` (optional, daily scout only)
- `INVESTAPP_TWELVE_DATA_KEY` (optional)
- `INVESTAPP_FUNDAMENTALS_ENABLED` (default on; `0` disables fundamentals job)
- `INVESTAPP_AI_PROVIDER`, `_ANTHROPIC_API_KEY`, `_AI_LOCAL_BASE_URL`, `_AI_LOCAL_MODEL`, `_AI_MODEL_DEFAULT`, `_AI_MODEL_THOROUGH`, `_AI_MONTHLY_BUDGET_USD`, `_AI_TIER3_SHARE_PCT`, `_AI_SHARE_PORTFOLIO_WEIGHTS` (seed the matching app_settings)
