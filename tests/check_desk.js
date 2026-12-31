// Offline only. No HTTP server, browser, broker configuration, or Deno network permission.
// python3 -B tests/desk_fixtures.py | deno run --cached-only --unstable-detect-cjs --node-modules-dir=manual --allow-read --allow-env tests/check_desk.js
// Optionally pass a saved fixture JSON path and a local jsdom path as arguments.
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';
const require = createRequire(import.meta.url);
const fallback = '/opt/homebrew/lib/node_modules/@steipete/summarize/node_modules/jsdom';
let pkg = Deno.args[1];
if (!pkg) {
  try {
    pkg = require.resolve('jsdom');
  } catch {
    pkg = fallback;
  }
}
const { JSDOM, VirtualConsole } = require(pkg);
const fixtures = Deno.args[0]
  ? JSON.parse(Deno.readTextFileSync(Deno.args[0]))
  : await new Response(Deno.stdin.readable).json();
const read = (name) => Deno.readTextFileSync(new URL('../frontend/' + name, import.meta.url));
const markup = read('index.html'), charts = read('charts.js'), app = read('app.js');
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const money = (v) => '$' + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const snapshot = (tag) => fixtures.states[tag][''];
const errors = [];
const check = () => {
  if (errors.length) throw errors[0];
};
async function until(predicate, hint) {
  const stop = Date.now() + 5000;
  for (;;) {
    check();
    if (predicate()) return;
    if (Date.now() > stop) throw Error('DOM timeout: ' + hint);
    await wait(15);
  }
}

// Route only the known local paths. Capture all mutations, including beacon
// attempts on visibility changes or unload. State changes come from PaperRuntime.
function paper(tag = 'idle') {
  const calls = [], posts = [];
  const mock = { tag, calls, posts, offline: false, broker: false };
  const reply = (value, status = 200) => Response.json(value, { status });
  mock.fetch = async (src, opts = {}) => {
    try {
      const url = new URL(src, 'https://desk.invalid/');
      assert.equal(url.origin, 'https://desk.invalid');
      const p = url.pathname, symbol = url.searchParams.get('symbol') || '';
      const method = opts.method || 'GET';
      calls.push({ method, path: p, symbol, query: url.searchParams, tag: mock.tag });
      if (mock.offline) return reply({ error: '本地连接测试错误' }, 503);
      if (method === 'GET') {
        if (p === '/api/setup') return reply({ ...fixtures.setup, broker: mock.broker, watch: !!mock.watch });
        if (p === '/api/state') {
          const states = fixtures.states[mock.tag];
          return reply(states[symbol] || states['']);
        }
        if (p === '/api/study') {
          assert.ok(fixtures.studies[symbol], 'unsupported study symbol: ' + symbol);
          return reply(fixtures.studies[symbol]);
        }
        if (p === '/api/report') {
          assert.equal(url.searchParams.get('key'), 'archive');
          return reply(fixtures.report);
        }
      }
      assert.equal(method, 'POST');
      const headers = new Headers(opts.headers);
      assert.equal(headers.get('x-desk-token'), fixtures.setup.token);
      assert.match(headers.get('content-type'), /^application\/json/);
      const body = JSON.parse(opts.body);
      if (p === '/api/schwab/watch' && mock.watch) {
        assert.ok(['start', 'stop', 'status'].includes(body.action));
        if (body.action === 'start') {
          assert.deepEqual(body.symbols, ['NVDA', 'MU']);
          mock.watching = true;
        }
        if (body.action === 'stop') mock.watching = false;
        const bars = snapshot('idle').bars;
        return reply({
          active: !!mock.watching,
          day: mock.watching ? '2026-12-30' : '',
          symbols: mock.watching ? ['NVDA', 'MU'] : [],
          updated: mock.watching ? '2026-12-30 11:45:00' : '',
          error: '',
          results: mock.watching
            ? {
              NVDA: { bars, fills: [] },
              MU: {
                bars,
                fills: [{
                  at: bars[10][0],
                  symbol: 'MU',
                  action: '买入',
                  qty: 16,
                  price: 101,
                  pnl: null,
                  reason: '嘉信成交',
                }],
              },
            }
            : {},
        });
      }
      if (p === '/api/schwab/day' && mock.broker) {
        assert.deepEqual(Object.keys(body).sort(), ['day', 'symbol']);
        return reply({ error: '只读查询失败' }, 502);
      }
      assert.equal(p, '/api/paper', 'Unexpected write endpoint');
      posts.push(body);
      assert.equal(body.session, snapshot(mock.tag).session, 'Stale account');
      const next = {
        idle: { play: 'playing' },
        active: { pause: 'paused' },
        continued: { pause: 'paused' },
        paused: { reset: 'fresh' },
        fresh: { manual: 'manual' },
        manual: { play: 'waiting' },
        waiting: { accept: 'filled' },
        filled: { pause: 'manualPaused' },
        manualPaused: { fault: 'blocked' },
        blocked: { reconcile: 'reconciled' },
      }[mock.tag]?.[body.action];
      assert.ok(next, 'Unexpected command ' + body.action + ' from ' + mock.tag);
      if (body.action === 'manual') assert.equal(body.manual, true);
      if (body.action === 'accept') assert.equal(body.signal, snapshot('waiting').pending.signal);
      if (body.action === 'reset') {
        assert.equal(body.key, 'archive');
        assert.deepEqual(body.config, snapshot('fresh').config);
      }
      if (body.action === 'reconcile') assert.equal(body.outcome, 'canceled');
      mock.tag = next;
      return reply({ ok: true });
    } catch (error) {
      errors.push(error);
      return reply({ error: error.message }, 500);
    }
  };
  return mock;
}

