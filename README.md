# InvestApp

[![CI](https://github.com/TheMattHub/InvestApp/actions/workflows/ci.yml/badge.svg)](https://github.com/TheMattHub/InvestApp/actions/workflows/ci.yml)

A personal finance monitoring and recommendation tool. It learns your profile, screens a live market universe against it, tracks top movers, and delivers daily digests or instant alerts by email or Telegram.

> **Status:** pre-release (`0.x`). Actively used and functional, but the API and data
> model may still change between minor versions. See [LICENSE](LICENSE) (MIT).
>
> **Disclaimer:** InvestApp is a personal research and monitoring tool, not a licensed
> financial advisor. Match scores, rankings, and "recommendations" are the output of a
> transparent, rule-based heuristic — not investment advice, and not a guarantee of
> future performance. All market data may be delayed, incomplete, or wrong. You are
> solely responsible for your own investment decisions; do your own research and
> consult a qualified professional before acting on anything this app surfaces.

---

## Screenshots

![Dashboard — top picks, quick actions, allocation plan, and recent alerts](docs/screenshots/dashboard.png)

| Markets Explorer | Price chart | Portfolio |
| --- | --- | --- |
| ![Markets Explorer — search, filter, and rank a live universe of stocks, ETFs, bonds, and funds](docs/screenshots/markets-explorer.png) | ![Price chart with selectable horizons and a reference line at the last price](docs/screenshots/price-chart.png) | ![Portfolio — holdings with live value, cost basis, and unrealized P&L](docs/screenshots/portfolio.png) |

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
  unrealized P&L; or build **virtual portfolios** and run historical **what-if
  simulations** against real price history.
- **Investment strategy guidance**, not just a ranked list — lump-sum vs. PAC
  (cost-averaging) vs. hybrid vs. wait, based on trend position, volatility, and your
  available funding.
- **Notifications** by email or Telegram: daily digests, instant alerts, and monitoring
  spotlights.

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
INVESTAPP_AUTH_USERNAME=         # leave blank = no password (local dev)
INVESTAPP_AUTH_PASSWORD=
```

---

## Market data

The default provider is **multi** — Yahoo Finance (batched) as the primary quote source,
cross-validated against Stooq / Twelve Data. Change it on the Config page at any time.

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
- **Pull from GitHub** — restore from any device's backup

GitHub backup credentials are set on the Config page.

---

## Project layout

```
src/investapp/
  app.py          FastAPI application + APScheduler lifespan
  manage.py       CLI process manager (investapp start/stop/...)
  config.py       Settings loaded from environment / .env
  storage.py      SQLite database layer
  models.py       Pydantic models
  routers/        HTTP route handlers
  services/       Business logic (discovery, monitoring, notifications, ...)
  templates/      Single-page dashboard (index.html)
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

MIT — see [LICENSE](LICENSE).

The scheduler runs inside the web process — there is no separate worker to launch. APScheduler's `BackgroundScheduler` runs the monitoring cycle every 30 minutes (configurable) and the daily digest at 18:00 (configurable) inside the same process.
