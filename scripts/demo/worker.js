// Starts Python in the visitor's browser (Pyodide) with InvestApp in it, then answers the page's requests
// one after the other. See engine.py for the app's side.
import { loadPyodide } from './pyodide/pyodide.mjs';

const RealDate = Date;
let engine, turn = Promise.resolve();

async function start(built) {
  // The smallest program there is: fails at once where the browser or the site's policy allows none.
  new WebAssembly.Module(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0]));
  // The app's clock stands at the day of the build too. Before Python starts, which reads it from here.
  const behind = RealDate.parse(built) - RealDate.now();
  self.Date = class extends RealDate {
    constructor(...given) { if (given.length) super(...given); else super(RealDate.now() + behind); }
    static now() { return RealDate.now() + behind; }
  };
  const part = x => self.postMessage({ part: x });
  part(0.05);
  const app = fetch(new URL('app.zip', import.meta.url)).then(r => { if (!r.ok) throw new Error('app.zip'); return r.arrayBuffer(); });
  const python = await loadPyodide({ indexURL: new URL('pyodide/', import.meta.url).href });
  part(0.35);
  python.unpackArchive(await app, 'zip', { extractDir: '/demo' });
  python.runPython('import sys; sys.path[:0] = ["/demo/packages", "/demo/src", "/demo"]');
  part(0.45);
  engine = python.pyimport('engine');
  engine.start('/demo', part);
  self.postMessage({ ready: true });
  // The wide list of assets comes later, so that the start doesn't wait for it. Until then the search knows the built-in lists.
  fetch(new URL('listings.bin', import.meta.url)).then(r => { if (!r.ok) throw new Error('listings.bin'); return r.arrayBuffer(); })
    .then(list => { turn = turn.then(() => engine.add_wide_list(new Uint8Array(list))).catch(console.error); }).catch(console.error);
}

async function answer({ id, method, url, body, kind }) {
  try {
    const found = await engine.ask(method, url, new Uint8Array(body || 0), kind);
    const [status, headers, bytes] = found.toJs({ dict_converter: Object.fromEntries });
    found.destroy();
    self.postMessage({ id, status, headers, body: bytes.slice().buffer });
  } catch (error) {
    console.error(error);
    self.postMessage({ id, status: 500, headers: { 'content-type': 'application/json' }, body: '{"detail": "Something went wrong in the demo."}' });
  }
  try { engine.settle(); } catch (error) { console.error(error); }  // what the app does in the background
}

self.onmessage = ({ data }) => {
  turn = turn.then(() => data.built ? start(data.built).catch(e => self.postMessage({ broken: String(e) })) : answer(data));
};
