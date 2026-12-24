# DEVLOG

## Current status

- On `main`: Phases A, B and B2 (Batch API, ETF AI thesis, label caps, entry-date FX, phone layout) and the scorecard (Phase C, item 6). Yahoo refusals are shown, with a price fallback. The part of U3 that needs no host is built (login, home-screen install, Docker, backups), and so is the deep dive (Phase C, item 5); 1453 tests. Every page has the redesigned look, and the Assistant page covers setup, typed changes, import from a list or CSV, conversation with an AI and voice (see the log).
- Next: upkeep, including a first deep dive against a real AI provider; U3 hosting once the owner picks a host (on hold: no deployment yet, 2026-12-22). See `docs/roadmap.md`.
- Waiting on the owner: the host for U3.

- Automated trading on simulated money is built (tier 3, first version). Real money and a broker wait on the owner.

## Bug register

IDs are stable. Prefixes: `A` = Phase A review findings, `B` = Phase B plan findings,
`C` = coordinator (browser pass), `P<n>` = Phase B task agents, `R` = wave-end review.
A/B findings are recorded as rulings in the plan's Amendments section.

| ID | Status | Summary |
|---|---|---|
| P7-1 | fixed (be6a8bb) | Persona cache key ignored the symbol; identical filings shared a cache entry |
| C1 | fixed (d76a9c0..69bfb63) | Portfolio "Price coverage" KPI shows a count with a % sign |
| C2 | fixed (d76a9c0..69bfb63) | Server-rendered cards never get AI views (ui.py skips attach_ai_views) |
| C3 | fixed (d76a9c0..69bfb63) | Segment estimate offers "~$0.00" when AI is not configured; error only after Run |
| C4 | merged into U1-1 | At 360 px Markets (filter bar) and Portfolio scroll horizontally |
| U3-1 | fixed | JSON export left out `entry_id`: importing a backup dropped every holding |
| U3-2 | fixed | JSON import could attach virtual holdings to the wrong portfolio when one of the same name existed |
| U3-3 | fixed | Docker image lacked `data/universes` and `scripts`: empty universe, catalog jobs failed |
| U3-4 | fixed | Failed Telegram sends stored the bot token in `notification_deliveries.error_message` |
| U3-5 | fixed | A password with non-ASCII characters never matched; one of username/password alone silently disabled the login |
| U3-6 | fixed | Other websites could post to the app with the browser's saved login |
| U3-7 | fixed | In Docker, a made-up `X-Forwarded-For` address per attempt got around the sign-in limit; only the host's proxy is trusted now |
| R2-7 | fixed | `fetch_historical_prices` swallows network errors as `[]`, so the entry-FX backfill treats an outage as no data (no cooldown; bounded by 50/run) |
| U2-3 | fixed | 641–960 px icon rail still unlabelled |
| D3-1 | fixed | Label validation scans up to 2000 LIKE rows; repo exact-tag filter would be cleaner |
| D4-1 | fixed | Other `fetch_historical_prices` callers label daily bars by UTC date (one day early for some markets) |
| Y-1 | fixed | A Yahoo refusal (login token 401/403/429) left quotes and fundamentals silently empty; now shown in the app, and prices fall back to the chart endpoint |
| Y-2 | fixed | Refused or unreachable quotes counted as verification failures, so three in a row hid real catalog assets as `dead` |
| Y-3 | fixed | Chart quotes compared the price with the close before the 5-day window, so "daily" change was a 5-day change |
| Y-4 | fixed | Yahoo may answer `USDEUR=X` as `EUR=X`; the rate was dropped |
| R2-1 | fixed (b132bbd) | Removed label override reappears after the generic cap changes (sizing can exceed the cap) |
| R2-2 | fixed (b132bbd) | Expired batch releases its reservation with zero usage although billed |
| R2-3 | fixed (b132bbd) | Entry-FX backfill breaks on one no-data holding (starves the rest); empty data sets the FX cooldown |
| R2-4 | fixed (b132bbd) | ETF thesis re-asked weekly with unchanged inputs (7-day re-insert) |
| R2-5 | fixed (b132bbd) | Paid batch replies lost if writing rows fails after close; log batch_id |
| R2-6 | fixed (b132bbd) | Folded cards stuck closed after widening from phone to desktop |
| U1-1 | fixed (b6b8225) | Grid columns `1fr` = `minmax(auto,1fr)` stretch on wide items: markets 506, data 467, news 416, segment report 620 px at 360 |
| U1-2 | fixed (b6b8225) | Profile `.grid-2-narrow` inline `1fr 300px` beats the media query (618 px) |
| U1-3 | fixed (b6b8225) | Markets filter bar 1004 px tall on a phone, sticky; covers the screen until scroll >240 |
| U1-4 | fixed (b6b8225) | Markets page 48k px (294 board rows in DOM); first row at y=1297 |
| U1-5 | fixed (b6b8225) | Touch targets <40 px (`.btn` 29-31, chart/horizon buttons 28-29, checkbox 13, inputs 19) |
| U1-6 | fixed (b6b8225) | Text <12 px (`.pill`, `.ring-text`, `.section-title`) |
| U1-7 | fixed (b6b8225) | Sidebar is a 60 px unlabelled icon rail at <=960 px (18% of width at 360) |
| U1-8 | fixed (b6b8225) | Portfolio KPI cards 4 px past the edge at 360 (same root as U1-1) |
| U1-9 | fixed (b6b8225) | Modals are centred boxes, not full-screen sheets; close button 21x32 |
| U1-10 | fixed (b6b8225) | Progress blocks shift content 24-40 px when shown; toast can cover last row |
| R1 | fixed (d76a9c0..69bfb63) | Segment report never suggests buys for assets not held (catalog has no prices) |
| R2 | fixed (d76a9c0..69bfb63) | Blend/look-through dedupe on any historical key: stale views, A→B→A wrong |
| R3 | fixed (d76a9c0..69bfb63) | Assessment targets and amounts use different bases (holdings vs holdings + deployable) |
| R4 | fixed (d76a9c0..69bfb63) | Estimate raises 500 on an unpriced model name |
| R5 | fixed (d76a9c0..69bfb63) | Raw counts in the market context can trip the privacy backstop |
| R6–R8 | fixed (d76a9c0..69bfb63) | Dead B8 loop; listed duplications; privacy set rebuilt on every call |
| R9 | fixed (d76a9c0..69bfb63) | Weekly/monthly jobs don't set the shared job outcome or progress |
| R10 | fixed (coordinator) | DEVLOG out of date; CLAUDE.md fixes are in the fix round |

## Log

### 2026-12-24 (ISINs in the wide list)

- `RBOT.MI` carried the ISIN of the fund's distributing class, so someone in Italy still saw `RBOT.L` in the ranking. iShares gives `IE00BYZK4552` for RBOT and `IE00BYWZ0333` for RBOD.
- The wide list's source mixes up more funds: the tickers of all 4,991 ISINs of European ETFs were looked up at OpenFIGI. 180 listings had another share class's ISIN (paying out or not, hedged or not), or the one of a fund since merged into another; 165 have the right one now. The new ISINs come from the list itself, ESMA's FIRDS register and, for one, the app's own list.
- 15 listings have no ISIN any more: theirs belongs to another share class, and the right one was not found.
- Checked against iShares' product data for its funds, and against the fund name Yahoo shows for each ticker. The issuers of the others (Amundi, UBS, Invesco, Vanguard and more) were not asked one by one. Where a fund was merged or renamed, it has its present name.
- The four tickers whose ISIN differed from the app's own lists now agree with them. `RBOT.MI`, `AGGH.MI` and `CHIN.MI` are now known as the Milan listings of funds in the ranking.
- The corrections are in `scripts/listing_isin_fixes.csv` and are applied at each build, as long as the source still has the same wrong ISIN. `scripts/check_listing_isins.py` finds new ones.
- Left alone: about 710 listings whose ticker OpenFIGI doesn't know under any ISIN of the list, mostly closed funds. `USSRE.SW`, `CYEA.PA`, `XPLA.L` and `XPLA.SW` look wrong but could not be settled. ETFs outside Europe, and shares, were not checked.

