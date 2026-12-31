// Offline validation panel. Keep scenario definitions in sync with research.py.
(() => {
  'use strict';
  const cache = new WeakMap();
  const key = (c) =>
    JSON.stringify([c.capital, c.slip, c.commission, c.risk, c.short, c.borrow, c.delay, c.symbols]);
  let current = null, panel = 'scenarios';

  // Match Python Random(307).randrange so identical return paths produce the
  // same resampled percentiles before and after editing the settings.
  function sampler(limit) {
    const a = new Uint32Array(624);
    const mix = (x, k) => Math.imul(x ^ (x >>> 30), k);
    a[0] = 19650218;
    for (let i = 1; i < 624; i++) a[i] = mix(a[i - 1], 1812433253) + i;
    let i = 1;
    for (const pass of [1, 2]) {
      for (let n = pass === 1 ? 624 : 623; n > 0; n--) {
        a[i] = pass === 1
          ? (a[i] ^ mix(a[i - 1], 1664525)) + 307
          : (a[i] ^ mix(a[i - 1], 1566083941)) - i;
        if (++i === 624) {
          a[0] = a[623];
          i = 1;
        }
      }
    }
    a[0] = 0x80000000;
    i = 624;
    return () => {
      let x;
      do {
        if (i === 624) {
          for (let j = 0; j < 624; j++) {
            const z = (a[j] & 0x80000000) | (a[(j + 1) % 624] & 0x7fffffff);
            a[j] = a[(j + 397) % 624] ^ (z >>> 1) ^ (z & 1 ? 0x9908b0df : 0);
          }
          i = 0;
        }
        x = a[i++];
        x ^= x >>> 11;
        x ^= (x << 7) & 0x9d2c5680;
        x ^= (x << 15) & 0xefc60000;
        x ^= x >>> 18;
        x >>>= Math.clz32(limit);
      } while (x >= limit);
      return x;
    };
  }

  function resample(daily) {
    const m = daily.length, block = Math.min(5, m), n = 2000;
    const pick = sampler(m - block + 1), totals = [], drawdowns = [];
    for (let trial = 0; trial < n; trial++) {
      let nav = 1, peak = 1, worst = 0;
      for (let k = 0; k < m; k += block) {
        const start = pick();
        for (let j = 0; j < block && j + k < m; j++) {
          nav *= 1 + daily[start + j].ret;
          peak = Math.max(peak, nav);
          worst = Math.max(worst, 1 - nav / peak);
        }
      }
      totals.push(nav - 1);
      drawdowns.push(worst);
    }
    totals.sort((a, b) => a - b);
    drawdowns.sort((a, b) => a - b);
    return {
      n,
      block,
      lo: totals[n * .05],
      hi: totals[n * .95],
      dd95: drawdowns[n * .95],
      exceed: drawdowns.filter((x) => x > .1).length / n,
      loss: totals.filter((x) => x < 0).length / n,
    };
  }

  async function calculate(job) {
    const { t, c } = job;
    const yieldUI = async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
      if (job !== current) throw new Error('参数已切换');
    };
    await yieldUI();
    let last = performance.now();
    const run = async (changes, start, end) => {
      const e = new Engine(t, { ...c, ...changes }, start, end);
      while (e.step()) {
        if (e.index % 256 === 0 && performance.now() - last > 22) {
          await yieldUI();
          last = performance.now();
        }
      }
      return e;
    };
    const base = await run({}), m = metrics(base);
    const report = {
      config: c,
      daily: base.daily,
      trades: base.trades,
      scenarios: [{ label: '基准', ...m }],
      blocks: [],
      symbols: [],
    };
    summary(report);
    const stress = (n) => ({
      slip: Math.min(100, c.slip * n),
      commission: Math.min(50, c.commission * n),
    });
    const variants = [
      ['零价差滑点对照', { slip: 0 }],
      ['双倍摩擦', stress(2)],
      ['四倍摩擦', stress(4)],
      ['入场延迟 5 分钟', { delay: 1 }],
      ['双倍摩擦 + 延迟', { ...stress(2), delay: 1 }],
      [c.short ? '仅做多' : '允许做空', { short: !c.short }],
    ];
    const results = new Map([[key(c), m]]);
    for (const [label, changes] of variants) {
      $('explain').textContent = '正在计算成本与延迟情景 · ' + label;
      const k = key({ ...c, ...changes });
      if (!results.has(k)) results.set(k, metrics(await run(changes)));
      report.scenarios.push({ label, ...results.get(k) });
    }
    $('explain').textContent = '正在验证不同时间段的表现…';
    report.development = metrics(await run({}, 20, t.split));
    for (let start = t.split; start < t.days.length; start += 20) {
      report.blocks.push(metrics(await run({}, start, Math.min(start + 20, t.days.length))));
    }
    for (const symbol of c.symbols.length ? c.symbols : t.symbols) {
      $('explain').textContent = '正在单独验证 ' + symbol + '…';
      const params = { symbols: [symbol] };
      report.symbols.push({
        symbol,
        ...(results.get(key({ ...c, ...params })) || metrics(await run(params))),
      });
    }
    const b = report.bootstrap = resample(report.daily);
    report.checks = [
      ['样本外 ≥ 252 日且 ≥ 200 笔', m.days >= 252 && m.trades >= 200],
      ['净期望 > 0 且年化夏普 ≥ 1', m.pnl > 0 && m.sharpe >= 1],
      ['基准最大回撤 < 6% 且未触发组合熔断', m.mdd < .06 && !m.halted],
      ['双倍摩擦叠加延迟后仍盈利', report.scenarios[5].pnl > 0],
      ['重采样收益第 5 百分位 > 0，回撤第 95 百分位 < 10%', b.lo > 0 && b.dd95 < .1],
      ['独立实时模拟、审核数据与券商实测通过', false],
    ];
    return report;
  }

  function summary(r) {
    const m = r.scenarios[0], capital = r.config.capital;
    const stats = [
      ['净收益率', pct(m.total), tone(m.total)],
      ['最大回撤', pct(m.mdd), tone(-m.mdd)],
      ['年化夏普', num(m.sharpe), tone(m.sharpe)],
      ['交易胜率', pct(m.win)],
      ['平均盈亏比', num(m.payoff)],
      ['每笔净期望', money(m.expectancy), tone(m.expectancy)],
    ];
    $('labSummary').innerHTML = stats.map(([label, value, color]) =>
      '<div><small>' + label + '</small><strong class="' + (color || '') + '">' + value +
      '</strong></div>'
    ).join('');
    let peak = capital;
    const curve = r.daily.map(({ day, nav }) => {
      peak = Math.max(peak, nav);
      return [day, nav, 1 - nav / peak];
    });
    $('labline').parentElement.hidden = false;
    drawLine('labline', curve, capital);
    $('labNote').textContent = m.start + ' 至 ' + m.end + ' · ' + m.days + ' 日 · ' + m.trades +
      ' 笔 · 净盈亏 ' + money(m.pnl) + ' · 曲线按日收盘，最大回撤按 5 分钟计算';
    $('labExport').disabled = !r.trades.length;
    $('labExport').onclick = () =>
      downloadRows('alpha-printer-' + m.start + '-' + m.end + '.csv', r.trades);
  }

  function matrix(r) {
    const tab = panel, blocks = tab === 'blocks', scenarios = tab === 'scenarios';
    const headers = [
      scenarios ? '测试情景' : blocks ? '起止日期' : '股票',
      '净盈亏',
      '收益率',
      '最大回撤',
      '年化夏普',
      '交易笔数',
      '胜率',
      '盈亏比',
      '每笔净期望',
      '费用含借券',
      '滑点含价差',
    ];
    const table = $('matrix');
    table.replaceChildren();
    const head = table.createTHead().insertRow(), body = table.createTBody();
    for (const title of headers) {
      const th = document.createElement('th');
      th.textContent = title;
      head.append(th);
    }
    for (const m of r[tab]) {
      const label = scenarios ? m.label : blocks ? m.start + ' 至 ' + m.end : m.symbol;
      const row = body.insertRow();
      const values = [
        label,
        money(m.pnl),
        pct(m.total),
        pct(m.mdd),
        num(m.sharpe),
        m.trades,
        pct(m.win),
        num(m.payoff),
        money(m.expectancy),
        money(m.fees),
        money(m.impact),
      ];
      for (const text of values) row.insertCell().textContent = text;
      row.cells[1].className = row.cells[2].className = tone(m.pnl);
    }
    const dev = r.development;
    $('explain').textContent = scenarios
      ? '摩擦倍数同时调整单边滑点和每单佣金，分别封顶 100 bp 和 50 美元。延迟情景固定比次根开盘晚 5 分钟，覆盖当前的延迟设置。所有净收益均已扣费。'
      : blocks
      ? '开发期 ' + dev.start + ' 至 ' + dev.end + '，净收益率 ' + pct(dev.total) +
        '。此后每 20 个交易日独立重置资金、仓位和风控，末段可能不足 20 日。分段收益不能直接相加。'
      : '每行只允许该股票开仓，市场广度仍按整个样本计算。各行独立使用全额初始资金。事后挑选盈利股票会引入选择偏差。';
    for (const b of $('panels').querySelectorAll('button')) {
      b.classList.toggle('on', b.dataset.panel === tab);
      b.setAttribute('aria-pressed', String(b.dataset.panel === tab));
    }
    table.parentElement.scrollTop = table.parentElement.scrollLeft = 0;
  }

  function item(target, label, value, color = '') {
    const row = document.createElement('div');
    row.className = 'row item';
    const name = document.createElement('span'), stat = document.createElement('strong');
    name.textContent = label;
    stat.textContent = value;
    stat.className = color;
    row.append(name, stat);
    $(target).append(row);
  }

  function tests(r) {
    const b = r.bootstrap;
    $('boot').replaceChildren();
    item('boot', '累计收益第 5 百分位', pct(b.lo), tone(b.lo));
    item('boot', '累计收益第 95 百分位', pct(b.hi), tone(b.hi));
    item('boot', '日收盘回撤第 95 百分位', pct(b.dd95), b.dd95 >= .1 ? 'red' : '');
    item('boot', '日收盘回撤超过 10% 的路径占比', pct(b.exceed));
    item('boot', '期末亏损的路径占比', pct(b.loss));
    const note = document.createElement('p');
    note.textContent = '按连续 ' + b.block + ' 日分块，重抽 ' + b.n.toLocaleString('zh-CN') +
      ' 条等长的历史日收益路径。未重算仓位与熔断，路径占比不能预测未来概率。' +
      (r.daily.length <= b.block ? '样本太短，只有一个可用区块。' : '');
    $('boot').append(note);
    $('checks').replaceChildren();
    for (const [label, pass] of r.checks) {
      item('checks', label, pass ? '通过' : '未通过', pass ? 'green' : 'red');
    }
    const caution = document.createElement('p');
    caution.textContent =
      '回测使用按时间留出的后段行情。反复查看结果再调参会使这段数据失去独立性，需用新行情复验。';
    $('checks').append(caution);
  }

  globalThis.renderLab = async function (tape, cfg) {
    const c = new Engine(tape, cfg).cfg;
    c.symbols = [...c.symbols];
    const k = key(c);
    if (current?.t === tape && current.k === k && current.busy) {
      // The original caller handles failures and cancellation after a setting change.
      return current.promise.catch(() => undefined);
    }
    const job = current = { t: tape, c, k, busy: false };
    if (!cache.has(tape)) cache.set(tape, new Map());
    const store = cache.get(tape);
    let r = tape.report && key(tape.report.config) === k ? tape.report : store.get(k);
    $('panels').onclick = (event) => {
      const name = event.target.closest('button')?.dataset.panel;
      if (!['scenarios', 'blocks', 'symbols'].includes(name)) return;
      panel = name;
      if (r) matrix(r);
      else {for (const b of $('panels').querySelectorAll('button')) {
          b.classList.toggle('on', b.dataset.panel === panel);
        }}
    };
    if (!r) {
      job.busy = true;
      $('labSummary').textContent = '正在按当前参数重算…';
      $('labline').parentElement.hidden = true;
      $('labExport').disabled = true;
      $('labExport').onclick = null;
      for (const id of ['matrix', 'labNote', 'explain', 'checks', 'boot']) $(id).replaceChildren();
      try {
        job.promise = calculate(job);
        r = await job.promise;
        if (current !== job) return;
        if (store.size >= 4) store.delete(store.keys().next().value);
        store.set(k, r);
      } catch (err) {
        if (current === job) $('explain').textContent = '回测中止，请检查行情与参数。' + err.message;
        return;
      } finally {
        job.busy = false;
      }
    } else summary(r);
    matrix(r);
    tests(r);
  };
})();
