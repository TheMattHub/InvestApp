// First script of the app's page in the online demo: what would go to a server goes to demo.js instead.
(() => {
  const DEMO = parent.INVESTAPP_DEMO;
  // Back and forward belong to the page around: going back in here would load that page into the frame.
  const stay = history.replaceState.bind(history);
  if (DEMO.at) stay(null, '', DEMO.at);
  history.pushState = (state, title, url) => { stay(null, '', url); DEMO.visited(url, 'pushState'); };
  history.replaceState = (state, title, url) => { stay(null, '', url); DEMO.visited(url, 'replaceState'); };
  window.goTo = page => {
    if (!document.getElementById('page-' + page)) return;
    stay(null, '', '#' + page);
    showPage(page);
  };

  // The clock stands at the day the demo was built, so "2 hours ago" stays true.
  const RealDate = Date, behind = RealDate.parse(DEMO.clock()) - RealDate.now();
  window.Date = class extends RealDate {
    constructor(...given) { if (given.length) super(...given); else super(RealDate.now() + behind); }
    static now() { return RealDate.now() + behind; }
  };

  // The app wraps this once more, for its sign-in.
  const load = window.fetch.bind(window);
  const local = url => url.origin === location.origin && /^\/(api|dashboard)\//.test(url.pathname);
  async function ask(url, init) {
    const request = new Request(url, init), sends = !['GET', 'HEAD'].includes(request.method);
    const answer = await DEMO.ask(request.method, url.pathname + url.search, sends ? await request.arrayBuffer() : null,
      request.headers.get('content-type') || '');
    const empty = [204, 205, 304].includes(answer.status);
    return new Response(empty ? null : answer.body, { status: answer.status, headers: answer.headers });
  }
  window.fetch = (input, init) => {
    const url = new URL(input.url || input, location.href);
    return local(url) ? ask(url, init) : load(input, init);
  };

  // Forms that load a new page. Bubbling, so that the app can still refuse or handle them itself.
  window.addEventListener('submit', async e => {
    if (e.defaultPrevented || e.target.method !== 'post') return;
    e.preventDefault();
    const url = new URL(e.target.getAttribute('action'), location.origin);
    const said = new URLSearchParams(new FormData(e.target, e.submitter));
    if (e.submitter) { e.submitter.disabled = true; e.submitter.setAttribute('aria-busy', 'true'); }
    const answer = await ask(url, { method: 'POST', body: said });
    if (answer.status === 303) return DEMO.page(answer.headers.get('location').slice(1));
    if (e.submitter) { e.submitter.disabled = false; e.submitter.removeAttribute('aria-busy'); }
    const { detail } = await answer.json().catch(() => ({}));
    showBuildToast(typeof detail === 'string' ? detail : 'This did not work in the demo.', 'error');
  });
  document.addEventListener('click', async e => {
    const link = e.target.closest?.('a[href]'), to = link?.getAttribute('href') || '';
    if (to.startsWith('https://example.com/')) {
      e.preventDefault();
      showBuildToast('This headline is invented, so there is no article.');
    } else if (to.startsWith('/')) {  // a download
      e.preventDefault();
      const answer = await ask(new URL(to, location.origin));
      if (!answer.ok) return showBuildToast('This did not work in the demo.', 'error');
      const name = /filename="?([^";]+)/.exec(answer.headers.get('content-disposition') || '');
      const save = Object.assign(document.createElement('a'), { href: URL.createObjectURL(await answer.blob()), download: name ? name[1] : 'investapp-demo' });
      save.click();
      setTimeout(() => URL.revokeObjectURL(save.href), 10_000);
    }
  }, true);
})();
