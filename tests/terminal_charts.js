// deno run --no-config --no-remote tests/terminal_charts.js
import '../terminal/charts.js';
import assert from 'node:assert/strict';

globalThis.devicePixelRatio = 2;
globalThis.requestAnimationFrame = cb => cb();
globalThis.ResizeObserver = class {
  constructor(cb) { this.cb = cb; }
  observe(canvas) {
    assert(!canvas.resize, 'duplicate observer');
    canvas.resize = this.cb;
  }
};

class Chart extends EventTarget {
  constructor() {
    super();
    this.bounds = {left: 60, top: 160, width: 900, height: 268};
    this.style = {};
    this.ops = [];
    this.context = new Proxy({}, {
      get: (obj, key) => obj[key] ?? ((...args) => {
        for (const v of args) if (typeof v === 'number') assert(Number.isFinite(v), key + ' invalid value ' + v);
        if (key === 'clearRect') this.ops = [];
        this.ops.push([key, ...args]);
        if (key === 'createLinearGradient') return {addColorStop() {}};
      })
    });
    this.listeners = new Set();
  }
  getContext() { return this.context; }
  getBoundingClientRect() { return this.bounds; }
  addEventListener(name, cb) {
    assert(!this.listeners.has(name), 'duplicate listener ' + name);
    this.listeners.add(name);
    super.addEventListener(name, cb);
  }
  points(name) { return this.ops.filter(op => op[0] === 'fillText' && op[1] === name); }
  has(text) { return this.ops.some(op => op[0] === 'fillText' && op[1].includes(text)); }
  fire(name, x, y) {
    this.dispatchEvent(Object.assign(new Event(name), {clientX: x + this.bounds.left, clientY: y + this.bounds.top}));
  }
}

const eq = new Chart(), tape = new Chart();
const {candles, equity} = globalThis.DeskCharts;
const date = '2025-05-16 ';
const at = i => date + new Date(Date.UTC(2025, 4, 16, 9, 30 + i * 5)).toISOString().slice(11,16);
const bars = Array.from({length: 78}, (_, i) => [at(i),100,101,99,100.5,500]);
const points = bars.map((_, i) => [at(i+1), 10000 + i, .001]);
const buy = {symbol:'MU', action:'买入', at:at(12), price:99.5, qty:26, reason:'区间突破', pnl:null};
const sell = {...buy, action:'卖出', at:at(21), price:100.3, reason:'<img src=x>', pnl:20.5};
const signal = {symbol:'MU', at:buy.at, side:1, price:100};
const missing = {...buy, at:'2025-05-15 10:30'};
const plan = {stop:99.1, target:100.9, entry:100};
const fills = [buy, sell, missing];

candles(tape, []);
equity(eq, [], [], 10000);
assert(tape.has('等待') && eq.has('等待'));
candles(tape, bars.slice(0,1));
assert(tape.has('100.50'));
equity(eq, points.slice(0,1), [], 10000);
assert(eq.has('$0.00'));
for (const step of [1,3,6]) {
  const input = bars.filter((_, i) => !(i%step));
  candles(tape, input, fills, plan, [signal]);
  assert.equal(tape.points('B').length, 1);
  assert.equal(tape.points('S').length, 1);
  assert(tape.has('止损'));
  const [, , x, y] = tape.points('B')[0];
  const signalX = tape.ops.find(op => op[0] === 'translate')[1];
  assert(signalX < x, 'signal assigned on bar close before the fill at next open');
  tape.fire('pointermove', x,y);
  assert(tape.has('26股') && tape.has('$99.50'));
  assert(tape.has(at(12)) && tape.has('成交量'));
  tape.fire('pointerleave', x,y);
  assert(!tape.has('26股'));
  candles(tape, input, [{...sell, at:at(78), reason:'嘉信成交'}]);
  assert.equal(tape.points('S').length, 1, 'closing auction belongs to last completed bar');
  candles(tape, input.slice(0,-1), [{...sell, at:at(78), reason:'嘉信成交'}]);
  assert(!tape.has('S'), 'missing final bar cannot inherit an auction execution');
}
candles(tape, bars, [{...buy, action:'卖空'}, {...sell, action:'回补'}]);
const [, , sx] = tape.points('S')[0];
const [, , bx, by] = tape.points('B')[0];
assert(sx < bx);
tape.fire('click', bx,by);
assert(tape.has('回补') && tape.has('<img src=x>') && tape.has('+$20.50'));
tape.fire('pointerleave', bx,by);

equity(eq, points, fills, 10000);
assert.equal(eq.points('MU').length, 2);
assert(eq.has('+$77.00') && eq.has('+$20.50'));
const [, , x, y] = eq.points('MU')[0];
eq.fire('pointermove', x,y);
assert(eq.has('26股') && eq.has(at(22)), 'fill mapped to ending NAV timestamp');
let selected;
eq.addEventListener('selectfill', e => {selected = e.detail;});
eq.fire('click', x,y);
assert.equal(selected, sell);
eq.fire('pointerleave', x,y);
assert(!eq.has('26股'));
eq.bounds.width = 0;
equity(eq, points, [buy], 10000);
eq.bounds.width = 330;
eq.resize();
assert.equal(eq.width, 660);
assert.equal(eq.points('B').length, 1);
for (const [w,h] of [[320,156],[144,87],[1024,400]]) {
  for (const chart of [tape,eq]) Object.assign(chart.bounds, {width:w,height:h});
  const flat = bars.map(([t]) => [t,1,1,1,1,0]);
  candles(tape,flat,fills);
  equity(eq,points.map(([t]) => [t,9999,0.0001]),fills,10000);
  assert(eq.has('−$1.00'));
}
console.log('DeskCharts tests passed');
