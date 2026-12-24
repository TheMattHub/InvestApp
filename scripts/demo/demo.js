// The page around the app in the online demo. It shows the app's page in a frame at once, from the
// recorded answers, and meanwhile starts the real app in a worker (worker.js). The first change, and
// everything after it, is answered by the real app. Nothing is sent to a server.
(() => {
  const $ = id => document.getElementById(id), stage = $('stage');
  if (location.protocol === 'file:') {  // opened from the disk: a browser lets nothing load there
    document.querySelector('.strip').hidden = true;
    $('about').classList.add('shown');
    return;
  }

  // ── The engine ──
  const WAIT = 'The app is starting:';
  const again = on => document.querySelectorAll('[data-again]').forEach(b => { b.hidden = !on; });
  let worker, ready, start, asked = new Map(), last = 0, failed = false, changed = false, recorded, built;
  function say(text, busy = false, more = '') {  // `more` where there is room
    $('state').replaceChildren(text, Object.assign(document.createElement('small'), { textContent: more }));
    document.body.classList.toggle('busy', busy);
  }
  function open() {
    ready = new Promise((done, fail) => {
      start = () => {
        if (worker) return;
        say(`${WAIT} 0%`, true);
        worker = new Worker('engine/worker.js', { type: 'module' });
        const broken = why => {
          console.error('The demo could not start the app:', why);
          failed = true;
          say('Your browser could not start the app: you can look around, but not change anything.');
          for (const a of asked.values()) a.fail(new Error('The app did not start.'));
          asked.clear();
          fail(new Error('The app did not start.'));
        };
        worker.onerror = e => broken(e.message);
        worker.onmessage = ({ data }) => {
          if (data.part) say(`${WAIT} ${Math.round(data.part * 100)}%`, true);
          else if (data.broken) broken(data.broken);
          else if (data.ready) { say('Change anything.', asked.size > 0, ' The real app runs in your browser.'); done(); }
          else { asked.get(data.id)?.done(data); asked.delete(data.id); idle(); }
        };
        worker.postMessage({ built });
      };
    });
    ready.catch(() => {});  // told in the strip
  }
  const idle = () => { if (!asked.size) document.body.classList.remove('busy'); };
  function toEngine(method, url, body, kind) {
    start();
    return ready.then(() => new Promise((done, fail) => {
      const id = ++last;
      asked.set(id, { done, fail });
      setTimeout(() => { if (asked.has(id)) document.body.classList.add('busy'); }, 400);
      worker.postMessage({ id, method, url, body, kind });
    }));
  }

  // ── Requests of the app's page ──
  async function ask(method, url, body = null, kind = '') {
    if (method === 'GET' && !changed) {
      const known = (await recorded)[url];
      if (known) return { status: known.status, headers: { 'content-type': 'application/json' }, body: JSON.stringify(known.body) };
    }
    if (failed) return { status: 503, headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ detail: 'This needs the app, which your browser could not start.' }) };
    if (method !== 'GET' && !url.startsWith('/api/universe/viewed/')) { changed = true; again(true); }
    return toEngine(method, url, body, kind);
  }
  async function page(at) {
    const answer = await ask('GET', '/' + at.split('#')[0]);
    show(typeof answer.body === 'string' ? answer.body : new TextDecoder().decode(answer.body), at);
  }

  // ── The frame ──
  // Written into, not loaded from an address: so it keeps this page's address, and each page the app
  // draws starts clean, as after a reload.
  let frame;
  function show(html, at) {
    const next = document.createElement('iframe'), old = frame;
    next.title = 'InvestApp';
    next.className = 'next';
    stage.append(next);
    frame = next;
    DEMO.at = at;
    const seen = () => { next.className = ''; old?.remove(); };
    const doc = next.contentDocument;
    doc.open();
    next.contentWindow.addEventListener('load', seen, { once: true });
    doc.write(html);
    doc.close();
    const theme = () => {
      document.documentElement.dataset.theme = doc.documentElement.dataset.theme;
      document.querySelector('meta[name="theme-color"]').content = doc.documentElement.dataset.theme === 'dark' ? '#121b18' : '#ffffff';
    };
    theme();
    new MutationObserver(theme).observe(doc.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }

  const DEMO = window.INVESTAPP_DEMO = {
    at: '', ask, page, clock: () => built,
    visited: (hash, how) => history[how](null, '', hash),
  };

  window.addEventListener('popstate', () => frame?.contentWindow.goTo?.(location.hash.slice(1) || 'dashboard'));

  async function reset() {
    try {
      Object.keys(sessionStorage).filter(k => k.startsWith('investapp-')).forEach(k => sessionStorage.removeItem(k));
    } catch (e) { /* nothing kept */ }
    worker?.terminate();
    worker = null;
    asked = new Map();
    failed = changed = false;
    $('ideas').close();
    again(false);
    open();
    show(await first, '#dashboard');
    start();
  }
  document.querySelectorAll('[data-again]').forEach(b => b.addEventListener('click', reset));

  // ── Things to try ──
  const IDEAS = {
    profile: app => { app.showPage('profile'); app.document.querySelector('[data-form-tab="goals"]').click(); app.document.querySelector('[name="risk_tolerance"]').focus(); },
    assistant: app => { app.showPage('assistant'); const box = app.document.getElementById('as-input'); box.value = 'I bought 5 MSFT yesterday at 480'; box.focus(); },
    practice: app => app.showPage('practice'),
    trading: app => app.showPage('trading'),
    plan: app => { app.showPage('portfolio'); app.openPortfolioTab('plan'); },
  };
  $('try').addEventListener('click', () => $('ideas').showModal());
  $('ideas').addEventListener('click', e => {
    if (e.target === $('ideas')) $('ideas').close();
    const idea = e.target.closest('[data-idea]')?.dataset.idea;
    if (!idea) return;
    $('ideas').close();
    IDEAS[idea](frame.contentWindow);
  });

  // ── Start ──
  const file = (name, how) => fetch(name).then(r => { if (!r.ok) throw new Error(name); return r[how](); });
  const first = file('page.html', 'text');
  recorded = file('answers.json', 'json').then(all => { built = all.built; return all.answers; });
  open();
  Promise.all([first, recorded]).then(([html]) => {
    show(html, location.hash);
    $('try').hidden = false;
    // Some 12 MB: with data saving on, only when something needs it.
    if (navigator.connection?.saveData) say('Change anything: the app then starts in your browser.');
    else frame.contentWindow.addEventListener('load', () => setTimeout(start, 300), { once: true });
  }).catch(() => say('A part of the demo did not load. Please reload the page.'));
})();
