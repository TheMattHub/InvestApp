// Stands in for InvestApp's server in the online demo. Loaded before the app's own script.
//
// Answers were recorded from the real app by scripts/build_demo.py. Three things are worked out here,
// because their answers can't all be recorded: the catalog search, the price charts, and trades in the
// practice portfolios. Nothing is sent anywhere; what the visitor changes lives in this tab.
(() => {
  const DEMO = window.INVESTAPP_DEMO;
  const REFUSED = 'This is a demo, so nothing is saved. It works in InvestApp on your own computer.';
  const KEY = 'investapp-demo-' + DEMO.built;

  // ── The clock stands at the day the demo was built, so "2 hours ago" stays true ──
  const RealDate = Date, behind = RealDate.parse(DEMO.built) - RealDate.now();
  window.Date = class extends RealDate {
    constructor(...given) { if (given.length) super(...given); else super(RealDate.now() + behind); }
    static now() { return RealDate.now() + behind; }
  };

  // ── What the visitor changed: one recorded change, and any number of practice trades ──
  let mine = { state: null, set: null, practice: [] };
  try { mine = JSON.parse(sessionStorage.getItem(KEY)) || mine; } catch (e) { /* lasts until a reload */ }
  function keep() {
    try { sessionStorage.setItem(KEY, JSON.stringify(mine)); } catch (e) { /* lasts until a reload */ }
    markReset();
  }
  function markReset() {
    const button = document.getElementById('demo-reset');
    if (button) button.hidden = !mine.state && !mine.practice.length;
  }
  DEMO.reset = () => {
    try {
      [KEY, 'investapp-assistant', 'investapp-assistant-talk', 'investapp-portfolio-tab'].forEach(k => sessionStorage.removeItem(k));
    } catch (e) { /* nothing kept */ }
    location.reload();
  };

  // ── Files ──
  const load = window.fetch.bind(window), files = {};
  function file(name) {
    return files[name] ||= load('data/' + name + '.json').then(r => {
      if (!r.ok) throw new Error('A part of the demo did not load.');
      return r.json();
    }).catch(e => { delete files[name]; throw e; });
  }
  // Pages the server would have drawn differently after the change. Before the app's script runs,
  // so it has to wait for the file.
  DEMO.restorePages = () => {
    markReset();
    if (!mine.state) return;
    try {
      const r = new XMLHttpRequest();
      r.open('GET', `data/states/${mine.state}.json`, false);
      r.send();
      for (const [id, html] of Object.entries(JSON.parse(r.responseText).pages)) document.getElementById(id).outerHTML = html;
    } catch (e) { mine.state = mine.set = null; keep(); }
  };

  const answer = (body, status = 200) => new Response(status === 204 ? null : JSON.stringify(body),
    { status, headers: { 'Content-Type': 'application/json' } });
  function refuse(detail = REFUSED, status = 403) {
    if (window.showBuildToast) showBuildToast(detail, 'error');
    return answer({ detail }, status);
  }
  async function read(url) {
    if (mine.state) {
      const changed = (await file('states/' + mine.state)).reads[url];
      if (changed) return changed;
    }
    return (await file('reads'))[url];
  }

  // ── Catalog search, as in AppRepository.search_catalog ──
  async function search(q) {
    const text = (q.get('q') || '').trim().toLowerCase(), has = (list, part) => list.some(x => x.toLowerCase().includes(part.toLowerCase()));
    const found = (await file('assets')).filter(a =>
      (!q.get('index') || a.index_memberships.includes(q.get('index')))
      && (!q.get('asset_type') || a.asset_type === q.get('asset_type'))
      && (!q.get('region') || has(a.regions, q.get('region')))
      && (!q.get('sector') || has(a.sectors, q.get('sector')))
      && (!text || [a.symbol, a.name, a.isin || ''].some(s => s.toLowerCase().includes(text))));
    const results = found.slice(0, Number(q.get('limit')) || 50);
    return answer({ total: results.length, results });
  }

  // Companies by lot for an experiment, as in practice.suggest_companies.
  async function draw(q) {
    const from = (await file('assets')).filter(a => a.asset_type === 'stock' && a.index_memberships.includes(q.get('index')));
    const drawn = [];
    while (from.length && drawn.length < Number(q.get('count'))) drawn.push(from.splice(Math.floor(Math.random() * from.length), 1)[0]);
    return answer(drawn.map(a => ({ symbol: a.symbol, name: a.name })));
  }

  // ── Price chart, as in routers/prices.py ──
  const DAYS = { '1m': 30, '3m': 90, '6m': 180, '1a': 365, '1y': 365, '3a': 1095, '5a': 1825, '5y': 1825 };
  async function closes(symbol) {
    const part = (await file('price-files'))[symbol];
    if (part === undefined) return null;
    const f = await file('prices/' + part);
    return { currency: f.currency[symbol], points: f.days.map((date, i) => ({ date, price: f.closes[symbol][i] })) };
  }
  async function prices(symbol, horizon) {
    const all = await closes(symbol);
    if (!all) return answer({ detail: `No price history for symbol '${symbol}'` }, 404);
    let points;
    if (horizon === '1d' || horizon === '5d') points = byHour(all.points.slice(horizon === '1d' ? -2 : -6));
    else {
      const start = horizon === 'max' ? '' : horizon === 'ytd' ? DEMO.built.slice(0, 4)
        : new RealDate(RealDate.parse(DEMO.built) - (DAYS[horizon] || 180) * 864e5).toISOString().slice(0, 10);
      points = all.points.filter(p => p.date >= start);
      if (points.length < 2) points = all.points.slice(-2);  // the first days of a year
    }
    const first_price = points[0].price, last_price = points[points.length - 1].price;
    return answer({ symbol, currency: all.currency, horizon, points, first_price, last_price, change_percent: (last_price / first_price - 1) * 100 });
  }
  // Hours between two closes: a line from one to the other with a small swing that ends at the close.
  function byHour(days) {
    const points = [];
    for (let d = 1; d < days.length; d++) {
      const from = days[d - 1].price, to = days[d].price;
      for (let h = 0; h <= 8; h++) {
        const price = from + (to - from) * h / 8 + from * 0.003 * Math.sin(h * 1.9 + from) * Math.sin(Math.PI * h / 8);
        points.push({ date: `${days[d].date}T${String(8 + h).padStart(2, '0')}:00:00Z`, price: Number(price.toPrecision(5)) });
      }
    }
    return points;
  }

  // ── Practice portfolios: the visitor's own steps, done again on the recorded ones ──
  const SLIPPAGE = 0.0005, fee = value => Math.round(Math.max(1, value * 0.001) * 100) / 100;  // as SimulatedBroker
  const percent = (now, start) => start ? (now / start - 1) * 100 : null;
  const copyOf = x => JSON.parse(JSON.stringify(x));
  async function practice() {
    const now = copyOf((await read('/api/trading/practice')).body);
    mine.practice.forEach(step => take(now, step));
    return now;
  }
  function take(now, step) {
    if (step.kind === 'close') { now.portfolios = now.portfolios.filter(p => p.account_id !== step.id); return; }
    if (step.kind === 'open') { now.portfolios.push(copyOf(step.portfolio)); return; }
    const p = now.portfolios.find(x => x.account_id === step.id), buy = step.side === 'buy';
    if (!p) return;
    let held = p.positions.find(x => x.symbol === step.symbol);
    if (!held) p.positions.push(held = { symbol: step.symbol, name: step.name, quantity: 0, value: 0, gain_pct: 0 });
    let cost = held.value / (1 + held.gain_pct / 100);
    const paid = step.value + (buy ? step.fee : -step.fee), worth = step.quantity * step.unit;
    if (!buy) cost -= cost * Math.min(1, step.quantity / held.quantity);
    else cost += paid;
    held.quantity += buy ? step.quantity : -step.quantity;
    held.value = held.quantity * step.unit;
    held.gain_pct = percent(held.value, cost) || 0;
    p.positions = p.positions.filter(x => x.quantity > 1e-9).sort((a, b) => a.symbol < b.symbol ? -1 : 1);
    p.cash += buy ? -paid : paid;
    p.effect.user += buy ? worth - paid : paid - worth;
    p.count.user++;
    p.value = p.cash + p.positions.reduce((sum, x) => sum + x.value, 0);
    p.result_pct = percent(p.value, p.start_value);
    const last = p.series[p.series.length - 1];
    if (last && p.series.length > 1) last.pct = p.result_pct;
    p.trades.unshift({ symbol: step.symbol, name: step.name, side: step.side, quantity: step.quantity, price: step.price,
      value: step.value, fee: step.fee, by: 'user', note: step.note, at: step.at });
  }
  async function practicePost(path, body) {
    const now = await practice(), [, id, action] = path.match(/^\/practice(?:\/([^/]+)\/([\w-]+))?$/) || [];
    const done = (step, result) => {
      take(now, step);
      mine.practice.push(step);
      keep();
      return answer({ ...now, done: result });
    };
    if (!id) {
      if (body.copy_holdings || body.run_by !== 'me' || body.companies?.length) {
        return refuse('In the demo a new portfolio starts with cash, may trade anything, and is run by you.', 422);
      }
      const name = body.name.trim().slice(0, 60);
      if (!name || !(body.cash > 0)) return refuse('Give the portfolio a name and some cash to start with.', 422);
      const at = new Date().toISOString();
      return done({ kind: 'open', portfolio: { account_id: 'mine-' + Date.now().toString(36), name, goal: body.goal || '', currency: 'EUR',
        created_at: at, copied: false, run_by: 'me', cash: body.cash, value: body.cash, start_value: body.cash, result_pct: 0, index_pct: 0,
        missing: [], positions: [], effect: { start: 0, user: 0, approved: 0, assistant: 0 }, count: { user: 0, approved: 0, assistant: 0 },
        trades: [], series: [{ day: at.slice(0, 10), pct: 0, index_pct: 0 }], dividends: 0, experiment: null, review_every: 0, reviews: [] } }, []);
    }
    if (action === 'close') return done({ kind: 'close', id }, null);
    if (action !== 'trade') return refuse();
    const p = now.portfolios.find(x => x.account_id === id), buy = body.side === 'buy';
    const found = await closes(body.symbol), asset = (await file('assets')).find(a => a.symbol === body.symbol);
    const rate = found && (await file('actions')).rates[found.currency];
    if (!p || !asset || !rate) return refuse('No price was found for this asset.', 409);
    if (asset.not_sold && buy) return refuse('Brokers may not sell this fund to private investors in the EU. Look for one with UCITS in its name.', 409);
    const price = found.points[found.points.length - 1].price, unit = price * rate;
    const held = p.positions.find(x => x.symbol === body.symbol), has = held ? held.quantity : 0;
    let quantity = body.quantity ?? (body.amount !== undefined ? body.amount / unit : has * body.percent_of_position / 100);
    quantity = Math.floor(quantity * 1e4 + 1e-6) / 1e4;
    if (!buy && body.percent_of_position === 100) quantity = has;
    if (!(quantity > 0)) return refuse('This is too small to trade.', 409);
    if (!buy && quantity > has + 1e-9) return refuse('The portfolio does not hold that many shares.', 409);
    const value = quantity * unit * (buy ? 1 + SLIPPAGE : 1 - SLIPPAGE), cost = fee(value);
    if (buy && value + cost > p.cash) return refuse('There is not enough pretend cash for this.', 409);
    if (body.seen_unit === undefined) {
      return answer({ review: { symbol: asset.symbol, name: asset.name, isin: asset.isin || '', side: body.side, quantity, price,
        price_currency: found.currency, value: quantity * unit, fee: cost, unit_value: unit, currency: p.currency, asks: [] } });
    }
    return done({ kind: 'trade', id, symbol: asset.symbol, name: asset.name, side: body.side, quantity, unit, price, value, fee: cost,
      note: body.note || '', at: new Date().toISOString() }, { status: 'filled' });
  }

  // ── The assistant: recorded requests, and one change at a time ──
  // Compared as `normal()` in build_demo.py does.
  const normal = text => text.trim().toLowerCase().replace(/\s+/g, ' ').replace(/[\s.!?]+$/, '');
  const ONE = 'The demo shows one change at a time. Undo the last one, or press Start again at the top.';
  async function assistant(path, body, method) {
    const known = await file('actions');
    if (path === '/message') {
      return answer(known.talk[normal(body.text)] || {
        text: 'This demo knows the answers to a few requests only. InvestApp itself understands many more, and with an AI switched on it can talk about strategies and markets. Try one of these:',
        choices: known.examples.map(e => ({ label: e, send: e })),
      });
    }
    if (path === '/import') {
      return normal(body.text) === normal(known.import.text) ? answer(known.import.reply)
        : refuse('The demo reads only its example list. InvestApp itself reads yours, and the CSV file of your broker.', 422);
    }
    if (path.startsWith('/conversations/')) return answer({ ok: true });
    const [, id, action] = path.match(/^\/changes\/(\d+)\/(\w+)/) || [];
    const set = known.sets[id];
    if (!set) return refuse();
    if (action === 'apply') {
      if (mine.state) return answer({ detail: ONE }, 409);
      Object.assign(mine, { state: set.state, set: id });
      keep();
    }
    if (action === 'undo') {
      if (mine.set !== id) return answer({ detail: 'This change belongs to an earlier visit.' }, 409);
      mine.state = mine.set = null;
      keep();
    }
    return answer(set[action]);
  }
  async function order(id, action) {
    const known = (await file('actions')).orders[id];
    if (!known) return refuse();
    if (mine.state) return refuse(ONE, 409);
    Object.assign(mine, { state: known[action].state, set: null });
    keep();
    return answer(known[action].reply);
  }

  async function serve(url, method, body) {
    const path = decodeURIComponent(url.pathname);
    if (method === 'GET') {
      if (path === '/api/universe/search') return search(url.searchParams);
      if (path.startsWith('/api/prices/')) return prices(path.slice(12), (url.searchParams.get('horizon') || '6m').toLowerCase());
      if (path === '/api/trading/practice') return answer(await practice());
      if (path === '/api/trading/practice/companies') return draw(url.searchParams);
      if (path.startsWith('/api/ai/deep-dive/') && path.endsWith('/latest')) return answer({ deep_dive: null });
      if (path.startsWith('/api/portfolio/isin/')) {
        const isin = path.slice(20).trim().toUpperCase();
        return answer((await file('isins'))[isin] || { isin, found: false, source: 'not_found', confidence: 'low' });
      }
      const found = await read(path + url.search);
      if (found) return answer(found.body, found.status);
      if (path === '/api/portfolio/split') {
        const sums = (await file('actions')).split_amounts;
        return refuse(`The demo knows this for a few amounts only, such as ${sums[2]}, ${sums[5]} or ${sums[9]}.`, 422);
      }
      return answer({ detail: 'This part is not in the demo.' }, 404);
    }
    if (path.startsWith('/api/universe/viewed/')) return answer({ ok: true });
    if (path.startsWith('/api/assistant')) return assistant(path.slice(14), body, method);
    if (path.startsWith('/api/trading/practice')) return practicePost(path.slice(12), body);
    const [, id, action] = path.match(/^\/api\/trading\/orders\/([^/]+)\/(approve|decline)$/) || [];
    if (id) return order(id, action);
    const recorded = (await file('actions')).posts[path];
    return recorded ? answer(recorded.body, recorded.status) : refuse();
  }
  // The app wraps this once more, for its sign-in. Only addresses of the app are answered here.
  window.fetch = async (input, init = {}) => {
    const url = new URL(typeof input === 'string' ? input : input.url, location.origin);
    if (url.origin !== location.origin || !/^\/(api|dashboard)\//.test(url.pathname)) return load(input, init);
    let body = {};
    try { body = JSON.parse(init.body); } catch (e) { /* none, or a form */ }
    return serve(url, (init.method || 'GET').toUpperCase(), body);
  };

  // ── What would leave the page ──
  // Capture phase: before the app's own handlers.
  document.addEventListener('submit', e => {
    if (e.target.method !== 'post') return;
    e.preventDefault();
    e.stopImmediatePropagation();
    refuse();
  }, true);
  document.addEventListener('click', e => {
    const link = e.target.closest && e.target.closest('a[href]');
    if (!link) return;
    const to = link.getAttribute('href');
    if (to.startsWith('https://example.com/')) { e.preventDefault(); showBuildToast('This headline is invented, so there is no article.'); }
    else if (to.startsWith('/')) { e.preventDefault(); refuse(); }
  }, true);
  document.addEventListener('change', e => {
    if (e.target.id !== 'im-shots' && e.target.id !== 'im-file') return;
    e.stopImmediatePropagation();
    e.target.value = '';
    refuse('The demo reads only the example list above. InvestApp itself reads files and screenshots, on your own computer.');
  }, true);
  window.addEventListener('load', async () => {
    const start = window.startImport, list = (await file('actions')).import.text;
    window.startImport = text => start(text === undefined ? list : text);
  });
})();
