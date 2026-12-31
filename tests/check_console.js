// Offline DOM test. Build once with python3 build.py. No browser or HTTP server.
// deno run --cached-only --unstable-detect-cjs --node-modules-dir=manual --allow-read --allow-env tests/check_console.js
// Supply an optional local path to the jsdom package as the first argument.
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';
const require = createRequire(import.meta.url);
const fallback = '/opt/homebrew/lib/node_modules/@steipete/summarize/node_modules/jsdom';
let moduleName = Deno.args.find((x) => !x.startsWith('--'));
if (!moduleName) {
  try {
    moduleName = require.resolve('jsdom');
  } catch {
    moduleName = fallback;
  }
}
const { JSDOM, VirtualConsole } = require(moduleName);
const read = (name) => Deno.readTextFileSync(new URL('../' + name, import.meta.url));
const packed = read('Alpha-Printer.html');
const payload = packed.match(/<script id="data" type="application\/json">([\s\S]*?)<\/script>/)[1];
const useBundle = Deno.args.includes('--bundle');
const markup = useBundle
  ? packed.replace(payload, '').replace(/<script>[\s\S]*?<\/script>/, '')
  : read('web/index.html');
const code = useBundle
  ? packed.match(/<script>([\s\S]*?)<\/script>/)[1]
  : ['engine', 'import', 'charts', 'lab', 'app'].map((name) => read('web/' + name + '.js')).join(
    '\n;\n',
  );

function makePage(saved = {}) {
  let tick, now = 0;
  const problems = [], frames = new Set();
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', (err) => problems.push(err.cause || err));
  const dom = new JSDOM(markup, {
    url: 'https://alpha-printer.invalid/',
    runScripts: 'outside-only',
    virtualConsole,
  });
  const w = dom.window, d = w.document;
  const id = (k) => d.getElementById(k);
  const text = (k) => id(k).textContent;
  const check = () => {
    if (problems.length) throw problems[0];
  };
  const click = (selector) => {
    const button = d.querySelector(selector);
    assert.ok(
      button && !button.disabled && !button.closest('[hidden]'),
      'Control unavailable: ' + selector,
    );
    button.click();
    check();
  };
  const page = (p) => {
    click('[data-page="' + p + '"]');
    assert.equal(id(p).hidden, false);
  };
  function reload() {
    w.dispatchEvent(new w.Event('pagehide'));
    check();
    const snap = {};
    for (const key of ['sessionStorage', 'localStorage']) snap[key] = Object.entries(w[key]);
    w.close();
    return makePage(snap);
  }
  for (const [name, items] of Object.entries(saved)) {
    for (const [k, v] of items) w[name].setItem(k, v);
  }
  w.scrollTo = () => {};
  w.HTMLElement.prototype.scrollIntoView = () => {};
  w.HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  w.HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  w.confirm = () => true;
  w.performance.now = () => now;
  w.requestAnimationFrame = (fn) => fn(now);
  w.setInterval = (fn) => {
    tick = fn;
    return 1;
  };
  w.clearInterval = () => {
    tick = null;
  };
  const step = () => {
    assert.ok(tick, 'clock not running');
    now += 250;
    tick();
    check();
  };
  const noop = () => {};
  w.HTMLCanvasElement.prototype.getBoundingClientRect = () => ({
    width: 800,
    height: 245,
    left: 0,
    top: 0,
  });
  w.HTMLCanvasElement.prototype.getContext = function () {
    const canvas = this;
    const methods = {
      measureText: (t) => ({ width: String(t).length * 6 }),
      createLinearGradient: () => ({ addColorStop: noop }),
      fillText(t, x, y) {
        assert.ok(Number.isFinite(x) && Number.isFinite(y));
        frames.add(canvas.id);
      },
    };
    return new Proxy(methods, { get: (obj, k) => obj[k] || noop });
  };
  id('data').textContent = payload;
  w.eval(code);
  check();
  return { w, d, id, text, click, check, page, step, frames, reload, stopped: () => !tick };
}

let p = makePage();
assert.ok(p.frames.has('line'));
assert.match(p.text('equity'), /\$[0-9,]+\.\d\d/);
assert.ok(p.d.querySelectorAll('#scan button').length > 1);
const before = p.text('time');
p.click('#start');
const startEquity = p.text('equity');
for (let i = 0; i < 12; i++) p.step();
assert.notEqual(p.text('time'), before);
assert.notEqual(p.text('equity'), startEquity);
p.click('#start');
assert.ok(p.stopped());
const paused = [p.text('time'), p.text('equity')];
p = p.reload();
assert.deepEqual([p.text('time'), p.text('equity')], paused);
assert.ok(p.stopped());
console.log('PASS initial chart, simulated clock, balance, pause and reload');

