# InvestApp

[![CI](https://github.com/TheMattHub/InvestApp/actions/workflows/ci.yml/badge.svg)](https://github.com/TheMattHub/InvestApp/actions/workflows/ci.yml)

A personal finance monitoring and recommendation tool. It learns your profile, screens a live market universe against it, tracks top movers, and delivers daily digests or instant alerts by email or Telegram.

> **Status:** First release. Actively used and functional, but the API and data
> model may still change between minor versions. Licensed under the
> [AGPL-3.0](#license).
>
> **Disclaimer:** InvestApp is a personal research and monitoring tool, not a licensed
> financial advisor. Match scores, rankings, and "recommendations" are the output of a
> transparent, rule-based heuristic — not investment advice, and not a guarantee of
> future performance. All market data may be delayed, incomplete, or wrong. You are
> solely responsible for your own investment decisions; do your own research and
> consult a qualified professional before acting on anything this app surfaces.

---

## Screenshots

![Dashboard: portfolio value over time, top picks, alerts and allocation plan](docs/screenshots/dashboard.png)

| Markets Explorer | Price chart | Portfolio |
| --- | --- | --- |
| ![Markets: search, filter and rank stocks, ETFs, bonds and funds](docs/screenshots/markets-explorer.png) | ![Price chart with selectable horizons and a reference line at the last price](docs/screenshots/price-chart.png) | ![Portfolio: holdings with value, share and return](docs/screenshots/portfolio.png) |

---

## Features

- **Profile-driven recommendations, explained.** A questionnaire (risk tolerance,
  horizon, objectives, ESG/dividend preferences, sector/region tilts) drives a
  transparent, rule-based scoring engine — every recommendation ships with the list of
  reasons it matched, not a black-box score. Long-term vs. active-trader styles get
  differently weighted logic (fundamentals-first vs. momentum-aware).
- **Markets Explorer.** Search and filter a curated + catalog-backed universe of stocks,
  ETFs, bonds, funds, and indices by type, sector, region, index membership, distribution
  policy (accumulating/distributing), and match score against your profile.
- **Watchlist & portfolio tracking.** Add real holdings with live price, cost basis, and
  unrealized P&L; record buys, sells and dividends and correct them later; or build **virtual portfolios** and run historical **what-if
  simulations** against real price history.
- **Investment strategy guidance**, not just a ranked list — lump-sum vs. PAC
  (cost-averaging) vs. hybrid vs. wait, based on trend position, volatility, and your
  available funding.
- **Notifications** by email or Telegram: daily digests, instant alerts, and monitoring
  spotlights.
- **Portfolio value over time.** The dashboard opens on what your holdings are worth and how that
  moved over 1 month to 5 years.
- **Light and dark.** Follows the device, or pick one in Settings.
- **Works on a phone.** Below tablet width the sidebar becomes a bottom tab bar
  (Dashboard, Portfolio, Markets, Assistant, More); pages fit the screen, and charts and
  forms open full-screen.
- **Look inside your ETFs.** See each company's true weight across your ETFs and your own
  shares, and how much your ETFs overlap. Full lists come from iShares, Vanguard and Invesco;
  for other ETFs only the largest holdings are known.
- **Multi-currency portfolio.** Holdings are converted to your profile's base currency;
  cost basis uses the exchange rate of the purchase date, so P&L includes currency moves.
- **Optional AI analysis** (bring your own Anthropic key, or a local model). See
  [AI analysis](#ai-analysis-optional) below.

---

## The assistant

A new install opens with a few questions and builds your profile from the answers. After that, type
what you want on the **Assistant** page: "I own 10 VWCE at 110", "watch Enel", "less risk",
"max 4% per stock". It shows a list of what would change; you confirm it, and can undo it later. It
runs on your computer by fixed rules, needs no AI account, and cannot trade with real money.

**Import what you own** reads a pasted list or the CSV file from your broker, with column titles in
English, Italian, German, French or Spanish. It asks when a number, a date or a product could mean two
things, names the lines it left out, and changes nothing until you confirm. It also reads **screenshots**
of your broker's page or app. Your browser reads them on your own device, the pictures are not uploaded,
and you check each line beside the picture first.

It also **keeps your records in order**. "Worth a look" lists missing purchase prices, limits you are
above and answers that contradict each other. Type "remind me every month to invest" for a reminder. Both can
reach you by email or Telegram; the check-up message names assets but no amounts.

If you set up an AI under **Settings**, you can also ask it questions about strategies, products and
the markets. Amounts and dates you type are replaced by labels before a cloud AI sees them, web
sources are listed with their dates, and each answer shows what it cost. In browsers with speech
recognition you can speak instead of typing: you check the text before sending it, and a spoken
request always shows the exact asset for you to confirm. Answers are opinions, not financial advice.

**Connect another assistant.** If you already use an AI assistant that supports MCP, such as Claude Code,
create a key under **Settings** and it can look up markets, use your practice portfolios and leave requests
that wait for your yes. This is off by default. Before you use it:

- What the assistant reads goes to the company that runs it, unless its model runs on your own computer. So
  does everything you type to it. InvestApp cannot tell which AI is connected.
- It never gets amounts, share counts or cash from InvestApp. Your profile, the names of what you own and
  their percentages have a switch each, all off at first.
- An assistant that works on the same computer may be able to open InvestApp's pages or its database file and
  see everything. Don't start it in InvestApp's folder or let it read that folder, and
  [set a login](#use-from-a-phone).
- The private choice is a model on your own computer, set up under AI analysts in Settings and used on the
  Assistant page. Then nothing goes to an AI company.

---

## Quick start (5 minutes)

### 1. Install

```
pip install -e .
```

> **First time only.** Run this once from the repo root. A virtual environment is recommended but not required.

### 2. Start the server

```
investapp start
```

Or with the module form:

```
python -m investapp.manage start
```

The dashboard opens at **http://127.0.0.1:8765** by default.

### 3. Open in browser automatically

```
investapp open
```

Starts the server if it is not already running, then opens the browser.

### 4. Other commands

| Command | Effect |
|---|---|
| `investapp stop` | Stop the background server |
| `investapp restart` | Restart |
| `investapp status` | Show PID and URL |
| `investapp logs` | Print the last 40 log lines |
| `investapp logs -n 100` | Print more lines |

Logs are written to `data/logs/web.log`.

---

## Configuration (no .env required)

Everything can be configured from the **Config** page in the dashboard — market provider, Telegram bot token, GitHub backup credentials, and SMTP settings.

A `.env` file is optional. If you create one (copy `.env.example` to `.env`), values there act as defaults that the Config page can override. Infrastructure settings (port, database path, optional Basic Auth) can only be set via `.env`.

Key `.env` settings:

```
INVESTAPP_WEB_PORT=8765          # change if 8765 is taken
INVESTAPP_DATABASE_PATH=data/investapp.db
INVESTAPP_AUTH_USERNAME=         # leave both blank = no login (local use only)
INVESTAPP_AUTH_PASSWORD=
```

---

## Market data

The default provider is **multi** — Yahoo Finance (batched) as the primary quote source,
cross-validated against Stooq / Twelve Data. Change it on the Config page at any time.

Yahoo sometimes refuses a computer's requests for a while. The Dashboard then says so, and prices
come from Yahoo's price history service until live quotes work again.

| Provider | Description |
|---|---|
| `demo` | Offline, deterministic fake data |
| `yahoo` | Yahoo Finance batched quotes only |
| `stooq` | Stooq daily quotes only (slower at scale, fallback) |
| `multi` | Yahoo (primary) + Stooq/Twelve Data cross-validation **(default)** |

Optional API keys (Alpha Vantage, Twelve Data) can be added on the Config page to unlock
additional cross-validation sources within `multi`.

Behind the provider setting, the tracked universe (curated CSVs + Wikipedia/SEC-sourced
catalog, ~1,300+ always-active symbols plus a larger searchable catalog) is partitioned
into hot/warm/cold tiers by cost: hot symbols get a live quote every monitoring cycle,
warm refreshes daily, cold weekly — so screening a large universe doesn't mean hammering
the API on every cycle.

---

## AI analysis (optional)

The core app needs no AI. With the extra installed and a provider set on the **Config** page,
InvestApp adds decision support on top of the rule-based ranking:

```
pip install -e ".[ai]"
```

- **Segment report:** in the Markets Explorer, "Analyse this segment" ranks the best
  candidates of a sector, region, index or asset type (plus what you already hold there) with
  a 5-step rating (Buy … Sell), a horizon, the key risk and a suggested amount.
- **Analysts:** three investor-style analysts for stocks (quality compounder, deep value,
  GARP) and a holdings-based look-through for ETFs; a weekly run keeps views of your holdings
  and watchlist fresh, sent as one half-price Batch API request.
- **Deep dive:** on any asset card, one AI argues for the asset, one against it, and a third
  decides. It shows the highest possible cost and runs only when you confirm.
- **Scorecard:** once a view's horizon has passed, it is scored against its regional benchmark;
  the System page shows hit rate and excess return per source.
- **Portfolio assessment:** a monthly review of the whole portfolio against your profile and
  the market, with scores, rebalancing ideas and proposed position caps.
- **Guardrails:** amounts are computed locally within caps (single stock, sector/theme fund,
  sector, region, and per-region/per-sector overrides). An AI may tighten a cap at once; a
  looser cap waits for your approval, and outer bounds are set by you only.
- **Budget:** a hard monthly cap (default $90), with an estimate before every on-demand run.
- **Privacy:** cloud providers never receive amounts, quantities or cost basis. Prompts are
  built from allow-listed fields only, and portfolio weights (percentages) are shared only if
  you opt in. A local OpenAI-compatible model (e.g. Ollama, LM Studio) skips these limits
  because nothing leaves your machine.

AI views are opinions, not advice: every result shows its date, its missing data and its cost.
Design and plans: [roadmap](docs/roadmap.md).

---

## Use from a phone

Open the dashboard from your phone's browser on the same network
(`http://<computer-ip>:8765`) after setting `INVESTAPP_WEB_HOST=0.0.0.0` (the default
`127.0.0.1` only accepts connections from the computer itself) and a login:

```
INVESTAPP_AUTH_USERNAME=you
INVESTAPP_AUTH_PASSWORD=a-long-unique-password
```

You sign in once per device; the session lasts 30 days and renews while you use the app. After ten
failed attempts an address has to wait five minutes. Scripts can use HTTP Basic with the same
credentials. Changing the password signs every device out.

**Add it to the home screen.** iPhone: Safari, Share, "Add to Home Screen". Android: Chrome menu,
"Install app" (needs HTTPS; over plain HTTP you get a shortcut). There is no offline mode.

---

## Run on an always-on host (Docker)

With the app on a machine that never sleeps, the phone is enough. The
[U3 plan](docs/superpowers/plans/2026-12-22-u3-phone-only-use.md) compares hosts and costs.

```
cp .env.example .env      # set INVESTAPP_AUTH_USERNAME, INVESTAPP_AUTH_PASSWORD and your keys
docker compose up -d --build
```

- The container does not start without a login.
- It listens on `127.0.0.1:8080` of the host only. Put Tailscale Serve or an HTTPS proxy in front;
  do not publish the port directly.
- Data lives in the `investapp-data` volume and survives restarts and rebuilds
  (`docker compose down -v` deletes it).
- Weekly and monthly jobs missed while the host was down run shortly after it starts.
- Keep keys in `.env`. Keys typed on the Config page are stored in the database instead.

---

## Notifications

Configure Telegram and email directly from the **Config** page — no `.env` editing.

**Telegram:** create a bot via @BotFather, paste the token and your chat ID on the Config page, then enable Telegram in your profile's Notifications tab.

**Email:** provide SMTP credentials on the Config page. Gmail works with `smtp.gmail.com`, port `587`, and an [App Password](https://myaccount.google.com/apppasswords).

The Notifications page shows readiness status and lets you send a test message.

---

## Data & backups

Use the **Data** page to:

- **Export** all your data as a `.json` file
- **Import** a backup file from any InvestApp installation
- **Push to GitHub** — automated backup to a private GitHub repo
- **Download a full copy** of the database (see below)
- **Pull from GitHub** — restore from any device's backup

GitHub backup credentials are set on the Config page.

These files hold your profile, watchlist, holdings and alerts, never API keys. Files exported before
2026-12-22 lack the link between watchlist and holdings, so importing one restores the watchlist
without quantities: export again.

**Full database copy.** `investapp backup` writes a compressed copy of everything (AI history, caps
and prices too) to a `backups` folder next to the database, with API keys, tokens and passwords
removed. "Download full copy" on the Data page gives you the same file. The Docker image does this nightly and keeps 7 (`INVESTAPP_DB_BACKUP_KEEP`).

**Restore a full database copy** into the Docker volume:

```
docker compose stop
docker compose run --rm -T investapp sh -c \
  "rm -f /data/investapp.db-wal /data/investapp.db-shm && gunzip -c > /data/investapp.db" < copy.db.gz
docker compose up -d
```

---

## Project layout

```
src/investapp/
  app.py          FastAPI application + APScheduler lifespan
  auth.py         Login page, sessions, cross-site protection
  manage.py       CLI process manager (investapp start/stop/...)
  config.py       Settings loaded from environment / .env
  storage.py      SQLite database layer
  models.py       Pydantic models
  routers/        HTTP route handlers
  services/       Business logic (discovery, monitoring, notifications, FX, ...)
  services/analysis/  Optional AI analysts, look-through, blend, segment reports
  templates/      Single-page dashboard: index.html (shell), one _page_*.html per page,
                  _styles.css, _script.html, _macros.html
  static/         Manifest, icons, fonts, chart library
data/
  investapp.db    SQLite database (created on first run)
  logs/web.log    Server log
```

---

## Developer notes

Install with dev extras for linting and tests:

```
pip install -e ".[dev]"
ruff check src/
pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the full contributor workflow.

---

## License

Copyright (c) 2026 Matteo Brunetti.

InvestApp is free software under the [GNU Affero General Public License, version 3](LICENSE) only
(`AGPL-3.0-only`). It comes with no warranty. In short:

- You may use, change and share it, also at work and for money.
- If you pass it on, changed or not, you pass on its source code under the same licence.
- If you change it and let others use your version over a network, you must offer those users its
  source code.

This summary is not legal advice; the [licence text](LICENSE) is what counts.

**Commercial licence.** To use InvestApp in a product or service without these conditions, you need
a separate licence from the copyright holder. Ask by opening an issue titled "Commercial licence",
and leave confidential details out of it.

**Earlier versions.** Everything published before the change to the AGPL, including v1.0.0, was
released under the MIT License and stays available under it. The change covers later versions only.

Parts from other projects keep their own licences: see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Contributions need the
[contributor agreement](CLA.md).

---

## Scheduler

The scheduler runs inside the web process — there is no separate worker to launch. APScheduler's `BackgroundScheduler` runs the monitoring cycle every 30 minutes (configurable) and the daily digest at 18:00 (configurable) inside the same process.