async function open(mock) {
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', (err) => errors.push(err.cause || err));
  const dom = new JSDOM(markup, {
    url: 'https://desk.invalid/#desk',
    runScripts: 'outside-only',
    pretendToBeVisual: true,
    virtualConsole,
  });
  const w = dom.window, d = w.document;
  w.fetch = mock.fetch;
  w.AbortSignal = AbortSignal;
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollIntoView = () => {};
  w.HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  w.HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  w.confirm = () => true;
  w.navigator.sendBeacon = () => {
    errors.push(Error('Unexpected beacon'));
    return false;
  };
  w.HTMLCanvasElement.prototype.getBoundingClientRect = () => ({
    width: 900,
    height: 265,
    left: 0,
    top: 0,
  });
  const frames = new Map();
  w.HTMLCanvasElement.prototype.getContext = function () {
    const id = this.id;
    return new Proxy({
      measureText: (t) => ({ width: String(t).length * 6 }),
      createLinearGradient: () => ({ addColorStop() {} }),
      clearRect() {
        frames.set(id, []);
      },
      fillText(t, x, y) {
        assert.ok(Number.isFinite(x) && Number.isFinite(y));
        frames.get(id).push(t);
      },
    }, { get: (obj, k) => obj[k] || (() => {}) });
  };
  const id = (k) => d.getElementById(k);
  const text = (k) => id(k).textContent;
  const click = (selector) => {
    const el = d.querySelector(selector);
    assert.ok(el && !el.disabled && !el.closest('[hidden]'), 'Control unavailable ' + selector);
    el.click();
    check();
  };
  const change = (k, v) => {
    assert.ok(!id(k).disabled, 'Disabled ' + k);
    id(k).value = v;
    assert.equal(id(k).value, v);
    id(k).dispatchEvent(new w.Event('change', { bubbles: true }));
    check();
  };
  const page = async (name) => {
    w.location.hash = '#' + name;
    await until(() => !id(name).hidden && !!d.querySelector('nav a.active[href="#' + name + '"]'), name);
  };
  const visible = async (value) => {
    Object.defineProperty(d, 'hidden', { configurable: true, value: !value });
    Object.defineProperty(d, 'visibilityState', {
      configurable: true,
      value: value ? 'visible' : 'hidden',
    });
    d.dispatchEvent(new w.Event('visibilitychange'));
    await wait(25);
    check();
  };
  const close = () => {
    for (const evt of ['pagehide', 'beforeunload', 'unload']) w.dispatchEvent(new w.Event(evt));
    w.close();
    check();
  };
  // Accelerate polling without rewriting application code or creating a busy loop.
  const timeout = w.setTimeout.bind(w);
  w.setTimeout = (fn, ms, ...args) => timeout(fn, ms >= 200 && ms < 3000 ? 70 : ms, ...args);
  w.eval(charts);
  w.eval(app);
  await until(
    () => !id('terminal').hidden && id('play').dataset.ready,
    'initial render: ' + text('connection'),
  );
  return { w, d, id, text, frames, click, change, page, visible, close };
}

