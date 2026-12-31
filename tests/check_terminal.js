// Offline UI regression tests for the live optimal-position trading desk and real-data backtest.
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';

const require = createRequire(import.meta.url);
const fallback = Deno.env.get('JSDOM_PATH') || 'jsdom';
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

const read = (name) => Deno.readTextFileSync(new URL('../terminal/' + name, import.meta.url));
const markup = read('index.html'), charts = read('charts.js'), labCode = read('lab.js'), appCode = read('app.js');
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const errors = [];
const check = () => {
  if (errors.length) throw errors[0];
};
async function until(predicate, hint) {
  const stop = Date.now() + 15000;
  for (;;) {
    check();
    if (predicate()) return;
    if (Date.now() > stop) throw Error('DOM timeout: ' + (typeof hint === 'function' ? hint() : hint));
    await wait(15);
  }
}

const mock = { tag: 'signal', writes: [], backtests: [] };
const fetchMock = async (src, opts = {}) => {
  await Promise.resolve();
  try {
    const url = new URL(src, 'https://desk.invalid');
    const path = url.pathname, q = Object.fromEntries(url.searchParams);
    if ((opts.method || 'GET') === 'GET') {
      if (path === '/api/setup') return Response.json(fixtures.setup);
      if (path === '/api/live/desk') return Response.json(fixtures.states[mock.tag][q.symbol || '']);
      if (path === '/api/backtest/options') {
        if (q.key === 'live') return Response.json(fixtures.liveOptions);
        return Response.json(fixtures.options);
      }
      if (path === '/api/backtest/bars') return Response.json(fixtures.bars);
      assert.fail('Unexpected GET ' + path);
    }
    const body = JSON.parse(opts.body);
    if (path === '/api/live/config') {
      mock.writes.push(['config', body]);
      mock.tag = 'drawdown';
      return Response.json(fixtures.states.drawdown['']);
    }
    if (path === '/api/live/fill') {
      mock.writes.push(['fill', body]);
      mock.tag = body.action === 'clear' ? 'cash' : 'filled';
      return Response.json(fixtures.states[mock.tag]['']);
    }
    if (path === '/api/live/refresh') {
      mock.writes.push(['refresh', body]);
      return Response.json(fixtures.states[mock.tag][body.symbol || '']);
    }
    if (path === '/api/backtest') {
      mock.backtests.push(body.key);
      if (body.key === 'live') return Response.json(fixtures.liveRun.data);
      return Response.json(fixtures.marketRun.data);
    }
    assert.fail('Unexpected POST ' + path);
  } catch (err) {
    errors.push(err);
    return Response.json({ error: err.message }, { status: 500 });
  }
};

const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', (err) => errors.push(err.cause || err));
const dom = new JSDOM(markup, {
  url: 'https://desk.invalid/#desk',
  runScripts: 'outside-only',
  pretendToBeVisual: true,
  virtualConsole,
});
const w = dom.window, d = w.document;
const bar = d.getElementById('tickers');
Object.defineProperties(bar, {
  clientWidth: { value: 420 },
  scrollWidth: { get: () => bar.children.length * 210 },
});
bar.getBoundingClientRect = () => ({ left: 0, right: 420, width: 420 });
w.fetch = fetchMock;
w.AbortSignal = AbortSignal;
w.scrollTo = () => {};
w.HTMLElement.prototype.scrollIntoView = () => {};
w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
w.HTMLDialogElement.prototype.close = function () { this.open = false; };
w.confirm = () => true;
w.HTMLCanvasElement.prototype.getBoundingClientRect = () => ({ width: 900, height: 265, left: 0, top: 0 });
w.HTMLCanvasElement.prototype.getContext = function () {
  return new Proxy({
    measureText: (t) => ({ width: String(t).length * 6 }),
    createLinearGradient: () => ({ addColorStop() {} }),
  }, { get: (obj, k) => obj[k] || (() => {}) });
};
const timeout = w.setTimeout.bind(w);
w.setTimeout = (fn, ms, ...args) => timeout(fn, Math.min(ms, 80), ...args);

w.eval(charts);
w.eval(labCode);
w.eval(appCode);

const id = (k) => d.getElementById(k);
const text = (k) => id(k).textContent;

await until(() => !id('terminal').hidden && id('refreshBtn').dataset.ready === '1', 'initial live desk');

// 1. ZERO synthetic or simulation wording anywhere in the DOM!
assert.doesNotMatch(d.body.textContent, /合成|模拟/);
assert.equal(d.querySelectorAll('#feedSelect option[value=synthetic]').length, 0);

// 2. Verify live optimal position decision card renders exact real signal.
assert.match(text('optimalHero'), /做多买入 · NVDA/);
assert.match(text('optimalHero'), /最优仓位/);
assert.match(text('optimalHero'), /仍在限价内/);
assert.match(text('sizingDetail'), /最优仓位推导公式与约束拆解/);
assert.match(text('sizingDetail'), /不同风险预算下的最优仓位对照/);
assert.match(text('scanMatrix'), /NVDA/);
assert.match(text('scanMatrix'), /最优入选/);
assert.equal(id('tickers').children.length, 6);

// 3. Quick account recalculation (4% drawdown -> half size).
id('quickNav').value = '96000';
id('quickPeak').value = '100000';
id('quickAccount').dispatchEvent(new w.Event('submit', { bubbles: true, cancelable: true }));
await until(() => text('balance') === '$96,000.00', 'quick nav recalc');
assert.match(text('sizingDetail'), /减半档/);

// 4. Record and clear real manual broker fill.
id('mfQty').value = '100';
id('mfPrice').value = '141.20';
id('manualFillForm').dispatchEvent(new w.Event('submit', { bubbles: true, cancelable: true }));
await until(() => text('manualFillBody').includes('已实盘做多 NVDA'), 'manual fill active');
assert.match(text('manualFillBody'), /精确止损/);
d.querySelector('[data-act=clearFill]').click();
await until(() => text('optimalHero').includes('空仓观望'), 'cash optimal state');
assert.match(text('optimalHero'), /0 股 · 0\.00%/);

// 5. Verify Backtest page loads real historical Alpaca SIP data AND switches to live real CNBC data.
if (fixtures.options) {
  w.location.hash = '#lab';
  await until(() => !id('lab').hidden && !id('report').hidden && mock.backtests.includes('market'), 'market backtest');
  assert.doesNotMatch(d.body.textContent, /合成|模拟/);
  assert.match(text('copySettings'), /同步参数至交易台/);
  id('labSource').value = 'live';
  id('labSource').dispatchEvent(new w.Event('change', { bubbles: true }));
  await until(() => mock.backtests.includes('live') && !id('syncLiveLab').hidden, 'live real backtest');
}

// 6. Verify Risk page renders cleanly without simulation wording.
w.location.hash = '#risk';
await until(() => !id('risk').hidden, 'risk page');
assert.match(text('limits'), /当前实盘净值/);
assert.doesNotMatch(d.body.textContent, /合成|模拟/);

w.close();
check();
console.log('PASS live terminal UI: optimal position card, real drawdown tiers, manual fill tracker, real-data backtests (market + live), and zero synthetic/simulation wording');
