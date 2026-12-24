# InvestApp guide

How to set up and run InvestApp in detail. For what it does, start with the [README](../README.md).

- [Windows installer](#windows-installer)
- [Commands](#commands)
- [Update](#update)
- [Configuration](#configuration-no-env-required)
- [Market data](#market-data)
- [The assistant](#the-assistant)
- [AI analysis](#ai-analysis-optional)
- [Use from a phone](#use-from-a-phone)
- [Run on an always-on host](#run-on-an-always-on-host-docker)
- [Notifications](#notifications)
- [Data and backups](#data--backups)
- [Project layout](#project-layout)

## Windows installer

From the first release after 1.0.0, `InvestApp-Setup.exe` on the
[releases page](https://github.com/TheMattHub/InvestApp/releases) installs InvestApp on 64-bit Windows 10 or 11,
without Python, Git or an administrator password. Open it, press Install, and InvestApp opens in your browser.

**Windows will warn you.** The file has no paid signature yet, so Windows may say "Windows protected your PC".
Download it only from the page above, then choose **More info** and **Run anyway**. Where Smart App Control is on,
as on some new Windows 11 computers, Windows may block the file with no way past; use the steps in the
[README](../README.md#install) instead, and don't turn that protection off for InvestApp.

- **Open and stop:** use InvestApp and Stop InvestApp in the Start menu. Closing the browser doesn't stop it, so
  alerts and reminders keep coming while the computer is on. Setup can also start it when you sign in to Windows.
- **Your records** are in `%LOCALAPPDATA%\InvestApp`, apart from the program. "InvestApp records folder" in the
  Start menu opens it. A `.env` file, if you want one, goes there too.
- **Update:** download the new version and open it. It stops InvestApp and saves a copy of your records, without
  keys and passwords, in `data\backups` first.
- **Uninstall** from Windows Settings, Apps. Your records stay unless you say otherwise.
- **Commands** in the next section work as `%LOCALAPPDATA%\Programs\InvestApp\investapp.cmd logs`.

**Moving from a copy installed with Git:** stop it, then copy every file whose name starts with `investapp.db` from its
`data` folder to `%LOCALAPPDATA%\InvestApp\data`, and `.env` if you have one to `%LOCALAPPDATA%\InvestApp`. Do this
after installing and before opening the new one: untick "Open InvestApp" on the last page of setup.

## Commands

Type them in the InvestApp folder as `.venv\Scripts\investapp open` on Windows or
`.venv/bin/investapp open` on macOS and Linux. With the environment activated, `investapp open` is enough.

| Command | Effect |
|---|---|
| `investapp open` | Start the server if needed, then open the browser |
| `investapp start` | Start the server in the background |
| `investapp stop` | Stop it |
| `investapp restart` | Restart |
| `investapp status` | Show PID and URL |
| `investapp logs` | Print the last 40 log lines (`-n 100` for more) |
| `investapp backup` | Write a full copy of the database, without keys or passwords |

The app opens at **http://127.0.0.1:8765** by default. Installed as in the README, logs are written to
`data/logs/web.log`. There is no separate worker: markets are checked every 30 minutes and the daily
digest goes out at 18:00 from the same process, so the computer has to be on. Both times can be changed.

## Update

With the Windows installer, see [above](#windows-installer). For a copy installed with Git:

Your records are in the `data` folder, so copy that first. On Windows:

```
.venv\Scripts\investapp stop
xcopy data ..\investapp-data-copy /E /I
git pull
.venv\Scripts\python -m pip install -e .
.venv\Scripts\investapp open
```

On macOS and Linux, use `.venv/bin/` and `cp -r data ../investapp-data-copy`. Stop the app before you copy:
recent changes can be in the `investapp.db-wal` file next to `investapp.db`, and the two belong together.

**From version 1.0.0**, `git pull` stops with "divergent branches", because the project's history was
replaced. Install InvestApp again in a new folder as in the README, but before the first `open`, stop the old
one and copy `investapp.db` (with `investapp.db-wal` and `investapp.db-shm`, if they are there) from the old
`data` folder to the new one, and `.env` if you have it.

**To go back,** stop the app, put the copied files back in the old version's `data` folder and start that version.

## Configuration (no .env required)

Everything can be configured from the **Settings** page in the dashboard — market provider, Telegram bot token, GitHub backup credentials, and SMTP settings.

A `.env` file is optional. If you create one (copy `.env.example` to `.env`), values there act as defaults that the Settings page can override. Infrastructure settings (port, database path, optional Basic Auth) can only be set via `.env`.

Key `.env` settings:

```
INVESTAPP_WEB_PORT=8765          # change if 8765 is taken
INVESTAPP_DATABASE_PATH=data/investapp.db
INVESTAPP_AUTH_USERNAME=         # leave both blank = no login (local use only)
INVESTAPP_AUTH_PASSWORD=
```

## Market data

The default provider is **multi** — Yahoo Finance (batched) as the primary quote source,
cross-validated against Stooq / Twelve Data. Change it on the Settings page at any time.

Yahoo sometimes refuses a computer's requests for a while. The Dashboard then says so, and prices
come from Yahoo's price history service until live quotes work again.

| Provider | Description |
|---|---|
| `demo` | Offline, deterministic fake data |
| `yahoo` | Yahoo Finance batched quotes only |
| `stooq` | Stooq daily quotes only (slower at scale, fallback) |
| `multi` | Yahoo (primary) + Stooq/Twelve Data cross-validation **(default)** |

Optional API keys (Alpha Vantage, Twelve Data) can be added on the Settings page to unlock
additional cross-validation sources within `multi`.

Behind the provider setting, the tracked universe (curated CSVs + Wikipedia/SEC-sourced
catalog, ~1,300+ always-active symbols plus a larger searchable catalog) is partitioned
into hot/warm/cold tiers by cost: hot symbols get a live quote every monitoring cycle,
warm refreshes daily, cold weekly — so screening a large universe doesn't mean hammering
the API on every cycle.

Beyond the catalog, about 126,000 more shares, ETFs and funds can be found by name, ticker or ISIN. They come with
the app in one file (`data/universes/_listings.csv.gz`) and are priced only when you open, watch or buy one. To make
the file again from its source, run `python scripts/build_listings.py`. `python scripts/check_listing_isins.py` then looks for ETFs with the ISIN of another share class (about 20 minutes).

About 3,900 single bonds traded in Italy, such as BTPs, are found the same way (`scripts/build_bonds.py`, from ESMA's
public register). Enter a bond as your broker does: the nominal value you own, and prices in percent. No free source of
bond prices allows this use, so open the holding, press **Type the price** and copy it from your broker. The day stays next to
the holding and turns amber after 31 days. Interest since the last coupon is not counted. For a bond linked to
inflation, such as a BTP Italia, multiply the price by the index coefficient first. A bond that is not in the list can be
added by hand: type its ISIN as the symbol and choose Bond.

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
above and answers that contradict each other. Type "remind me every month to invest" for a reminder and "remove the reminder to invest" to end it. Both can
reach you by email or Telegram; the check-up message names assets but no amounts.

If you set up an AI under **Settings**, you can also ask it questions about strategies, products and
the markets. Amounts and dates you type are replaced by labels before a cloud AI sees them, web
sources are listed with their dates, and each answer shows what it cost. In browsers with speech
recognition you can speak instead of typing: you check the text before sending it, and a spoken
request always shows the exact asset for you to confirm. Answers are opinions, not financial advice.

**Try an experiment.** Under **Practice**, create a practice portfolio that may trade "only a list of companies".
Search for 4 to 20 companies or have some picked at random, choose 3, 6 or 12 months, and who trades: you, the AI or
both. "Use this list again" starts a second one, for example your picks against the AI's. The page compares the result
with equal parts of the whole list, with a simple rule and with random picks. The AI also writes down how likely each
company is to beat the others, and these forecasts are checked four weeks later.

The AI looks when you ask, or every week or four weeks if you turn that on. The page shows the most a look can cost
before you do. InvestApp must be running, and at the levels that ask first a trade waits one day for your yes. It is
all pretend money. A few months on a few companies prove little, so take a good result as a question, not an answer.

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

## AI analysis (optional)

The core app needs no AI. With the extra installed and a provider set on the **Settings** page,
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
  decides. For a company it also gets the two company checks described below. It shows the highest possible cost and runs only when you confirm.
- **Scorecard:** once a view's horizon has passed, it is scored against its regional benchmark;
  the System page shows hit rate and excess return per source.
- **Portfolio assessment:** a monthly review of the whole portfolio against your profile and
  the market, with scores, rebalancing ideas and proposed position caps.
- **Guardrails:** amounts are computed locally within caps (single stock, sector/theme fund,
  sector, region, and per-region/per-sector overrides). An AI may tighten a cap at once; a
  looser cap waits for your approval, and outer bounds are set by you only.
- **Budget:** a hard monthly cap (default $90), with an estimate before every on-demand run. The price of the
  Claude models you choose is read from Anthropic's price page every day and shown in Settings. A model whose price
  can't be found counts at the highest known price, so the cap still holds.
- **Privacy:** cloud providers never receive amounts, quantities or cost basis. Prompts are
  built from allow-listed fields only, and portfolio weights (percentages) are shared only if
  you opt in. A local OpenAI-compatible model (e.g. Ollama, LM Studio) skips these limits
  because nothing leaves your machine.

AI views are opinions, not advice: every result shows its date, its missing data and its cost.

### Company checks (no AI needed)

Open the price chart or the deep dive of a company. Below it are two checks, worked out on your computer from the
yearly statements that Yahoo publishes:

- **Are the profits solid?** Whether profits arrive as cash, whether unpaid bills or unsold stock grow faster than
  sales, and whether new shares or pay in shares water down each share.
- **How much growth is in the price?** How fast the cash left after investments (and after pay in shares) has to grow
  for ten years for a buyer at today's price to earn 8% a year, next to how fast sales have grown. The same is shown
  for 7% and 9%, because the answer depends a lot on it.

They are reasons to read further, not advice. Know their limits:

- Banks, insurers, other finance companies and property companies are left out, and the app says so. For utilities,
  only the first check is made.
- The second check needs at least three years of cash figures and cash left over in a usual year. Companies that
  invest everything they earn, such as Amazon in some years, get no figure.
- It starts from a usual year. For a company that has changed a lot, or whose profits follow oil prices, for example,
  that year may be a poor guide.
- Outside the US, most rent is not part of the cash figure, so the growth needed is understated for shops, airlines
  and others that rent a lot. The app points this out when rent commitments are large.
Design and plans: [roadmap](roadmap.md).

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

## Run on an always-on host (Docker)

With the app on a machine that never sleeps, the phone is enough. The
[U3 plan](superpowers/plans/2026-12-22-u3-phone-only-use.md) compares hosts and costs.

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
- Keep keys in `.env`. Keys typed on the Settings page are stored in the database instead.

## Notifications

Configure Telegram and email directly from the **Settings** page — no `.env` editing.

**Telegram:** create a bot via @BotFather, paste the token and your chat ID on the Settings page, then enable Telegram in your profile's Notifications tab.

**Email:** provide SMTP credentials on the Settings page. Gmail works with `smtp.gmail.com`, port `587`, and an [App Password](https://myaccount.google.com/apppasswords).

The Notifications page shows readiness status and lets you send a test message.

## Data & backups

Use the **Data** page to:

- **Export** all your data as a `.json` file
- **Import** a backup file from any InvestApp installation
- **Push to GitHub** — automated backup to a private GitHub repo
- **Download a full copy** of the database (see below)
- **Pull from GitHub** — restore from any device's backup

GitHub backup credentials are set on the Settings page.

These files hold your profile, watchlist, holdings, trades, bond prices you typed and alerts, never API keys. After an
import, current prices are fetched in the background. Files exported before
2026-12-22 lack the link between watchlist and holdings, so importing one restores the watchlist
without quantities: export again.

**Full database copy.** `investapp backup` writes a compressed copy of everything (AI history, caps
and prices too) to a `backups` folder next to the database, with API keys, tokens and passwords
removed. "Download full copy" on the Data page gives you the same file. The Docker image does this nightly and keeps 7 (`INVESTAPP_DB_BACKUP_KEEP`).

**Restore a full database copy** on your own computer: stop the app, delete `investapp.db`,
`investapp.db-wal` and `investapp.db-shm` in the `data` folder, unpack the copy there as `investapp.db`, and
start the app. On Windows, 7-Zip opens `.gz` files, or type this in the InvestApp folder:

```
.venv\Scripts\python -c "import gzip,shutil; shutil.copyfileobj(gzip.open(r'C:\path\to\copy.db.gz'), open(r'data\investapp.db','wb'))"
```

Keys and passwords are not in the copy: enter them again under Settings.

Into the Docker volume:

```
docker compose stop
docker compose run --rm -T investapp sh -c \
  "rm -f /data/investapp.db-wal /data/investapp.db-shm && gunzip -c > /data/investapp.db" < copy.db.gz
docker compose up -d
```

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
