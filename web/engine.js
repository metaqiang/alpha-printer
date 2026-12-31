// Browser mirror of engine.py. The tape contains validated regular sessions in
// New York time. Rows are [open, high, low, close, volume], without timestamps.
(() => {
  'use strict';
  const WARM = 20, BARS = 78;
  const { abs, min, max, floor, ceil } = Math;
  const refs = new WeakMap();
  const times = Array.from({ length: BARS + 1 }, (_, i) => {
    const m = 570 + 5 * i;
    return [floor(m / 60), m % 60].map((x) => String(x).padStart(2, '0')).join(':');
  });

  // Compensated addition matches Python's float sum for moving averages.
  function sum(xs) {
    let total = 0, correction = 0;
    for (const x of xs) {
      const t = total + x;
      correction += abs(total) >= abs(x) ? (total - t) + x : (x - t) + total;
      total = t;
    }
    return total + correction;
  }

  function round(x, n) {
    // toFixed rounds decimal ties away from zero. Python chooses the even digit.
    if (abs(x * 2 ** (n + 1)) % 2 === 1) {
      const scale = 10 ** n, k = floor(x * scale);
      return (k + abs(k % 2)) / scale;
    }
    return Number(x.toFixed(n));
  }

  function settings(cfg, tape) {
    const c = {
      capital: 50000,
      slip: 3,
      commission: 0,
      risk: .2,
      short: false,
      borrow: 5,
      delay: 0,
      symbols: [],
      ...cfg,
    };
    for (
      const [key, lo, hi] of [['capital', 1000, 1e7], ['slip', 0, 100], ['risk', .01, .25], [
        'commission',
        0,
        50,
      ], ['borrow', 0, 300]]
    ) {
      if (!Number.isFinite(c[key]) || c[key] < lo || c[key] > hi) {
        throw new Error(key + ' 请填写 ' + lo + ' 至 ' + hi + ' 之间的数字');
      }
    }
    if (typeof c.short !== 'boolean' || ![0, 1, 2].includes(c.delay)) {
      throw new Error('不支持的方向或延迟');
    }
    if (!Array.isArray(c.symbols) || c.symbols.some((s) => !tape.symbols.includes(s))) {
      throw new Error('所选股票缺少数据');
    }
    return c;
  }

  function volumeRefs(t, day) {
    if (!refs.has(t)) refs.set(t, new Map());
    const cache = refs.get(t);
    if (!cache.has(day)) {
      const values = {};
      for (const s of t.symbols) {
        const prior = t.data[s].slice(day - WARM, day);
        values[s] = Array.from({ length: BARS }, (_, i) => {
          if (i < 6) return 0;
          const v = prior.map((rows) => rows[i][4] + rows[i - 1][4]).sort((a, b) => a - b);
          return (v[9] + v[10]) / 2;
        });
      }
      cache.set(day, values);
    }
    return cache.get(day);
  }

  function charge(value, qty, sale, cfg) {
    return cfg.commission + (sale
      ? (ceil(value * .0000206 * 100) +
        ceil(min(qty * .000195, 9.79) * 100)) / 100
      : 0);
  }

  function hit({ side, stop, target }, [op, hi, lo]) {
    if (side * (op - stop) <= 0) return [op, '跳空止损'];
    if (side * (op - target) >= 0) return [target, '止盈'];
    if (side === 1 ? lo <= stop : hi >= stop) return [stop, '止损'];
    if (side === 1 ? hi >= target : lo <= target) return [target, '止盈'];
    return null;
  }

  function feature(rows, volume, i) {
    const b = rows[i], price = b[3];
    if (i < 6) return { price, msg: '构建区间', rv: null, direction: 0, score: 0 };
    const opening = rows.slice(1, 6);
    const top = max(...opening.map((x) => x[1])), base = min(...opening.map((x) => x[2]));
    const rv = volume ? (b[4] + rows[i - 1][4]) / volume : 0;
    const mid = sum(rows.slice(-6).map((x) => x[3])) / 6;
    const direction = price > top && price > mid ? 1 : price < base && price < mid ? -1 : 0;
    const fraction = min(.02, max(.006, (top - base) / price * .65));
    const score = min(3, rv) * abs(price - mid) / (price * fraction);
    return { price, rv, direction, score, fraction, top, base, mid, msg: '区间内' };
  }

  class Engine {
    constructor(tape, cfg = {}, start = tape.split, end = tape.days.length) {
      this.tape = tape;
      this.cfg = settings(cfg, tape);
      this.start = start ?? tape.split;
      this.end = end ?? tape.days.length;
      if (
        !Number.isInteger(this.start) || !Number.isInteger(this.end) ||
        this.start < WARM || this.start >= this.end || this.end > tape.days.length
      ) {
        throw new Error('回放区间无效');
      }
      this.universe = new Set(this.cfg.symbols.length ? this.cfg.symbols : tape.symbols);
      this.cash =
        this.nav =
        this.peak =
        this.open_nav =
          this.cfg.capital;
      this.dd =
        this.maxdd =
        this.fees =
        this.slippage =
        this.index =
        this.taken =
          0;
      this.n = (this.end - this.start) * BARS;
      this.position = this.pending = this.exit_next = null;
      this.manual =
        this.frozen =
        this.halted =
        this.daily_halt =
          false;
      this.seen = new Set();
      this.last = {};
      this.history = Object.fromEntries(tape.symbols.map((s) => [s, []]));
      for (const key of ['events', 'trades', 'daily', 'curve', 'decisions', 'rejections']) {
        this[key] = [];
      }
      this.day = tape.days[this.start];
      this.clock = this.day + ' 09:30';
      this.note = '等待开盘';
    }

    get waiting() {
      return !!this.pending && !this.pending.approved;
    }
    get done() {
      return this.index >= this.n;
    }

    decide(yes) {
      if (!this.waiting) throw new Error('当前没有待确认的信号');
      this.decisions.push([this.index, yes ? 'accept' : 'skip']);
      if (yes) {
        this.pending.approved = true;
        this.note = '已确认，等待下一根开盘';
      } else {
        this.note = '已跳过 ' + this.pending.symbol;
        this.pending = null;
      }
    }

    pause_entries() {
      this.frozen = true;
      this.pending = null;
      this.note = '已停止新开仓，保护性退出继续有效';
    }

    _scan(i, volumes) {
      const symbols = this.tape.symbols, state = this.last = {};
      for (const s of symbols) state[s] = feature(this.history[s], volumes[s][i], i);
      if (i < 6) {
        this.note = '观察 09:35–10:00 区间';
        return;
      }
      const up = symbols.filter((s) => state[s].price > state[s].mid).length / symbols.length;
      const down = symbols.filter((s) => state[s].price < state[s].mid).length / symbols.length;
      let best = null;
      for (const s of symbols) {
        const x = state[s], side = x.direction;
        if (!this.universe.has(s)) x.msg = '仅观察';
        else if (i >= 60) x.msg = '停止入场';
        else if (this.seen.has(s)) x.msg = '已触发';
        else if (side === -1 && !this.cfg.short) x.msg = '空头关闭';
        else if (!side) continue;
        else if (x.rv < 1.2) x.msg = '量能不足';
        else if ((side > 0 ? up : down) < .55) x.msg = '广度不足';
        else {
          x.msg = side === 1 ? '向上突破' : '向下突破';
          if (!best || x.score > state[best].score || (x.score === state[best].score && s > best)) {
            best = s;
          }
        }
      }
      if (this.position) {
        state[this.position.symbol].msg = '持仓中';
        this.note = '持仓监控 · 止盈止损有效';
      } else if (this.halted || this.daily_halt || this.frozen) {
        this.note = this.halted ? '组合熔断' : this.daily_halt ? '日内熔断' : '禁止新开仓';
      } else if (this.pending) this.note = '等待模拟成交';
      else if (this.taken >= 3) this.note = '今日笔数达到上限';
      else if (best) {
        const { fraction, direction: side, price, rv } = state[best], c = this.cfg;
        this.seen.add(best);
        const scale = this.dd >= .04 ? .5 : 1;
        const unit = price * 1.005 * (fraction + 2 * c.slip / 10000 + .00003 +
              (side === -1 ? c.borrow / 36000 : 0)) + .000195;
        const budget = this.nav * c.risk / 100 * scale;
        const qty = floor(
          min((budget - 2 * c.commission - .02) / unit, this.nav * .2 * scale / (price * 1.005)),
        );
        if (qty < 1) {
          this.note = '风险预算不足一股';
          return;
        }
        this.pending = {
          symbol: best,
          side,
          qty,
          reference: price,
          limit: price * (1 + side * .005),
          fraction,
          stop: price * (1 - side * fraction),
          target: price * (1 + side * fraction * 1.8),
          rv,
          breadth: round(side === 1 ? up : down, 3),
          signal: this.clock,
          due: this.index + 1 + c.delay,
          approved: !this.manual,
        };
        this.note = best + ' · ' + (this.manual ? '等待跟单确认' : '下一根开盘模拟成交');
      } else this.note = i < 60 ? '等待放量突破' : '不再新开仓';
    }

    _enter(p, quote, stamp) {
      const { side, symbol, fraction } = p, c = this.cfg;
      const price = quote * (1 + side * c.slip / 10000);
      if (side * (price - p.limit) > 0) {
        this.rejections.push({ symbol, at: stamp, limit: p.limit, price, reason: '超出预设限价' });
        return;
      }
      const qty = p.qty;
      if (qty < 1) return;
      let cost = charge(price * qty, qty, side < 0, c);
      if (side < 0) cost += price * qty * c.borrow / 36000;
      this.cash -= side * price * qty + cost;
      this.fees += cost;
      this.slippage += abs(price - quote) * qty;
      this.position = {
        ...p,
        entry: price,
        opened: stamp,
        entry_fee: cost,
        qty,
        stop: price * (1 - side * fraction),
        target: price * (1 + side * 1.8 * fraction),
      };
      this.events.push({
        at: stamp,
        symbol,
        action: side > 0 ? '买入' : '卖空',
        qty,
        price,
        cost,
        pnl: null,
        reason: '区间突破',
        bar: this.index,
      });
      this.taken++;
    }

    _exit(quote, stamp, reason) {
      const p = this.position, { symbol, side, qty } = p;
      const price = quote * (1 - side * this.cfg.slip / 10000);
      const cost = charge(price * qty, qty, side > 0, this.cfg);
      this.cash += side * price * qty - cost;
      this.fees += cost;
      this.slippage += abs(price - quote) * qty;
      const pnl = side * (price - p.entry) * qty - cost - p.entry_fee;
      this.trades.push({ ...p, exited: stamp, exit: price, pnl, reason, exit_fee: cost });
      this.events.push({
        at: stamp,
        symbol,
        action: side > 0 ? '卖出' : '回补',
        qty,
        price,
        cost,
        pnl,
        reason,
        bar: this.index,
      });
      this.position = this.exit_next = null;
    }

    step() {
      if (this.done || this.waiting) return false;
      const i = this.index % BARS, d = this.start + floor(this.index / BARS);
      const t = this.tape;
      this.day = t.days[d];
      if (i === 0) {
        if (this.eligibility) this.universe = new Set(this.eligibility.get(this.day) || []);
        if (this.position || this.pending) throw new Error('存在跨日未结交易');
        this.taken = 0;
        this.daily_halt = false;
        this.open_nav = this.nav;
        this.history = Object.fromEntries(t.symbols.map((s) => [s, []]));
        this.seen.clear();
      }
      const row = (s) => t.data[s][d][i];
      const stamp = this.day + ' ' + times[i];
      this.clock = this.day + ' ' + times[i + 1];
      if (this.position && (this.exit_next || i >= 76)) {
        this._exit(row(this.position.symbol)[0], stamp, this.exit_next || '尾盘清仓');
      }
      if (this.pending && this.index >= this.pending.due) {
        const p = this.pending;
        this.pending = null;
        if (!(this.halted || this.daily_halt || this.frozen)) this._enter(p, row(p.symbol)[0], stamp);
      }
      if (this.position) {
        const outcome = hit(this.position, row(this.position.symbol));
        if (outcome) this._exit(outcome[0], stamp, outcome[1]);
      }
      for (const s of t.symbols) this.history[s].push(row(s));
      this.nav = this.cash;
      if (this.position) {
        const p = this.position;
        p.mark = row(p.symbol)[3];
        p.floating = p.side * p.qty * (p.mark - p.entry) - p.entry_fee;
        this.nav += p.side * p.qty * p.mark;
      }
      this.peak = max(this.peak, this.nav);
      this.dd = 1 - this.nav / this.peak;
      this.maxdd = max(this.maxdd, this.dd);
      this.daily_halt ||= this.nav <= this.open_nav * .9925;
      this.halted ||= this.dd >= .06;
      if (this.halted || this.daily_halt) {
        this.pending = null;
        if (this.position) this.exit_next = '风险熔断';
      }
      this._scan(i, volumeRefs(t, d));
      if (i === 77) {
        if (this.position) throw new Error('尾盘仍有持仓');
        this.daily.push({ day: this.day, nav: this.nav, ret: this.nav / this.open_nav - 1 });
      }
      this.curve.push([this.clock, round(this.nav, 4), round(this.dd, 7)]);
      this.index++;
      if (this.done) this.note = '回放完成';
      return true;
    }

    run() {
      while (this.step()) { /* stop at manual confirmation or the last bar */ }
      return this;
    }
  }

  function metrics(eng) {
    const pnls = eng.trades.map((t) => t.pnl);
    const wins = pnls.filter((x) => x > 0), losses = pnls.filter((x) => x < 0).map(abs);
    const r = eng.daily.map((d) => d.ret);
    const mean = (xs) => sum(xs) / xs.length;
    const avg = r.length ? mean(r) : 0;
    const sd = r.length > 1 && r.some((x) => x !== r[0])
      ? Math.sqrt(sum(r.map((x) => (x - avg) ** 2)) / (r.length - 1))
      : 0;
    return {
      pnl: eng.nav - eng.cfg.capital,
      total: eng.nav / eng.cfg.capital - 1,
      mdd: eng.maxdd,
      sharpe: sd ? avg / sd * Math.sqrt(252) : null,
      trades: pnls.length,
      win: pnls.length ? wins.length / pnls.length : null,
      payoff: losses.length && wins.length ? mean(wins) / mean(losses) : null,
      pf: losses.length ? sum(wins) / sum(losses) : null,
      expectancy: pnls.length ? mean(pnls) : null,
      fees: eng.fees,
      impact: eng.slippage,
      days: r.length,
      active: r.filter((x) => x !== 0).length,
      start: eng.tape.days[eng.start],
      end: eng.tape.days[eng.end - 1],
      halted: eng.halted,
    };
  }

  globalThis.Engine = Engine;
  globalThis.metrics = metrics;
})();