### 2026-12-24 (company checks)

- Two checks on a company, without AI: whether its profits are solid, and how much growth its price assumes. Shown under
  the price chart and in the deep dive window; the deep dive and the Assistant get them as percentages.
- The figures come from Yahoo's statements without the login token it sometimes refuses. They are fetched when someone looks at a
  company, kept for a week in a table of their own, and not added to the fundamentals snapshot: that would have
  changed every analyst's prompt and made each cached view be paid for again. The three analysts don't get the checks yet.
- Market value is price times shares. Yahoo's own ratios at the last quarter's end are the cross-check: far apart means that one listed
  unit is not one share (TSMC in New York is five), and then those ratios are used. With nothing to compare, there is no figure.
- Ruling: 8% a year wanted, ten years, then 2.5%. The same for every company, with 7% and 9% shown beside it. A rate per
  company would look more exact than it is.
- Ruling: one odd year is not enough for "Profits look weak" (Coca-Cola's tax deposit), and share pay or new shares alone
  never are, since they say nothing about the profits.
- Ruling: Enel came out at 20% growth a year, because networks swallow its cash. Utilities therefore get no growth figure.
- Tried on about 50 real companies, Tesla, Ferrari, Leonardo, Enel, Stellantis and several banks included. ASML showed that Yahoo leaves the operating
  cash empty for some; it is now worked out from the lines around it. No paid AI run was made.
- Fixed: a deep dive on a single bond was announced as one on a fund and would have been paid for. It is now refused, with the reason.
- The demo invents statements in proportion to its invented prices. Banks get a bank's, also those opened from the wide list.

### 2026-12-24 (funds ranked on the exchange at home)

- The built-in lists hold most European funds in London or Germany. Someone in Italy saw the same fund up to three times, often in dollars or pence, and never in Milan. The ranking now shows each fund once, on the exchange of the person's country, when it is listed there. A fund already followed on another exchange stays there. Shares stay where they mainly trade.
- The swap happens in `recompute_active_universe()`, so the ranking, the idea for new money and the regular price updates all use the same listing. The other listings can still be found by search.
- Checked with real prices for Italy, Germany, the United Kingdom and France: every home listing had a price, within 2% of the other listing's after exchange rates, apart from one silver product (2.5%).

### 2026-12-24 (faults found by using the app as a new investor in Italy)

Every page was gone through with invented data. The faults were mostly silent: something was not saved, not fetched or not said. Larger ideas are in the roadmap.

- **Profile.** The base currency was free text, so "euro" left every holding out of the totals; now it is a list, and words are turned into codes. A wrong value on a hidden tab made Save do nothing; the tab now opens. A value the app refuses gave a server error; now the page says which one, and the old profile stays. `;` separates things to leave out, as a comma does.
- **Finding assets.** "credem" found only bonds and "eni spa" nothing useful. An ISIN typed to the Assistant did not offer the listing in Milan; it now comes first. A ticker typed by hand without its exchange ("ENEL") was stored and never got a price; it is now read as the listing at home, or the page says that no list knows it.
- **Assistant.** Typos, greetings, "open settings", dividends, price alerts, amounts of money and "leave out weapons and gambling" all ended in "I didn't understand". Typos become a question; what it can't do is explained. A London price without a currency is asked about: pence or pounds.
- **Purchase prices that can't be right.** 290 pence recorded as 290 pounds turned a whole portfolio's return into nonsense without a word. The check-up now compares each purchase with the closes of those days. The same finding covers a bond recorded as 99.5 money before the app knew single bonds; nothing is converted by itself.
- **Backup.** The JSON file left out bond prices typed by hand, and after an import everything stood at its purchase price until the next market check. Listings, prices and exchange rates are now fetched right after.
- **Charts and news.** "1D" was empty when the exchange had been closed for a day; it shows the last session. A refused news request was shown as "No recent news" for 4 hours; it now says that Yahoo did not answer, and is tried again after 5 minutes.
- **US mutual funds** are marked as not sold in the EU, as US ETFs already were.
- **Tickers with no prices.** `APAM.BR` to `APAM.AS`, `DSM.AS` to `DSFIR.AS`, `ROG.SW` to `ROP.SW`, `INTERPUMP.MI` to `IP.MI`, `BK.US` to `BNY.US`. Removed as second or dead lines: `MT.AS.PA`, `AIR.PA.DE`, `CSGN.SW`, `US.MI`.
- Updating a database from 23 December lost nothing. No AI call was made: the paid steps were checked up to the estimate only.

### 2026-12-24 (ISINs and old tickers)

- Nine US funds in `etfs_us.csv` had another fund's ISIN or one that belongs to nobody: `EFA`, `AGG`, `LQD`, `IEI`, `TIP`, `ICLN`, `VEA`, `BND` and `XLI`. Corrected, and every US ISIN in the file looked up on Yahoo, where each now gives the right fund. A test refuses invalid ISINs and one ISIN on two funds. `TTE.PA` carried the ISIN of Eurofins; corrected too.
- 19 tickers had no Yahoo prices. 11 were replaced by a listing of the same fund, or of its successor, that has a year of prices: `WAT.DE` to `IQQQ.DE`, `IUSI.L` to `SUAS.L`, `IUSQ.L` to `IUQA.L`, `IUSM.L` to `IUMO.L`, `EIMD.L` to `CEBL.DE`, `LCWD.L` to `MWRE.DE`, `LYFAS.PA` to `SP5C.PA`, `VHYD.AS` to `VHYL.AS`, `SADV.L` to `ZPRW.DE`, `IEGA.L` to `SEGA.L`, `IEAG.L` to `IEAG.AS`. `XBTP.MI` became `BTP10.MI`, the nearest fund, and `SPLG` is now `SPYM`.
- Removed because the same fund or index is already there under another ticker: `SX5E.L`, `CS51.DE`, `SUNL.L`, `EMD.L`, `UEQT.DE`, `IBGZ.L`, and the second `IEAG.L`. An owned or watched asset stays, as before.
- `XEMC.DE` is the Xtrackers Emerging Markets Equity Enhanced Active fund (`IE000DNSAS54`, 0.30%), not the swap fund. It used to follow the Climate Transition index.
- Fees of the replacements come from iShares, Amundi, State Street and DWS; `BTP10.MI` was checked on justETF only.

### 2026-12-24 (single bonds, with typed prices)

- 3,877 bonds traded by private investors in Italy (MOT, ExtraMOT, EuroTLX) can be found by name or ISIN, with coupon and maturity, and be watched, owned, sold and imported. Source: ESMA's FIRDS files.
- Ruling: of about 13,900 debt instruments on those markets, only plain bonds, convertibles, medium-term notes and municipal bonds are kept. The rest are certificates, credit-linked notes and securitisations; many are quoted per piece, so a percentage would give a wrong value.
- Ruling: prices are typed. Borsa Italiana's terms forbid automatic downloads, Euronext keeps crawlers off its product pages, and no other free source was found. The day of each price is shown, in amber after 31 days, and the check-up says so.
- Ruling: prices are stored per 1 of nominal, so values, limits and returns needed no change.
- Not counted: interest since the last coupon. For a bond linked to inflation the person multiplies the price by the index coefficient; the dialog says so.
- Repayment at maturity is not booked by itself: the check-up asks the person to record it as a sale.

### 2026-12-24 (a much wider list, ISINs and exchanges)

- The owner could not find some companies, could search ETFs only by name, and got no deep dive for Tesla.
- Tesla: the app asked Yahoo for the figures and news of `TSLA.US`, which Yahoo doesn't know. No US asset of the
  built-in lists ever had company figures. Fixed, and tested against Yahoo.
- Yahoo also refuses the token its key figures need, on and off. The published statements come without it, so the key
  figures are worked out from them when nothing better is stored. Checked for Tesla, Credito Emiliano, Intesa, Toyota and BAT.
- Source of the wide list: FinanceDatabase (MIT). Of 25 random listings per exchange, 22 to 25 had a Yahoo price in
  Milan, Xetra, Paris, London, New York, Nasdaq and Tokyo. Funds of Madrid and Vienna had none, so they are left out;
  of the Frankfurt funds about half had one.
- Ruling: the wide list stays out of `asset_catalog`. That table is loaded whole in many places, and its unchecked rows
  are priced one by one.
- Its ISINs mix up share classes of a few funds (3 of the 14 that differed from ours were wrong), so ours win.
- Not solved: single bonds. No free source of their prices whose terms allow this use has been found yet.

### 2026-12-24 (ETF fees)

- Found in the home trial: the Assistant gave the fee of Vanguard's FTSE All-World ETF as 0.22%. It came from the built-in lists; Vanguard charges 0.14% since 28 July 2026.
- Checked the fees of all ETFs in `etfs_ucits.csv`, `etfs_us.csv` and `bonds.csv`. Read from the issuer: iShares (Europe and US, product data of 23 December 2026), Vanguard Europe (cost document of 8 October 2026), Vanguard's February 2026 cuts, Schwab, State Street, Invesco, Xtrackers, HSBC, WisdomTree, JPMorgan, PIMCO, KraneShares and Amundi.
- Checked on Yahoo only: the other Vanguard US funds, `TRET.L`, Global X, ARK, ProShares, First Trust, VanEck US, JPMorgan US and the remaining small US issuers. For US funds Yahoo agreed with BlackRock, State Street and Schwab on every fund compared. For European funds it was often out of date, so it is not a source for those. `AIAI.L` was checked on justETF only.
- Not settled: `DBA`, `DBC`, `BKLN`, `SPHQ` and `TAN` (Invesco's total expense ratio differs from Yahoo's net figure) and `USO`; their fees were left alone. `XEMC.DE` still has another fund's ISIN, so its fee is unknown. Tickers without Yahoo data keep the fee they had.
- `GOVI.L`: PIMCO's 0.19% includes a waiver that halves on 1 January 2027, so the fee should then be 0.24%.
- Eight bond entries had another fund's name (`IBGM.L`, `IBGL.L`, `XBLC.L`, `SUAG.L`, `HYLD.L`, `IGLH.L`, `EMBE.L`, `CSH2.L`). As with E-1, the ticker was kept and the name corrected. `TIPS` was removed: it is a small company, and the iShares fund is `TIP.US`.
- `AGGH.L` had no prices because that fund, which is hedged to euros, is not listed in London. It is now `AGGH.MI`. Added `VAGF.DE` (Vanguard, hedged to euros, reinvesting, 0.08%) and `VWRL.AS` (the All-World ETF in euros).
- 14 London listings had the fund's currency instead of the listing's. They trade in pounds.
- An installed app only took over changed lists with the Saturday catalog build. Now it does at the next start, and hides entries that left the lists unless they are owned or watched.

### 2026-12-24 (the Assistant knows what the app did)

- Found in the owner's first real AI conversation: a reminder set by typing was denied by the AI, which also described the
  app's question wrongly and could not remove the reminder. The AI never saw anything that typed rules or buttons did.
- What the app does without the AI now goes in front of the person's next message to it (`Chat.note`): requests handled by
  rules, and changes confirmed, cancelled or undone. No extra AI call, and the history still only grows. Typed amounts and
  dates become labels as in any message; of a list of changes only the title goes, and of the check-up only that it was shown.
- The AI reads the question the app is really asking, and sees the reminders in `get_situation`.
- "Remove the reminder to invest", "stop reminding me to invest" and "remove all my reminders" work, with or without an AI.
  With several that fit, the app asks which one.
- Ruling: reminders are changes like others, in the list with Undo. Setting one still happens at once at every level;
  removing one asks at levels 1 and 2. "Undo" right after setting a reminder used to take back an older change instead.
- Fixed on the way: a local model's answers could show labels such as [N1] instead of the figure.
- Tested with a scripted AI only.

### 2026-12-24 (Claude 5.6 and automatic prices)
- The price of each Claude model is read daily from Anthropic's price page and after saving Settings. The API that lists
  models has no prices. Settings shows the price of the chosen models and suggests current model names.
- Ruling: a price is used only when it looks right. A known model may move at most 3x from the built-in price; a model with
  no believable price counts at the highest known one. A page that can't be read keeps the last prices.
- Fixed: Sonnet 5.6 and Opus 5.6 were counted at Opus 5.5 prices. Cache reads on the 5.5 models were counted at twice
  their price. The highest known price was below that of Opus 4.8 and Opus 5, which can answer a refused request.
  Haiku 5.5 costs five times more above 100,000 tokens. Models that declined before another one answered were not counted.
- Reply limits raised, because thinking counts towards them: analysts 600 to 1,600, ETF thesis 300 to 1,400, portfolio
  review 1,500 to 5,000. Estimates shown before a run rise with them; the real cost does not have to. A cut-off thesis is dropped.
- Claude 5.6 can end a function call with `schema_enforcement_failed`: the Assistant asks once more, and never runs it.
- Ruling (owner): Sonnet 5.6 and Opus 5.6 are the default models, at the same prices as 5.5. Models already saved in Settings
  or named in `.env` stay as they are. Opus 5.6 needs an Anthropic account that allows 30-day data retention, as standard ones do.
- Checked against the live price page. The owner's connection test on Sonnet 5.6 worked; no other paid call has been made.

### 2026-12-24 (the demo runs the real app)

- The owner tried the online demo: nice to look at, but it doesn't convince when settings change nothing. And the
  downloaded folder looked like something to install.
- Overturned: the ruling of 23 December against running the app in the browser. Tried out, it starts in about 10 seconds
  for about 12 MB, and the first page doesn't have to wait for it: recorded answers fill the gap. Background threads are no obstacle: their
  work is done right after each answer.
- This also removed the second copy of the app's rules (search, charts, practice trades) from `demo.js`, and the recorded
  Assistant answers.
- Ruling: Pyodide (MPL 2.0) is downloaded unchanged at build time with a fixed hash, not kept in the repository. Its licence
  covers its own files only, so commercial licences for InvestApp stay possible.
- Ruling: the app's page is written into a frame. A reload inside it, which the app does after some changes, then keeps the running app.
- Limits: checked in Chromium only, at desktop and phone size. Not tried in Safari, in Firefox or on a real phone, where memory could be tight.

### 2026-12-24 (the wide list in the demo)

- The Markets page says that search finds over 100,000 assets, so the demo's search has to. The list (2.3 MB) is loaded after
  the app has started and takes a few seconds; until then the search knows the built-in lists. Whatever is opened gets an invented price.
  Single bonds are in it too, with prices typed by hand as in the app.

### 2026-12-23 (Windows installer)

- `InvestApp-Setup.exe`: one download, no Python, Git or administrator password. Built and tried on Windows at each pull request (install, two quick double-clicks, a purchase, an update over the running app, uninstall, install again), and attached to a release when it is published.
- Ruling: python.org's embeddable Python plus the plain source, not a single frozen file. The app already starts itself through `sys.executable`, the source goes along as the AGPL asks, and virus scanners distrust programs that unpack themselves.
- Ruling: records are in `%LOCALAPPDATA%\InvestApp`, apart from the program, so an update can replace the program's folder as a whole and uninstalling keeps them. Copies installed with Git keep using their own `data` folder.
- Not signed. Windows warns before opening it, and Smart App Control may block it. Options are in the roadmap.
- Packages are not pinned: each build takes the newest ones the project allows, and is released only if the check passes. `PACKAGES.txt` in the program's folder lists what went in; a GPL or AGPL package stops the build.

### 2026-12-23 (online demo)
- `scripts/build_demo.py` records the real app on an invented person and market, and writes plain files any website can host. See `docs/demo.md`.
- Ruling: recorded answers rather than the app running in the browser (Pyodide). That would accept any request, but needs a
  download of 10 MB or more before the first page, and the app's background threads don't work there.
- Ruling: one Assistant change at a time, because each is recorded from the same starting point.
- Ruling: headlines begin with "Example:" and open no article, since they name real companies. The invented portfolio and
  the AI-run practice portfolio are near the index, so the demo promises nothing.
- Limits: checked in Chromium only, desktop and phone size. Dates stand still until the next build.

### 2026-12-22 (leaving out tobacco, weapons and the like)

- "Tobacco, weapons" was the example on the profile page, but no asset carried such a label, so nothing was left out. Tobacco, weapons, gambling, alcohol and fossil fuels now work, by the industry Yahoo gives for each company. Its search answers without the crumb that fundamentals need. Tried on the built-in lists: 930 of 950 shares have an industry.
- Ruling: weapons means the whole aerospace and defence industry, since Yahoo has no finer one. That also leaves out aircraft makers such as Airbus. Leaving out too much is the safer mistake here.
- The app says what it can't check: words it has no data for, shares without an industry, and funds, which may hold such companies.
- Fixed on the way: when nothing fitted the profile, the ranking fell back to a list that included what had been left out. Sectors now match in any spelling ("Real Estate", "real-estate").
- Known limits: a company is judged by its main business only; other makers of weapons parts in mixed groups are not found; analysing a segment by hand still shows everything in it.

### 2026-12-22 (share splits)

- A share split used to leave a holding at its old number of shares and the new price, so a 10 for 1 split looked like a 90% loss. The app now looks for splits once a day and after each change to the record, and asks on the Portfolio page how many shares the broker shows.
- Ruling: it asks and never adjusts by itself. A person who typed the purchase in today's shares and one who typed it in the shares of that time look the same in the record. Spin-offs, which Yahoo also reports as splits, are answered the same way: the number stayed.
- The answer is an entry in the record, one per split and day, so it cannot count twice; deleting it undoes it. The cost stays the same and no money moves in the true return.
- Stored prices from before a split are downloaded again, not multiplied, since some of them may be in new shares already. Until 5 days after a split this is repeated daily, in case Yahoo changes its older prices late.
- The `transactions` table is copied once at start-up, because SQLite can't widen the list of allowed kinds. Ids are kept.
- Found in review before merging: brokers show old trades either in the shares of that time or in today's. A file in today's shares was counted ten times after a 10 for 1 split. The import now recognises a recorded trade in both forms, and asks once per file when nothing recorded shows which form it uses. A list of positions and "I own 100" mean today's shares. A change that adds an old buy says what it counts as now.
- Known limits: practice portfolios ignore splits; stored prices of assets that are neither owned nor watched are not repaired; the reference price of an asset that is only watched is not adjusted; split lines in a broker's file are left out and named; an asset Yahoo doesn't know has to be corrected by hand.

### 2026-12-22 (repo page)

- The README now starts with what InvestApp does for a person, who it suits, and what is not proven yet. Setup details moved to `docs/guide.md`; the README keeps the install steps, which were run on a fresh copy on Linux.
- New screenshots from a separate database with invented holdings. Yahoo was refusing that server, so the two refusal notices on the dashboard were left out of the pictures.
- Seen on the way: an ETF in the built-in lists, `AGGH.L`, has no Yahoo prices.

### 2026-12-22 (assistant, connection for other assistants)

- Another AI assistant can use InvestApp over MCP (`/mcp`): look up assets and markets, leave requests about the records, and ask for practice trades. Off until a key is made in Settings; replacing or turning off the key takes effect at once.
- A request is stored as written and answered the same way whatever the records hold. Otherwise "sold 40", "sold 50" would find out how many shares there are. It waits on the Assistant page and is always shown as a proposal, at every automation level. Practice trades always wait too.
- The owner's concern: what an AI reads goes to the company that runs it, and InvestApp cannot tell which AI is connected. So a warning has to be accepted before a key is made, and the profile, the names of what is owned and the percentages have a switch each, off at first. Amounts are never sent. What InvestApp can't prevent, and says: an assistant on the same computer may open the database file itself.
- Closed side ways while the switches are off: practice copies of the real portfolio, reasons for refused trades (a lock, the country, the brokers), ratings and stored figures (they exist mostly for followed assets), and holdings listed by size.
- Written by hand instead of with the official SDK, which would add about 20 packages for seven functions. Checked against that SDK's client in the current and the older protocol, and with Claude Code's connection check. No AI was asked anything.
- Known gap: no OAuth, so assistants that only accept a sign-in page cannot connect yet.

### 2026-12-22 (assistant, practice trades and one level)

- The AI conversation can look at the practice portfolios it may trade in and ask for trades there (`get_practice`, `request_trade`), only through `trading.agent`. It gets percentages and a status, never amounts. A spoken request, or one made after reading web text or headlines, waits for a yes at every level (`ask_first`, new in the trading rules; it can only make them stricter).
- "Pause trading" works in words, with or without an AI. Starting again stays on the Automatic trading page.
- The automation level replaces "Ask first / Do it at once". Levels 1 and 2 ask before each change to the records, 3 to 5 make it at once with Undo. Someone who had "Do it at once" is told once and chooses; the level is never raised for them.
- Checked with a scripted AI and a fake market only.
- A broker's file of trades is recorded trade by trade (day, shares, price), so returns follow what happened. A longer or later file adds only what is new, also when another export rounds the price or the trade was typed by hand. A look-alike more than 1% apart in price is added with a note to check it. A single total recorded before is replaced when it says the same, otherwise the person chooses. Known gaps: fees and dividends in the file are not read yet, and assets already sold completely are left out and named.

### 2026-12-22 (one product)

- Looked at every page after the assistant, the trade record and the licence work, on desktop and phone, light and dark, with holdings and without.
- Portfolio had become one very long page. It now has four tabs: Holdings, Returns (true return and trades), Mix, Review and limits. With nothing owned it shows one invitation: add a holding or import a list.
- The trade dialog says what it does ("Sell MSFT", with how many you own) and that InvestApp places no order.
- One door for what you own: By ISIN, By hand or Import a list, from the dashboard, the empty portfolio and the dialog.
- Assistant: its settings share one card, setup and import have the page to themselves, and the empty talk no longer fills the screen. On a phone it has its own tab. The Watchlist moved to More, with a link on Markets.
- The dashboard's alerts say how many things the check-up found; a finding about a limit opens the limits.

### 2026-12-22 (assistant, import from screenshots)

- Screenshots of a broker's page or app become rows to check beside the picture, then the usual import. Tesseract runs in the browser from `static/ocr/` (about 7 MB, loaded only when used); the picture is never uploaded. A cloud AI was left out: a screenshot shows amounts and account details.
- Known gaps: screens that show no number of shares give names only, and the person fills in the rest. The reader's model is English, so accents can go missing.
- Tested in Chromium with invented screens only, not with a real broker's.

### 2026-12-22 (assistant, buys and sells record)

- Everything the assistant and its import do to a holding is now an entry in the record of buys and sells, with the price and date of a sale. An asset sold completely stays on the watchlist. Undo takes the entries back and restores notes.
- With several recorded trades, "I own N" is refused instead of guessing which entry is wrong. An imported list still becomes one buy per asset, not one entry per trade.
- Before a cloud AI sees a message, amounts written as "5000EUR", "x20" or "2mila" and years that could be amounts are hidden too. A broken quote or a very long line no longer breaks the import.

### 2026-12-22 (assistant, check-up and reminders)

- "Worth a look" on the Assistant page: gaps, duplicates, limits and contradictions, each with a way to fix it. A weekly message names only what is new.
- Reminders in plain words, once or repeating. Shown in the app and sent through the channels that are on. A reminder's text is sent as typed.
- A holding added through the assistant now gets its first price at once.
- Not tested with a real mail server or Telegram bot.

### 2026-12-22 (assistant, import)

- Import from a pasted list or a broker's CSV: positions, or trades netted to one position per asset. Nothing with two readings is guessed; a generic "price" column counts as the price paid only in a list of trades or after a yes.
- Known gaps: Excel files have to be saved as CSV; share splits inside a list of trades are not taken into account; an asset missing from the catalog is left out and named.
- Tested with invented files only. No real broker export has been tried.

### 2026-12-22 (assistant, step 2)

- Conversation with the chosen AI on the Assistant page, with six functions, web search (can be turned off in Settings), sources with dates and the cost of each answer. Typed amounts and dates are replaced by labels before a cloud AI sees them.
- Voice in browsers with speech recognition. A name that is not found is offered as "Did you mean"; a spoken request always asks first.
- Known gaps: an amount spelled out in words outside English, Italian, French, German and Spanish is not hidden. Conversations are lost on a restart.
- Tested with a scripted AI behind the real SDK and simulated speech, at 1280 and 390 px. Never run against a real AI provider, a real microphone, or Safari.

### 2026-12-22 (assistant, step 1)

- New Assistant page: guided setup, typed requests by rules, a change log with Undo. No AI involved.
- Changes store the state before and after. Applying or undoing compares it with the current state first, so an old list never overwrites newer data; undoing past a later change asks.
- The made-up starter profile (a name, amounts and brokers) is gone. A new install opens on the setup questions, and "Check markets now" without a profile says to set one up.
- Known gap: the asset lists have no tag for tobacco or weapons, so excluding them on the profile form does nothing. The assistant says so.
- Checked in Chromium at 1280, 390 and 360 px, light and dark, with invented data. Not checked in Safari.

### 2026-12-22 (licence)
- The owner chose the AGPL-3.0 in place of the MIT License. Versions published before this, including v1.0.0, stay available under MIT.
- `AGPL-3.0-only` rather than "or later": later versions of the licence apply only if the owner adopts them.
- `CLA.md` is new: outside contributors let the owner license their work commercially too. There were none so far: every commit is by the owner, or by Claude working for the owner.
- Every dependency and adapted part (MIT, BSD, ISC, Apache-2.0, PSF, MPL and the fonts' OFL) can be used in an AGPL app. `THIRD_PARTY_NOTICES.md` now ships with the package and the Docker image.
- The app links to its source code from the sidebar, the More sheet and the sign-in page.
- Neither the licence change nor the agreement has been reviewed by a lawyer.

### 2026-12-22 (redesign)
- The owner asked for a professional, modern, uncluttered look with a theme. Direction: an engraved share
  certificate (spruce, brass, guilloche lines, a serif for headline figures); the owner saw the first screenshots and liked it.
- `templates/index.html` split into partials. What was found and changed: emoji and boxes inside boxes gone; the
  dashboard opens on the portfolio's value over time (`GET /api/portfolio/history`); assets are one-line rows that open;
  Markets filters start folded with active filters as chips; the watchlist lists only what is not owned, with prices;
  holdings can be removed and added from the Portfolio page; Settings shows only the fields the chosen AI provider needs.
- UX-1 fixed: every page load waited for live quotes of the whole universe and for FRED and ECB (12 to 15 s with a cold
  cache). It now reads stored prices and the last known macro figures: 1.6 s cold, 0.3 s after.
- UX-2 fixed: buying an asset that was on the watchlist answered "already in your portfolio" (409).
- UX-3 fixed: one bad Yahoo bar (EQQQ.L closed 29% up on 18 Dec, back the next day) showed as a false -22% in
  "Biggest moves today". The chart fallback now gives no daily move when the previous close is such a one-day spike
  (`is_bad_close`), and the portfolio's value over time skips it. The bar still shows as a spike in the asset's own
  price chart.
- Checked in Chromium at 360, 390, 430, 820, 1024, 1440 and 1920 px, light and dark, every page and dialog, with invented
  data. AI reports were checked with made-up replies, news with made-up headlines. Not checked: Safari, a real phone.

### 2026-12-22 (scorecard range)

- The hit rate now carries a 95% Wilson range, computed over independent views rather than logged ones: overlapping views on one asset count as one. The idea is from [ai-stock-analysis](https://github.com/KelvinYou/ai-stock-analysis) (MIT); no code was copied. It counts three years of weekly one-year views as 1.9 independent ones rather than 3, so the count here uses non-overlapping windows and Kish's formula.

### 2026-12-22
- U3, host-independent part ([plan](superpowers/plans/2026-12-22-u3-phone-only-use.md)), bugs U3-1 to U3-6 above.
  - `auth.py` replaces the inline Basic Auth: sign-in page, signed 30-day cookie keyed on the credentials
    (no session table), limit on failed attempts, cross-site check in every mode. Basic still works for scripts.
  - Weekly/monthly jobs are recorded in `job_runs`; one missed during downtime runs after the restart. A job
    that never ran waits for its normal time, so a first start triggers no AI spending.
  - `db_backup.py`: full compressed copy without secrets; nightly in Docker.
  - Checked in a real container: refuses to start without a login; data survives replacing the container;
    Chromium reports the page installable. Not checked: a real iPhone or Android phone.

### 2026-10-30
- Phase A merged into `feature/ai-tier` (commits 0b77d00..ae2eb95); final review clean.
- Phase B plan committed (8234733).
- Wave 0 started: review Phase A implementation; review Phase B plan.
- Wave 0 done: 14 Phase A findings (A1–A14), 17 plan findings (B1–B17). Rulings written into the
  plan's "Amendments" section (a0e02eb). Key: persona cache keyed on filings (B1); sizing ignores
  "diversified"/"Global" tags and computes cap room after the purchase (B2/B3); privacy via
  fail-closed allow-lists (B7, user asked for field-based); AI errors abstain without log rows (B4).
- Wave 1 started: Phase A fixes (A2–A10, A13, A14, minor units, Dockerfile, secret clear).
- Wave 1 done (e5e9eff..ce5ba42), tests 253 → 274:
  - A2: a reply that fails to parse now settles the estimated usage.
  - A3: an unpriced served model keeps its name and is priced at the worst-case rate.
  - A6: the input-token estimate is optional.
  - A9: settings gained get_bool/get_float and one secret-key list, and secrets got a Clear button.
  - A5: an empty fundProfile counts as a fund.
  - A14: a fresh database gets one fundamentals refresh at start-up.
  - A13: quant signals look up symbols in their original case.
  - A4: ZAc/ILA minor units are normalised, and the cost-basis label says "at today's rate".
  - Docker installs the AI extra.
  - Open: the Clear button's behaviour has no test (served-page check only).
- Wave 2 started: Phase B Task 1 (privacy allow-lists) ∥ Task 2 (decision log, analyst interface).
- Wave 2 done (b266009, daf9f88).
  - Prompts are built from fail-closed allow-lists in `ai_payload` (`profile_view`, `snapshot_view`, `weights_view`).
  - The backstop matches small numbers only near a held symbol or unit word.
  - `ai_decisions` log added; benchmarks are CSPX.L, EXSA.DE, EIMI.L and SWDA.L.
- Security review fix (70dea67): the privacy guard compares magnitudes, so a negative P&L is caught. It keeps raw pence values and watchlist quantities.
- Wave 3 done (tests 386):
  - Task 3 personas (filings-keyed cache) and Task 4 look-through + blend (cache_keyed rows, no duplicate inserts).
  - Task 9 market context, and Task 6 caps + sizing (c1b2b09).
  - Ruling: the sizing total P = holdings + deployable cash, because a purchase converts cash and leaves P unchanged. The holdings-only formula blocked every first stock buy. Cost if wrong: weights are shown relative to a portfolio that includes uninvested budget.
  - Ruling: asset-class and style tags (fixed-income and its sub-classes, money-market, dividend, factors, esg) are not sectors. Such ETFs are broad unless they carry a real sector tag. Cost if wrong: a style ETF could exceed 15% unchecked.
  - Open: personas call the private `AiClient._model_for`; add a public `model_for` in Task 7.
- Wave 4 started: Task 5 (runner, segments, weekly job) ∥ Task 10 (cap proposals and approval).
- Wave 4 done (tests 403):
  - Task 10: tightening applies, loosening pends; superseded rows; floor clamp.
  - Task 5: runner, shortlists, weekly job on the shared job slot `analysis/slot.py`.
- Wave 5 done (be6a8bb, bd3785d; tests 415): Task 7 segment API (estimate/run/jobs/current, up-front budget refusal, deployable money split by conviction), AI views attached at read time; P7-1.
- Wave 6 done (tests 430): Task 8 segment UI; Task 11 portfolio assessment + monthly job. Cherry-pick conflict in tests/test_routers_api.py (both sides appended); resolved by keeping both.
- Wave 7 done (tests 431): Task 12 assessment card, caps panel, currency exposure, docs.
- Wave end:
  - Browser pass on a seeded copy of the DB (C1–C4).
  - Opus review: R1–R10, "ready after fixes".
  - One fix round dispatched (R1–R9, C1–C3).
- Wave-end fix round done (d76a9c0..69bfb63, tests 448); scoped re-review: all addressed.

### 2026-10-29 (B2)
- B2 plan committed (fb6d89f). Wave 1: D1 Batch API ∥ D2 ETF thesis ∥ U1 phone audit.
- D2 done (222e04c): look-through ETF thesis can be AI-written (tier 2, 300 tokens, `ai_etf_thesis` default on); conviction stays math; skipped on a cache hit; template kept on any AI error. Tests 457.
- User: keep a later UI/UX overhaul in mind; wants the app usable from the phone alone. Plan gained an overhaul gate and U3 (always-on host, login, PWA) (2e0952a).
- U1 done: U1-1..U1-10 above. 1920 px clean. U1-1 (one grid rule) likely clears most horizontal scroll, so no overhaul needed for U2. Clutter notes: fold Top Picks to 5, Position caps card, Config cards as accordions.
- User picked the bottom tab bar (Dashboard, Portfolio, Markets, Watchlist, More) for phone navigation.
- D1 done (d2096c8): weekly job submits uncached persona calls as one half-price batch; `collect_ai_batches` (every 15 min and at start-up) settles usage and closes the row in one transaction, writes through `view_from_outcome`, expires after 26 h; reservations rebuilt after restart from `ai_batches.estimate_usd`; local provider stays synchronous. Not yet tried against the real API. Tests 458 (+D2 merged).
- D3 done (0c2c160): `region:<label>`/`sector:<label>` cap keys, validated against catalog tags (exact, case-insensitive; ignored tags rejected), same bounds/apply/pending/supersede rules; sizing and rebalancing use the override for that tag only; `DELETE /api/ai/caps/override/{key}` restores the generic cap. Only the AI assessment proposes overrides (no user "set" endpoint). D3-1 (open, minor): label validation scans up to 2000 LIKE rows; a repo exact-tag filter would be cleaner. Caps UI for overrides still to wire.
- D4 done (a862aa1): holdings keep the purchase-date exchange rate (`entry_fx_rate`, `entry_fx_date`, `entry_fx_pair`), so cost basis and P&L include currency gains/losses; a missing or stale rate (base or purchase-date change) falls back to today's and is listed (`cost_at_today_fx`, summary `cost_at_today_fx_count`). Rate fetched on save (never blocks the save on failure), plus a start-up and daily backfill (50/run) under the FX cooldown. FX bars labelled by exchange date (opt-in `exchange_dates=True`). KPI label to wire after U2.
  - D4-1 (open): other `fetch_historical_prices` callers still label daily bars by UTC date (one day early for markets opening before midnight UTC).
  - D4-2 (note): `forbidden_numbers` ignores `entry_fx_rate`; safe while allow-lists fail closed.
- U2 done (b6b8225): phone layout at ≤640 px with bottom tab bar (Dashboard/Portfolio/Markets/Watchlist/More sheet), `minmax(0,1fr)` grids, folded filter bar, 20-row board with Show more (phone only), 40 px targets, 16 px inputs, full-screen modals, reserved progress lines. U1-1..U1-10 closed (641–960 px keeps the icon rail). No horizontal scroll on 10 pages + 2 modals at 360/390/430; 1920 unchanged. Fixed: hidden toast swallowed taps. New: U2-1 white search input, U2-2 no hashchange routing, U2-3 tablet rail unlabelled.
- Full suite after wave 2: 497 passed, 5 deselected.
- Wave 3 started: UI wiring (D4 KPI label, D3 overrides in caps panel, U2-1, U2-2).
- Wave 3 done (57d2dd2): cost KPI label follows `cost_at_today_fx_count`; cap overrides listed with Remove; dark search input (U2-1); `showPage` pushes history + `hashchange` listener (U2-2). Tests 498.
- Wave end: coordinator browser pass on a DB copy (360 px: no sideways scroll on 10 pages, tab bar shown; 1920 px: sidebar 224 px, tab bar hidden) — clean. Opus review "ready after fixes": R2-1..R2-6; D4 tooltip escaping and D1 SDK call shapes checked OK. One fix round dispatched.
- Fix round done (b132bbd, tests 504): R2-1..R2-6 fixed; removed `HistoryProvider` test hook. New minor R2-7.
- Minor items fixed ("fix: minor open items", tests 508): D4-1 exchange-date daily bars for all callers (flag removed; old rows keep UTC dates, no migration); R2-7 `raise_errors` for `rate_on`; D3-1 `catalog_tag_spelling` (json_each) replaces the 2000-row scan; U2-3 tab bar up to 960 px, icon rail removed. Browser: no sideways scroll at 360/800/1920.
- Wave 2 started: D3 per-label caps ∥ U2 phone fixes (index.html only) ∥ D4 entry-date FX (from d2096c8; UI label wired by coordinator after U2).

### 2026-12-22 (Phase C: scorecard)
- Confirmed first: `ai_decisions` had the settlement columns, but nothing wrote them.
- Built `analysis/scorecard.py`, the `settle_ai_views` job (01:30 and at start-up), `GET /api/ai/scorecard` and the System page card. New column `settlement_note`.
- Ruling: horizons (252, 126) are trading days, so 365 and 182 calendar days. Cost if wrong: views settle about 45% later than intended.
- Ruling: both ends are refetched as adjusted closes instead of using the logged prices. A split would otherwise read as a loss, and price-only returns would penalise dividend payers against accumulating benchmark ETFs. The logged prices stay as evidence.
- Ruling: Hold-range views are settled but take no side, so they stay out of the hit rate.
- Known limits: blends are logged weekly, so their scores overlap (the card shows the asset count). Delisted assets lose their price history and end up "not scorable".
- Not yet run against live Yahoo data; adjusted closes are tested on a fixed payload.

### 2026-12-22 (Phase C: deep dive)
- Built `analysis/deep_dive.py`, the `/api/ai/deep-dive/*` endpoints, the "Deep dive" button and window, and a suggestion on the Portfolio page for held assets whose AI view turned negative. New table `ai_deep_dives`. Tests 563.
- Ruling (working choice; the owner approved merging it on 2026-12-22): a debate inside InvestApp instead of TradingAgents, whose 1.0 release is no longer a Python library.
- Ruling: a stock without company figures gets no debate, so a Yahoo outage costs nothing. Cost if wrong: such stocks cannot be deep-dived at all.
- Ruling: the judge's confidence is mapped into its rating's conviction band. Taken as a free number it could contradict the rating, and the scorecard reads the conviction.
- Known limit: the privacy check also reads the AI's own text. If the first case contains a number equal to one of the user's figures, the run stops there and that call is paid for.
- Not tried with a real AI provider; tests use a fake one.
- Fixed: the card buttons "Watch", "+ Portfolio" and "Load prices" did nothing. `tojson` and `JSON.stringify` put double quotes inside double-quoted `onclick` attributes, so the browser cut the handler off. Arguments are now escaped (`tojson|forceescape`, `_esc(JSON.stringify(v))`).

### 2026-12-22 (companies inside ETFs)
- Built `services/etf_holdings.py` (full share lists from iShares, Vanguard and Invesco), `services/company_exposure.py` (true company weights and ETF overlap), a weekly job for held ETFs, `GET /api/portfolio/look-through` and a Portfolio card. New table `etf_holdings`.
- Not run against the live sites: the build environment blocks them. Tests use answers recorded on 2026-11-02 by the source project, ucits-etf-issuer-holdings (MIT).
- Ruling: Xtrackers, Amundi and SPDR are left out for now. Amundi can publish a swap fund's collateral instead of its index, and only one of these issuers' funds that is not swap-based has an ISIN in the catalogue.
- Known limit: 35 of the 75 UCITS ETFs in the catalogue can be read today. Six got their ISIN on 2026-12-22, each confirmed on BlackRock's or justETF's page for the fund and by looking the ISIN up on Yahoo. The wrong ISINs of `IMEU.L` and `EXW1.DE` were corrected too, and `DGTL.L` was renamed to its real name, Digitalisation. Six invalid ISINs in `etfs_us.csv` (SCHD, VYM, QUAL, MTUM, USMV, XLF) were replaced and confirmed on Yahoo; a test now checks every check digit.
- E-1: names in `etfs_ucits.csv` that belonged to another fund than the ticker. See the next entry.
- The AI look-through analyst still uses Yahoo's top 10.

### 2026-12-22 (ETF names, E-1)
- 18 entries of `etfs_ucits.csv` had the ticker of one fund and the name of another, so they showed the other fund's prices. The ticker was kept, and the name, regions, sectors, risk, themes, ISIN, fee and currency were replaced. Names and tickers were confirmed on justETF, or Trackinsight for `GOVI.L`, and on Yahoo.
- Also corrected: the ISINs of `VAGS.L` and `XDWD.L`, and the index tags of `LCJG.L` (a Japan fund, not STOXX 600) and `XESC.DE` (EURO STOXX 50, not STOXX 600). A database filled earlier keeps the two old index tags.
- Decided by the project coordinator while the owner was away, not by the owner: correct names rather than tickers, so holdings stay with their prices.
- Risk levels and themes are judgement calls, made like those of similar funds in the file.
- Left unchanged: `XEMC.DE`, because sources disagree on its name (Yahoo: MSCI Emerging Markets Climate Transition; justETF: Emerging Markets Equity Enhanced Active). Its ISIN is another fund's.
- Left unchanged, no Yahoo data for the ticker: `WAT.DE`, `IUSI.L`, `IUSQ.L`, `IUSM.L`, `EIMD.L`, `SUNL.L`, `IEAG.L`, `EMD.L`, `SX5E.L`, `AGGH.L`, `LCWD.L`, `LYFAS.PA`, `VHYD.AS`, `CS51.DE`, `SADV.L`, `UEQT.DE`.

### 2026-12-22 (first start)
- Found by using the app from an empty database. Asset search returned nothing until "Load built-in lists" was pressed on the System page, and the search results had no place on the page before the first ranking. Both work from the first start now.
- The first ranking had no prices, because only the hot tier is fetched live and it was empty. Start-up now fetches a price for every active asset that never had one, and the first ranking fills the hot tier.
- A typed `AAPL` is stored as `AAPL.US`, the catalog's spelling. Holdings saved earlier under the plain ticker keep it and now get their region and sector.
- A new holding stood at cost with a 0% return until the next refresh. Saving it now fetches its price. When that fails, the Dashboard and Portfolio say there is no price instead of showing 0%.

### 2026-12-22 (ETFs not sold in the EU)
- For the Italian starter profile, 7 of the 10 assets scoring 100 were US ETFs, which brokers may not sell to private investors in the EU without an EU information sheet (PRIIPs). They are now left out of the ranking when the profile's country is in the EU, EEA or UK, or when every trading platform chosen serves only those countries (owner's request), and marked in search.
- Ruling: no broker is treated as selling them to EU residents; the other platforms also serve clients elsewhere, so they decide nothing by themselves. US ETFs are told by listing or ISIN. Cost if wrong: an investor classed as professional, who may buy them, has to find them through search.
- A watched or held asset that the profile's filters leave out now keeps its own sectors, regions and risk in the ranking, instead of being treated as a global balanced ETF.

### 2026-12-22 (record of trades)
- New `transactions` table and `TransactionService` (see `CLAUDE.md`). Before, a holding was one quantity and one
  price: a second buy was refused and a sale could only be entered by removing the holding.
- Portfolio page: Buy more, Sell and Dividend on each holding, and "Trades and dividends", where each entry can be
  corrected or deleted. Sold assets stay in that list and on the watchlist.
- Average cost, not first-in-first-out, and buying fees count as cost. Tax lots are not covered.
- Existing holdings became one opening buy each, with the price, date and exchange rate they had. Backups carry the
  entries; importing never merges them into an asset that already has a history.
- Known limit then: stock splits were not adjusted for (built later the same day, see share splits).

### 2026-12-22 (automated trading on simulated money)
- Built `services/trading/`, `routers/trading.py`, the Trading page, the 5-minute `trading_check` job and `investapp trading-reset`. Design and threat model: `docs/superpowers/specs/2026-12-22-automated-trading-design.md`.
- Ruling: limits, locks and results are read back from the hash-chained log, so there is no second copy to tamper with. Cost: the whole chain is read at each request.
- Ruling: a loss cap pauses trading and sells nothing.
- Ruling: automation sells only shares it bought with the budget. Selling the user's own shares always asks.
- Ruling: gains do not raise the budget, losses use it up.
- Known limits: Yahoo is the only price source; today's loss count starts at the first check of the day, so an overnight gap while the app was off counts only towards the total cap; nothing alerts the user yet; loss caps cannot stop a price that jumps past them.
- The page and flow were checked in Chromium with invented data and fixed prices. Live Yahoo prices were fetched once and arrive with their times and in pounds, not pence; the full flow was not run on them.
- Practice portfolios (owner's request, same day): `trading/practice.py`, `practice_ai.py`, the Practice page and the hourly `practice_values` job. One simulated account became several; the AI's list of accounts is in the logged settings.
- Ruling: limits, locks and the pause bind the AI, not the user's own practice trades. After hours these fill at the last price, with a warning.
- Ruling: the AI trades a practice portfolio only when asked (one paid call each time, cost shown first), not on a schedule. Never run against a real AI provider.
- Practice and "Automatic trading" sit beside the Assistant in the menu. A result that rounds to nothing shows as a plain 0, without colour or verdict.
- Known limits: no dividends, taxes or splits in practice portfolios; the chart has a gap for days the app was off.
- Fixed on the way: the shared "Working…" button state left a form unusable for 8 seconds when the page stays. Such forms now carry `data-stays`.

### 2026-12-22 (true returns)
- Portfolio page: "Your true return" shows the money-weighted return, what the same money in a world index ETF would be
  worth, the total gain and the last 12 months of dividends. "Return since purchase" above it covers open holdings only.
- Ruling: money-weighted, not time-weighted, because it needs no daily valuation of assets already sold and answers
  "was it worth picking these over an index fund?". Cost if wrong: it is not comparable with published fund returns.
- The index side has no trading fees or taxes, so it is slightly flattered.

### 2026-12-22 (this month's money)
- Portfolio page: "This month's money" divides an amount between shares, bonds and cash towards the plan from the
  profile, names one fund for each, and "I bought it" opens the purchase dialog.
- Ruling: only the three core parts count, not the satellite themes, because those overlap with shares.
- Ruling: bond and cash ideas prefer the user's own currency. The ranking seldom holds bonds, so ideas also come from the active list.

### 2026-12-22 (savings goal)
- Portfolio page: one goal with an amount and a date, and whether saving as planned gets there: ahead, on track or behind,
  with the extra monthly amount that would close the gap.
- Ruling: growth after inflation is fixed at 4.5% for shares, 1% for bonds and 0% for cash, below the US record since 1900
  (6.6%, 1.6% and 0.5%, UBS Yearbook 2026), because the US did better than most countries. The yearly swings (17%, 7%, 1%)
  are round estimates. Cost if wrong: the date or the monthly amount is off, so the card calls it an average, not a promise.
- Limit: the whole portfolio counts towards the one goal.

### 2026-12-22 (false alarm in the trading log)
- `ledger.read()` read the log and SQLite's counter in two statements. An entry written between them looked like a
  missing one, so a request was refused with "entries are missing". Both now come from one statement. Trading always
  failed on the safe side.

### 2026-12-22 (fees and dividends in a broker's file)
- The import reads fee, tax and amount columns and dividend and fee lines, in the five languages of the other columns.
- Ruling: a dividend is recorded as received, after tax. When a file has an amount and a tax but does not say whether the
  tax is off, shares times dividend per share settles it; if that is missing, the person is asked once.
- Ruling: a dividend of another amount within 4 days of a recorded one is held back and named, not added. Before and after
  tax is likelier than two dividends. Cost if wrong: the person adds a real second one by hand.
- Ruling: a file imported before today gets its fees added to the same trades. A trade typed by hand, or from another
  export, stays as it is, because its price may hold the fee already.
- Fixed: a cancelled, rejected, expired or pending order was imported as a real trade. Its line is now left out and named.
- Limits: share splits, taxes on sales and charges of no particular asset are not recorded. A fee in another currency than
  the trade is its own entry, so it counts in the true return but not in the average price. Tested with invented files only.

### 2026-12-22 (check before the first trial at home)
- Copies of v1.0.0 and of the last commit before the pull requests of 22 December were filled with invented data and
  updated to this version. Nothing was lost, a second start changed nothing, and the old version still opened its copied
  database. Prices in pence are stored in pounds afterwards; in v1.0.0, foreign holdings were not converted, so totals differ.
- `git pull` from v1.0.0 fails, because its history is not part of `main`. The guide now has an "Update" section.
- `investapp`: the recorded process number is checked before it is trusted or stopped (after a reboot it can belong
  to another program), a server started before an update is restarted, a busy port is noticed on Windows, and
  `INVESTAPP_WEB_HOST=0.0.0.0` is opened as 127.0.0.1.
- Ruling: figures and dates follow English (`_LOCALE`), not the browser's language. An Italian browser showed 4263,63
  next to 9,005.00, and "50,025" shares.
- Number boxes say how they read "5.000" and "1.234,56": the first was taken as five without a word.
- CI has a Windows job that runs the README's commands and the tests.
- Tests: a background thread that outlived its test could make the next one read the app's own database (seen on Windows,
  as a holding the test had not made). Each test now waits for its threads, and the default database is a temporary one.
- Backups in `data/` were not ignored by git; now only the built-in lists are tracked.

### 2026-12-23 (AI experiments in practice portfolios)
- A practice portfolio can be an experiment: a fixed list of 4 to 20 companies, 3, 6 or 12 months, run by the user, the
  AI or both. Built on the practice portfolios, not beside them: same log, checkpoint, levels and page.
- Dividends and splits are booked in every practice portfolio, for older ones from their first day.
- Ruling: the AI must give odds for every company or none are recorded, so it can't pick the easy ones. 50% takes no side.
- Ruling: headlines are in the prompt without making trades wait. Only fit for pretend money (see the design document).
- Ruling: an ended experiment is frozen, and the AI loses its access, so it can't pause trading elsewhere.
- Fixed on the way: a split looked like a loss of half the money and paused trading.
- Checked live with Yahoo's prices and a stand-in for the AI on a local address: create, look, forecasts, trades that
  wait. Later stages were checked with invented results. Never run with a real AI provider.
- Limits: takeovers and delistings are not cashed out, taxes are not counted, regular looks need InvestApp running.

### 2026-12-24 (first trial at home: what to leave out)
- Fixed: in the guided setup, "Anything to leave out?" was a dropdown with one choice, and that choice was never saved.
  Lists of more than 8 options became dropdowns; the topics added on 22 December took this one to 11. Going through the
  setup again also emptied what had been left out before. Only single-choice questions become dropdowns now.
- "Nothing" and "No preference" are visible choices. They are ticked while no other is, and picking one clears the others.