p.click('#reset');
p.click('[data-mode="manual"]');
p.click('#jump');
assert.ok(p.id('start').disabled && p.id('step').disabled);
const signal = p.text('intent');
assert.ok(signal.includes('股'));
p = p.reload();
assert.equal(p.text('intent'), signal);
p.click('#take');
assert.ok(p.id('intent').hidden);
assert.ok(p.d.querySelectorAll('#trades tr td').length >= 7);
const confirmed = [p.text('equity'), p.text('time'), p.text('trades')];
p = p.reload();
assert.deepEqual([p.text('equity'), p.text('time'), p.text('trades')], confirmed);
p.click('#jump');
p.click('#skip');
assert.ok(p.id('intent').hidden);
console.log('PASS manual wait, restore, confirm, restore fill, skip');

p.click('#reset');
p.click('[data-mode="auto"]');
p.page('risk');
p.click('#fault');
assert.ok(p.id('dataset').disabled);
p = p.reload();
for (const name of ['start', 'step', 'jump', 'reset', 'settings', 'dataset']) {
  assert.ok(p.id(name).disabled, 'Unlocked ' + name);
}
p.page('risk');
p.click('#cancelled');
p = p.reload();
assert.ok(p.id('start').disabled);
p.page('risk');
p.click('#unblock');
assert.ok(!p.id('start').disabled);
p.page('risk');
p.click('#fault');
p.click('#filled');
p.click('#unblock');
assert.ok(!p.id('start').disabled);
assert.ok(p.d.querySelectorAll('#trades tr td').length >= 7);
console.log('PASS timeout lock, reload, zero fill, explicit recovery and fill');

p.click('#reset');
p.page('signals');
p.click('#find');
assert.ok(p.frames.has('price'));
assert.match(p.text('signalInfo'), /股/);
p.page('lab');
assert.ok(p.frames.has('labline'));
const rows = () => p.d.querySelectorAll('#matrix tbody tr').length;
assert.ok(rows() >= 7);
p.click('[data-panel="blocks"]');
assert.ok(rows() > 1);
p.click('[data-panel="symbols"]');
assert.equal(rows(), p.d.querySelectorAll('#scan button').length);
p.click('[data-panel="scenarios"]');
assert.ok(rows() >= 7);
assert.ok(p.text('checks').includes('未通过'));
p.page('desk');
p.click('#settings');
p.id('form').elements.capital.value = '17000';
p.click('#form button.main');
assert.match(p.text('seed'), /17,000/);
p.check();
p.w.close();
console.log('PASS signal chart, lab scenarios, windows, stocks, safety checks, settings');

p = makePage();
p.click('#theme');
assert.ok(p.d.documentElement.classList.contains('dark'));
p.click('[data-period="day"]');
assert.match(p.text('profit'), /当日/);
p.click('[data-traded]');
assert.ok(p.text('signalInfo').includes('组合实际模拟记录'));
p.page('desk');
p.click('[data-mode="manual"]');
p.click('#jump');
const cut = p.text('time').slice(0, 10);
p.page('signals');
assert.ok([...p.id('date').options].every((o) => o.disabled || o.textContent <= cut));
p.click('[data-page="lab"]');
assert.ok(p.id('lab').hidden, 'future outcomes shown before decision');
p.page('desk');
p.click('#skip');
p.click('#reset');
p.click('[data-mode="auto"]');
p.id('selection').value = 'strict';
p.id('selection').dispatchEvent(new p.w.Event('change'));
p.check();
assert.equal(p.id('selection').value, 'strict');
p.click('#jump');
assert.match(p.text('status'), /已结束/);
assert.match(p.text('equity'), /50,000.00/);
assert.equal(p.d.querySelectorAll('#trades button').length, 0);
p.page('lab');
assert.ok(p.text('alternatives').includes('严格滚动筛选'));
assert.ok(p.text('alternatives').includes('相对强度延续'));
p.page('desk');
p.id('dataset').value = 'sample';
p.id('dataset').dispatchEvent(new p.w.Event('change'));
p.check();
p.page('signals');
p.click('[data-watch="NVDA"]');
p.click('#find');
assert.match(p.text('chartTitle'), /NVDA/);
assert.match(p.text('signalInfo'), /信号/);
p.click('#pool input[value="NVDA"]');
p.click('#applyPool');
p.click('#jump');
p.click('#step');
assert.ok((p.text('trades') + p.text('position')).includes('NVDA'));
p.check();
p.w.close();
console.log(
  'PASS theme, period, fill replay, manual cutoff, strict cash, strategy comparison, NVDA selection',
);