const api = paper();
let p = await open(api);
assert.ok(p.frames.get('line')?.length && p.frames.get('candle')?.length);
assert.equal(p.text('balance'), money(snapshot('idle').account));
assert.equal(p.id('tickers').children.length, fixtures.setup.datasets.archive.symbols.length);
p.click('#play');
await until(() => p.text('play').includes('暂停'), 'start');
assert.ok(p.id('preview').hidden);
api.tag = 'active';
await until(() => p.text('balance') === money(snapshot('active').account), 'new balance while running');
assert.equal(p.text('clock'), snapshot('active').clock);
assert.ok(p.text('recent').includes(snapshot('active').events[0].symbol));
p.click('header [data-act="settings"]');
assert.ok(p.id('settings').open && p.id('apply').disabled);
p.click('#settings [data-act="close"]');
p.click('#tickers [data-stock="AAPL"]');
await until(() => p.text('ticker') === 'AAPL', 'switch stock');
for (const mins of [15, 30, 5]) {
  const selector = '#interval [data-min="' + mins + '"]';
  p.click(selector);
  assert.ok(p.d.querySelector(selector).classList.contains('active'));
}
p.click('#period [data-period="5"]');
await until(() => api.calls.some((c) => c.query.get('period') === '5'), 'five-session view');
assert.ok(api.calls.some((c) => c.path === '/api/state' && c.symbol === 'AAPL'));
console.log('PASS real archive data, start, polling, account value, symbols and intervals');

await p.page('lab');
await until(() => p.frames.get('labLine')?.length && p.text('matrix'), 'report');
for (const tab of ['blocks', 'symbols', 'other', 'scenarios']) {
  p.click('[data-panel="' + tab + '"]');
  assert.ok(p.text('matrix').length > 0, 'missing ' + tab);
}
await p.page('study');
await until(() => p.frames.get('studyChart')?.length, 'independent study');
p.change('studySymbol', 'TSLA');
await until(
  () => api.calls.some((c) => c.path === '/api/study' && c.symbol === 'TSLA'),
  'study selection',
);
await p.page('risk');
assert.ok(p.text('limits').length);
await p.page('broker');
assert.ok(p.id('brokerBtn').disabled && p.id('brokerData').hidden);
await p.visible(false);
api.tag = 'continued';
await p.visible(true);
await until(() => p.text('clock') === snapshot('continued').clock, 'clock continues off desk');
p.close();
assert.deepEqual(
  api.posts.map((cmd) => cmd.action),
  ['play'],
  'page transitions or unload paused the worker',
);
p = await open(api);
assert.equal(p.text('balance'), money(snapshot('continued').account));
assert.match(p.text('play'), /暂停/);
assert.equal(api.posts.length, 1);
p.click('#play');
await until(
  () => api.tag === 'paused' && !p.id('play').disabled && !p.text('play').includes('暂停'),
  'explicit pause',
);
assert.deepEqual(api.posts.map((cmd) => cmd.action), ['play', 'pause']);
p.click('header [data-act="settings"]');
assert.ok(p.id('settings').open);
assert.equal(+p.id('config').elements.capital.value, snapshot('paused').config.capital);
assert.ok(p.id('pool').querySelectorAll('input').length > 1);
p.click('#settings [data-act="close"]');
assert.ok(!p.id('settings').open);
p.click('header [data-act="settings"]');
p.id('config').elements.capital.value = '17000';
p.click('#settings [data-act="defaults"]');
assert.equal(+p.id('config').elements.capital.value, fixtures.setup.defaults.capital);
p.click('#apply');
await until(
  () =>
    api.tag === 'fresh' && !p.id('settings').open &&
    p.text('balance') === money(snapshot('fresh').account),
  'reset settings',
);
p.close();
console.log(
  'PASS navigation, study, lab, risk, broker, visibility, reload, explicit pause and settings',
);

