# InvestApp

[![CI](https://github.com/TheMattHub/InvestApp/actions/workflows/ci.yml/badge.svg)](https://github.com/TheMattHub/InvestApp/actions/workflows/ci.yml)
[![Licence: AGPL-3.0](https://img.shields.io/badge/licence-AGPL--3.0-14523e)](LICENSE)

**An investment tracker that runs on your own computer.** Record what you own, see how it is really
doing next to a world index, look inside your ETFs, and find what fits your plan, with the reasons shown.

No account and no subscription. Your records stay in a file on your computer. AI is optional, and your
amounts are never sent to a cloud AI.

![Dashboard: portfolio value over a year, return since purchase, and the assets that fit the profile best](docs/screenshots/dashboard.png)

*All screenshots show invented holdings.*

[Install](#install) · [What it does](#what-it-does) · [What is not proven yet](#what-is-not-proven-yet) · [Guide](docs/guide.md) · [Roadmap](docs/roadmap.md)

## Is it for you?

It may suit you if you hold ETFs, shares, bonds or funds, perhaps at more than one broker and in more than
one currency, and want one private place to follow them. It was made with investors in Europe in mind: UCITS
ETFs, ISINs, euro as the starting currency, and a mark on US ETFs that brokers may not sell to private investors there.

It is not for you if you want live intraday trading, tax reports, or an app that updates itself from your bank.
There is no bank or broker connection: you type, paste or import what you own.

## What it does

### Shows how you are really doing

Your return counts every buy, sale, dividend and fee on its own day. Next to it is what the same money would
be worth in a world index ETF, even when the index wins. Foreign holdings are converted at the exchange
rate of the day you bought them.

![Portfolio, Returns tab: return per year next to a world index, with the list of trades and dividends](docs/screenshots/portfolio-returns.png)

### Helps you decide where new money goes

Set a savings goal and see whether you are on track, in average and in weak markets. Enter this month's amount
and it is split towards the parts of your plan that are below target, without selling anything.

![Portfolio, Plan tab: progress towards a house deposit and a split of this month's 500 euros](docs/screenshots/portfolio-plan.png)

### Understands plain requests

Type "I bought 12 VWCE yesterday at 168", "watch Enel" or "less risk". By default you see what would change
before you confirm, and you can undo it. This works by fixed rules, without any AI. You can also import a
pasted list, a broker's CSV file, or a screenshot, which your browser reads on your own device.

![Assistant: a typed purchase, and the change it would make to the records](docs/screenshots/assistant.png)

### Ranks the market for your profile, and says why

Search finds over 100,000 shares, ETFs and funds by name, ticker or ISIN, on each exchange they trade on, and
Yahoo's own search helps with the rest. About 3,900 single bonds traded in Italy, such as BTPs, are found by name or
ISIN, with coupon and maturity. No free source of their prices allows this use, so you type the price from your broker
and the app shows how old it is.

About 1,300 stocks, ETFs, bonds and funds are scored against your answers on risk, horizon, regions and
sectors. The score follows visible rules, and each result lists its reasons. A high score means "fits your
answers", not "will go up".

![Markets: search, filters and a ranked list with prices and match scores](docs/screenshots/markets.png)

### And also

- **Inside your ETFs:** each company's weight across all your ETFs and shares, and how much the ETFs overlap.
- **Company checks:** whether a company's profits arrive as cash, and how much growth its price already assumes. Plain sums, no AI.
- **Practice portfolios:** try a strategy with pretend money at real prices and compare it with a world index. Run an **experiment** on a list of
  companies you choose: you, the AI or both trade it for some months, against a simple rule and against holding them all.
- **Alerts and reminders** by email or Telegram.
- **Works on a phone** through the browser, light or dark.

![Three phone screens: dashboard, assistant and portfolio in dark colours](docs/screenshots/phone.png)

## Optional AI

Everything above works without AI. With your own Anthropic key, or a model running on your computer, you can
also ask questions in plain language, get a case for and against an asset, and have the portfolio reviewed.

- A monthly spending cap you set, and a cost estimate before analyses you start.
- Cloud AI never receives your amounts, share counts or purchase prices. Percentages are shared only if you allow it.
- A scorecard compares past AI views with what happened, so you can judge them.

You can connect another assistant that supports MCP, such as Claude Code. That is off by default; read
[what it can see](docs/guide.md#the-assistant) first.

## Install

**On Windows,** the next release will come with an installer: one file to download and double-click, with
nothing else to install. [How it works](docs/guide.md#windows-installer). Until then, use the steps below.

You need [Python](https://www.python.org/downloads/) 3.11 or later and [Git](https://git-scm.com/downloads).

```
git clone https://github.com/TheMattHub/InvestApp.git
cd InvestApp
```

On Windows:

```
py -m venv .venv
.venv\Scripts\python -m pip install -e .
.venv\Scripts\investapp open
```

On macOS and Linux:

```
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/investapp open
```

Your browser opens **http://127.0.0.1:8765** with a few questions about you. The first start can take a minute.
`investapp stop`, typed the same way, stops the app. For the AI features, install `".[ai]"` instead of `.`

Already using InvestApp? See [Update](docs/guide.md#update).

To run it on a server, or use it from your phone, see the guide:
[Docker](docs/guide.md#run-on-an-always-on-host-docker), [phone](docs/guide.md#use-from-a-phone).
Set a login first; do not put it on the open internet.

## Where your data goes

Your profile, trades and settings are stored in `data/investapp.db` on the computer that runs InvestApp. The
app has no analytics and sends nothing to its author. It does contact:

- Market data and news sources, mainly Yahoo Finance, with the tickers or ISINs it needs data for.
  They can see those and your internet address, not how much you own.
- Only if you set them up: Telegram, your email provider, a private GitHub repository for backups, and an AI provider.

## What is not proven yet

InvestApp is young and made by one person. Before you rely on it:

- **AI features** have been tested with scripted replies. With a real AI provider, only the connection test has been run. Whether its forecasts or trades are any good is unknown; the experiments are there to find out.
- **Imports** have been tested with made-up files and screenshots, not yet with real exports from brokers. Check every line.
- **The Windows installer** has been tried on test machines, not yet on a home computer. It is unsigned, so Windows warns before opening it.
- **Phones:** checked in a desktop browser at phone size, not yet in Safari or on a real phone.
- **Automatic trading** uses pretend money only. No broker is connected.
- **Prices** come from free, unofficial sources that may be late, wrong or refuse requests. The app says so when Yahoo refuses.

If something is wrong, please [open an issue](https://github.com/TheMattHub/InvestApp/issues), without your real
holdings or keys in it.

> **Not financial advice.** InvestApp is a personal research tool, not a licensed adviser. Scores and AI views
> are opinions made by rules and models, and say nothing certain about future results. Decisions are yours.

## Contributing

Bug reports and ideas are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the setup, and
[docs/architecture.md](docs/architecture.md) for how it is built (Python, FastAPI, SQLite).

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
