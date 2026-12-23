# Online demo

The demo lets people look around InvestApp in the browser, with an invented person, invented prices and invented news.
It is a folder of plain files: no server runs behind it, and nothing a visitor types is sent or stored outside their browser tab.

## Build it

```
python scripts/build_demo.py --out dist/demo
python -m http.server -d dist/demo
```

Building takes about a minute and does not use the network. It ignores your `.env` and your database, so nothing of yours
can get in. Build it again after a change to the app: the demo is recorded from the real app, so it follows by itself.

## What works

| Works | Shows a note instead |
|---|---|
| Every page, light and dark, desktop and phone | Saving the profile, settings, limits and goal |
| Search, filters and price charts for the 1,304 built-in assets | Adding or correcting a holding through the dialogs |
| About 15 typed requests to the Assistant, with confirm and undo | Any other request, and voice |
| Importing the example list | Files and screenshots |
| Practice portfolios: open, buy, sell, close; approve or decline the AI's waiting trade | Practice portfolios run by an AI, and experiments |
| Splitting a month's money, for common amounts | AI analyses, messages, backups |

One Assistant change can be active at a time; undoing it, or "Start again" at the top, brings the first state back.
The demo's clock stands at the day of the build, so it doesn't look old, but its dates do. Rebuild it now and then.

## Put it on a site

- Copy the folder anywhere on the site, such as `/investapp/`. Every address inside is relative. Open it with the slash at
  the end. It must come over `http(s)`; opening `index.html` from the disk doesn't work.
- **As a page of its own** (best, above all on phones), or **in a frame**:
  `<iframe src="/investapp/" title="InvestApp demo" style="width:100%;height:800px;border:0"></iframe>`.
  With a `sandbox` attribute it needs `allow-scripts allow-same-origin allow-forms allow-popups`.
- **Size:** about 14 MB in about 70 files; a visitor loads a small part of it. Have the host compress `.html`, `.js`,
  `.css` and `.json`: the page is 1.6 MB, and about 150 KB compressed. Most hosts do this by default.
- **Security headers:** the page has scripts and styles written in it, so a Content-Security-Policy must allow
  `'unsafe-inline'` for `script-src` and `style-src`, and `'self'` for the rest (`data:` too for images and fonts). A policy with nonces or hashes
  breaks it: give this folder its own.
- **Storage:** only `localStorage` and `sessionStorage` keys that begin with `investapp`. No cookies and no analytics.
- **Caching:** replace the whole folder at once, and don't cache `data/` for long, since a new build changes files under the same names.
- **Licence:** keep the "Source code" link, `LICENSE` and `THIRD_PARTY_NOTICES.md` in the folder (AGPL-3.0).

## How it is made

`scripts/build_demo.py` fills a temporary database (`scripts/demo/example.py`) from an invented market that also stands in
for every website the app would ask (`scripts/demo/market.py`), then asks the app for its page and its answers and saves
them. For each Assistant request it records what changes afterwards. In the browser, `scripts/demo/demo.js` answers the
app's requests from those files. It works out only three things itself: search, charts and practice trades. If their rules
change in the app, change them there too.

`tests/test_demo.py` fails when the page loads an address the demo doesn't know; add it to `READS`.