const manual = paper('fresh');
p = await open(manual);
p.change('mode', 'manual');
await until(() => manual.tag === 'manual' && !p.id('play').disabled, 'manual mode');
p.click('#play');
await until(() => !p.id('approval').hidden, 'manual plan');
assert.ok(p.id('play').disabled);
assert.ok(p.text('approval').includes(snapshot('waiting').pending.symbol));
p.close();
p = await open(manual);
assert.ok(!p.id('approval').hidden);
p.click('#approval [data-act="accept"]');
await until(
  () => p.id('approval').hidden && p.text('balance') === money(snapshot('filled').account),
  'paper execution',
);
assert.equal(p.text('clock'), snapshot('filled').clock);
assert.ok(p.text('recent').includes(snapshot('filled').events[0].symbol));
assert.deepEqual(manual.posts.map((cmd) => cmd.action), ['manual', 'play', 'accept']);
p.click('#play');
await until(() => manual.tag === 'manualPaused' && !p.id('play').disabled, 'pause after fill');
await p.page('risk');
p.click('#fault [data-act="fault"]');
await until(
  () =>
    manual.tag === 'blocked' && p.id('play').disabled &&
    p.d.querySelector('#fault [data-act="canceled"]'),
  'timeout lock',
);
p.close();
p = await open(manual);
assert.ok(p.id('play').disabled && p.id('mode').disabled && p.id('speed').disabled);
await p.page('risk');
p.click('#fault [data-act="canceled"]');
await until(
  () => manual.tag === 'reconciled' && !p.id('play').disabled && p.text('freeze').includes('恢复'),
  'reconcile',
);
assert.deepEqual(manual.posts.map((cmd) => cmd.action), [
  'manual',
  'play',
  'accept',
  'pause',
  'fault',
  'reconcile',
]);
p.close();
console.log('PASS manual approval after refresh, identity, single fill, NAV, timeout lock and recovery');

const failure = paper('active');
p = await open(failure);
const previous = p.text('balance');
failure.offline = true;
await until(() => !p.id('connection').hidden && p.id('play').disabled, 'lost connection');
assert.equal(p.text('balance'), previous);
assert.ok(p.id('mode').disabled && p.id('speed').disabled);
failure.offline = false;
await until(() => p.id('connection').hidden && !p.id('play').disabled, 'recovery');
p.close();
assert.equal(failure.posts.length, 0);
const broker = paper();
broker.broker = true;
p = await open(broker);
await p.page('broker');
p.click('#brokerBtn');
await until(
  () => broker.calls.some((c) => c.path === '/api/schwab/day') && !p.id('brokerBtn').disabled,
  'read-only error',
);
assert.ok(p.id('brokerData').hidden);
assert.ok(p.text('brokerMsg').length);
p.close();
assert.equal(broker.posts.length, 0);
check();
console.log('PASS offline disable/recovery and failed read-only query without order submission');

const feed = paper();
feed.broker = feed.watch = true;
p = await open(feed);
await p.page('broker');
await until(() => !p.id('watchStart').disabled, 'waiting for broker watch setup');
p.click('#watchStart');
await until(() => p.text('watchList').includes('MU') && !p.id('watchStop').disabled, 'watching both stocks');
assert.ok(p.id('brokerBtn').disabled);
p.click('[data-watch="MU"]');
assert.match(p.text('brokerRows'), /嘉信成交/);
assert.ok(p.frames.get('brokerChart').includes('B'));
await p.page('lab');
assert.ok(feed.watching);
p.close();
assert.ok(feed.watching);
p = await open(feed);
await p.page('broker');
await until(() => !p.id('watchStop').disabled, 'watch survives page reload');
p.click('#watchStop');
await until(
  () => !feed.watching && !p.id('brokerBtn').disabled && p.id('brokerData').hidden,
  'stop and clear',
);
assert.equal(feed.posts.length, 0);
p.close();
check();
console.log('PASS read-only watcher multiple stocks, explicit controls, reload, chart and clear');
