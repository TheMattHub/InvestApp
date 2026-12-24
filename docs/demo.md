# Online demo

The demo is InvestApp itself, running in the visitor's browser with an invented person, invented prices and invented
news. It is a folder of plain files: no server runs behind it, and nothing a visitor types leaves their browser tab.

The first page appears at once, from recorded answers. Meanwhile the browser loads a Python made for browsers
([Pyodide](https://pyodide.org)) with the app in it, and from the first change on the real app answers. That start takes
about 10 seconds on a computer and longer on a phone; a change made earlier waits for it.

## Build it

```
python scripts/build_demo.py --out dist/demo
python -m http.server -d dist/demo
```

Building takes about half a minute. The first time it downloads Pyodide and the Python packages from npm and PyPI, checks
them against the hashes in the repository, and keeps them in `dist/.demo-engine`. It ignores your `.env` and your database,
so nothing of yours can get in. Build it again after a change to the app.

## What works

Everything the app does without the outside world: the profile and its ranking, holdings and trades, watchlist, goal,
limits, splitting a month's money, imports from a list, a file or a screenshot, the Assistant's requests, practice
portfolios, approving the AI's waiting trade, settings and backups. "Things to try" at the top leads to five of them.

Changes last until the visitor closes or reloads the page, or presses "Start again".

| Does not work | Because |
|---|---|
| AI analyses and open questions to the Assistant | They need an AI. Keys and passwords are refused in the settings, so that nobody leaves one there |
| "Search Yahoo" in Markets | It needs the outside world. The wide list of about 126,000 listings can be searched; one gets an invented price when it is opened |
| Voice, email, Telegram, GitHub backup, connecting another assistant | They need the outside world |
| Changing anything in a browser without WebAssembly, or under a policy that forbids it (see below) | The app can't start. Visitors can still look around, and the line at the top says so |

Alex's trading password is `alexdemo`; the page shows it where it asks for it. The demo's clock starts at the time of the
build, so it doesn't look old, but its dates do. Rebuild it now and then.

## Put it on a site

- Copy the folder anywhere on the site, such as `/investapp/`. Every address inside is relative. Open it with the slash at
  the end. It must come over `https` (or from `localhost`); opened from the disk, `index.html` only explains what the folder is.
- **Size:** about 31 MB in about 30 files. A visitor loads the page (about 250 KB compressed), then about 14 MB for
  the app, once: the last 2 MB are the wide list of assets, which come after the app has started. With the browser's data saver on, the app is loaded only at the first change. The largest file has 9.6 MB. Have the host compress
  `.html`, `.js`, `.mjs`, `.css`, `.json` and `.wasm`.
- **File types:** `.mjs` must be served as `text/javascript`, or the app can't start. `.wasm` as `application/wasm` starts faster.
- **Security headers:** a Content-Security-Policy must allow, for this folder,
  - `script-src`: `'unsafe-inline'`, `'wasm-unsafe-eval'` and the folder's own address (or `'self'`),
  - `style-src`: `'unsafe-inline'` and `'self'`,
  - `connect-src` and `worker-src`: the folder's own address (or `'self'`),
  - `img-src`: `'self'`, `data:` and `blob:`; `font-src`: `'self'`.

  Without `'wasm-unsafe-eval'` visitors can only look around; without `blob:` only reading screenshots fails. A policy with
  nonces or hashes breaks the page: give this folder its own. `frame-ancestors 'none'` is fine when the demo is a page of its own.
- **In a frame** of another page: `<iframe src="/investapp/" title="InvestApp demo" style="width:100%;height:800px;border:0"></iframe>`.
  With a `sandbox` attribute it needs `allow-scripts allow-same-origin allow-forms allow-popups allow-downloads allow-modals`. On phones, a page of
  its own is better.
- **Storage:** only `localStorage` and `sessionStorage` keys that begin with `investapp`. No cookies and no analytics.
- **Caching:** replace the whole folder at once. A new build changes files under the same names, so let browsers ask again
  each time (`Cache-Control: no-cache`); only `engine/pyodide/` may be kept for long.
- **Licence:** keep the "Source code" link, `LICENSE` and `THIRD_PARTY_NOTICES.md` in the folder. Pyodide is under the
  MPL 2.0: it goes along unchanged and is not part of this repository.

## How it is made

| File in `scripts/demo/` | Does |
|---|---|
| `example.py`, `market.py` | Alex with holdings and practice portfolios, and the invented market that stands in for every website the app asks |
| `engine.py` | Runs the app without a server, threads or a network. In the browser it answers the page; the build records the first answers with it |
| `worker.js` | Starts Python in the browser and hands requests to `engine.py` |
| `shell.html`, `shell.css`, `demo.js` | The page around the app: the line at the top, Things to try, and the frame the app is shown in |
| `inside.js` | The first script in the app's own page: sends its requests, forms and downloads to `demo.js` |
| `packages.txt` | The Python packages for the browser, with their hashes |

A page, a button or an address added to the app works in the demo by itself. Something that needs the outside world gets a
line in `_REFUSED` in `engine.py`. A new address that a page loads by itself can go in `READS` in `build_demo.py`, so that it
is there before the app has started. A new dependency of the app goes in `packages.txt`; one with compiled parts needs a
build for Pyodide's platform.

`tests/test_demo.py` packs the demo, unpacks it and uses it as the browser does, but with the computer's own Python and
without downloading anything. After changing a file in `scripts/demo/` or the Pyodide version, try the built demo in a browser too.
