'use strict';
const $ = (id) => document.getElementById(id);
const fmt = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
function num(x) {
  return Number.isFinite(x) ? fmt.format(x) : '—';
}
function money(x) {
  return Number.isFinite(x) ? (x < 0 ? '−' : '') + '$' + num(Math.abs(x)) : '—';
}
function pct(x) {
  return Number.isFinite(x) ? num(x * 100) + '%' : '—';
}
function tone(x) {
  return x == null || x === 0 ? '' : x > 0 ? 'green' : 'red';
}
function signed(x) {
  return (x > 0 ? '+' : '') + money(x);
}
function downloadRows(name, rows) {
  if (!rows?.length) return toast('当前没有可导出的成交');
  const keys = Object.keys(rows[0]);
  const csv = [keys, ...rows.map((row) => keys.map((k) => row[k]))].map((r) =>
    r.map((v) => '"' + String(v ?? '').replaceAll('"', '""') + '"').join(',')
  ).join('\r\n');
  const url = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
const uiIcons = {
  play: 'M7 4l13 8-13 8V4Z',
  pause: 'M8 5v14M16 5v14',
  next: 'M5 5l11 7-11 7V5Zm14 0v14',
  lock: 'M5 11h14v10H5z M8 11V7a4 4 0 0 1 8 0v4 M12 15v2',
  settings: 'M3 6h9m4 0h5M3 12h3m4 0h11M3 18h11m4 0h3M12 4h4v4h-4zm-6 6h4v4H6zm8 6h4v4h-4z',
  reset: 'M3 11a9 9 0 1 1 2 7M3 4v7h7',
  down: 'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
  right: 'M8 5l7 7-7 7',
  plus: 'M5 12h14M12 5v14',
};
function icon(s) {
  return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' +
    uiIcons[s] + '"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach((el) => el.innerHTML = icon(el.dataset.icon));
let toastTimer;
function toast(msg) {
  $('toast').textContent = msg;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').hidden = true, 3600);
}
const { tapes, names } = JSON.parse($('data').textContent);
const BASE = {
  capital: 50000,
  risk: .20,
  slip: 3,
  commission: 0,
  delay: 0,
  borrow: 5,
  short: false,
  symbols: [],
};
const pages = { desk: '模拟交易', signals: '选股与信号', lab: '回测验证', risk: '风控与接管' };
const colors = {
  NVDA: '#518026',
  TSLA: '#c7454b',
  AAPL: '#434b56',
  QCOM: '#594dbb',
  AMD: '#b9512c',
  MSFT: '#177eb0',
  AVGO: '#b53453',
  GOOG: '#3866d0',
  META: '#2066bf',
};
const badge = (s) =>
  '<span class="symbol"><i style="--color:' + (colors[s] || '#276e75') + '">' + s.slice(0, 2) + '</i>' +
  s + '</span>';
const metric = (name, value, color = '') =>
  '<div><small>' + name + '</small><strong class="' + color + '">' + value + '</strong></div>';
const item = (a, b, c = '') =>
  '<div class="row item"><span>' + a + '</span><strong class="' + c + '">' + b + '</strong></div>';
let page = 'desk', key = Object.keys(tapes)[0], t = tapes[key], cfg = { ...BASE }, e, preview = null;
let strict = false,
  running = false,
  manual = false,
  period = 'all',
  ticker,
  dateIndex,
  runTimer,
  unknown = false,
  review = false;
let audit = [], decisions = [], lastSave = 0, stamp = 0, curStep = 0, dirty = false;
const STORAGE = 'alpha-printer.sim.v2';
function options() {
  $('dataset').innerHTML = Object.entries(tapes).map(([k, v]) =>
    '<option value="' + k + '">' + v.name + ' · ' + v.symbols.length + ' 只</option>'
  ).join('');
  $('dataset').value = key;
}
function log(text) {
  audit.unshift([e.clock, text]);
  audit.length = Math.min(audit.length, 100);
}
function store() {
  if (key === 'local') return;
  try {
    sessionStorage.setItem(
      STORAGE,
      JSON.stringify({
        key,
        fingerprint: t.fingerprint,
        cfg,
        index: e.index,
        manual,
        strict,
        unknown,
        review,
        audit,
        decisions,
        preview: !!preview,
      }),
    );
  } catch {
    if (!dirty) {
      toast('浏览器未提供本地存储，本次进度仅在当前页面保留');
      dirty = true;
    }
  }
}
function load() {
  try {
    const v = JSON.parse(sessionStorage.getItem(STORAGE));
    if (
      !v || !Object.hasOwn(tapes, v.key) || !tapes[v.key].fingerprint ||
      v.fingerprint !== tapes[v.key].fingerprint
    ) return false;
    if (
      !Array.isArray(v.audit) || v.audit.length > 100 ||
      !v.audit.every((x) => Array.isArray(x) && x.length === 2 && x.every((y) => typeof y === 'string'))
    ) throw Error();
    const panel = tapes[v.key], restored = newReplay(panel, v.cfg, v.strict === true);
    if (!Number.isInteger(v.index) || v.index < 0 || v.index > restored.n) return false;
    for (const [n, what] of v.decisions) {
      if (!Number.isInteger(n) || n < restored.index || n > v.index) throw Error();
      while (restored.index < n) if (!restored.step()) throw Error();
      applyOp(restored, what);
    }
    while (restored.index < v.index) if (!restored.step()) throw Error();
    if (v.unknown && !restored.waiting) throw Error();
    key = v.key;
    t = panel;
    e = restored;
    cfg = e.cfg;
    manual = e.manual;
    strict = e.strict;
    audit = v.audit;
    decisions = v.decisions;
    unknown = !!v.unknown;
    review = !!v.review;
    if (v.preview && v.index === 0) preview = prior();
    return true;
  } catch {
    toast('模拟存档不可读取，将创建新演练。独立账本不受影响。');
    return false;
  }
}
function applyOp(engine, action) {
  switch (action) {
    case 'auto':
      engine.manual = false;
      break;
    case 'manual':
      engine.manual = true;
      break;
    case 'allow':
      engine.frozen = false;
      break;
    case 'freeze':
      engine.pause_entries();
      break;
    case 'take':
      engine.decide(true);
      break;
    case 'pass':
      engine.decide(false);
      break;
    case 'hold':
      if (engine.pending) engine.pending.approved = false;
      break;
    case 'exit':
      if (engine.position) engine.exit_next = '手动平仓';
      break;
    default:
      throw Error('未知操作');
  }
}
function op(action, text) {
  applyOp(e, action);
  decisions.push([e.index, action]);
  if (text) log(text);
  store();
}
function newReplay(panel, params, useFilter) {
  const engine = new Engine(panel, params);
  engine.strict = useFilter;
  if (useFilter) {
    const windows = panel.experiments?.screen?.windows;
    if (!windows || params.short) throw Error('严格筛选仅适用于内置多头组合');
    engine.eligibility = new Map();
    for (const w of windows) {
      if (!(w.history_end < w.start)) throw Error('资格窗口日期异常');
      const list = w.eligible.filter((s) => engine.universe.has(s));
      for (let d = panel.days.indexOf(w.start); d <= panel.days.indexOf(w.end); d++) {
        engine.eligibility.set(panel.days[d], list);
      }
    }
  }
  return engine;
}
function prior() {
  return new Engine(t, cfg, Math.max(20, t.split - 20), t.split).run();
}
function fresh(show = true) {
  tradeContext = null;
  halt();
  e = newReplay(t, cfg, strict);
  audit = [];
  decisions = [];
  unknown = review = false;
  if (manual) op('manual');
  preview = show ? prior() : null;
  log('初始化模拟账户 ' + money(cfg.capital));
  store();
}
function okReset() {
  if (unknown || review) {
    toast('先完成故障核对与恢复');
    return false;
  }
  if (!e.index) return true;
  halt();
  render();
  return confirm('将重置当前模拟的资金、持仓与进度。需要保留明细请先导出。继续吗？');
}
function setTape(k) {
  key = k;
  t = tapes[k];
  strict = false;
  cfg = { ...cfg, symbols: [] };
  fresh();
  prepare();
  render();
}
function prepare() {
  tradeContext = null;
  delete $('scan').dataset.run;
  options();
  ticker = t.symbols.includes('NVDA') ? 'NVDA' : t.symbols[0];
  dateIndex = t.split;
  $('date').innerHTML = t.days.map((d, i) =>
    i < 20 ? '' : '<option value="' + i + '">' + d + '</option>'
  ).join('');
  $('source').textContent = t.note;
  $('pool').innerHTML = t.symbols.map((s) =>
    '<label class="check box"><input type="checkbox" value="' + s + '" ' +
    (cfg.symbols.includes(s) ? 'checked' : '') + '>' + s + '</label>'
  ).join('');
  updatePool();
}
function updatePool() {
  $('poolTip').textContent =
    (cfg.symbols.length
      ? '当前自选 · ' + cfg.symbols.join('、')
      : '当前自动扫描 ' + t.symbols.length + ' 只美股，允许空仓') +
    '。自选只限制入场范围，市场广度仍基于整个数据集。实盘合格标的 0 只。';
}
function halt() {
  clearInterval(runTimer);
  running = false;
}
function record() {
  if (performance.now() - lastSave > 1300 || !running) {
    store();
    lastSave = performance.now();
  }
}
function advance(count = 1, jump = false) {
  if (unknown || review) return;
  preview = null;
  const rejected = e.rejections.length, waiting = e.waiting;
  for (let i = 0; i < count; i++) {
    if (!e.step()) break;
    if (e.waiting || jump && e.pending) break;
  }
  if (e.done || e.waiting) {
    halt();
    log(e.done ? '模拟完成' : '等待确认 · ' + e.pending.symbol);
  }
  if (e.rejections.length > rejected) {
    const v = e.rejections.at(-1);
    log(v.symbol + ' 未成交 · ' + v.reason);
    toast(v.symbol + ' 未成交 · ' + v.reason);
  }
  record();
  render();
  if (!waiting && e.waiting && page === 'desk') {
    $('intent').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
}
function start() {
  if (unknown || review || e.waiting) return;
  if (e.done) {
    if (!okReset()) return;
    fresh(false);
  }
  halt();
  preview = null;
  running = true;
  log(e.index ? '继续模拟' : '启动模拟');
  store();
  stamp = performance.now();
  curStep = 0;
  runTimer = setInterval(() => {
    const now = performance.now();
    curStep += Math.min(.5, (now - stamp) / 1000) * Number($('speed').value);
    stamp = now;
    if (curStep >= 1) {
      const n = Math.floor(curStep);
      curStep -= n;
      try {
        advance(n);
      } catch (err) {
        halt();
        toast('回放停止 · ' + err.message);
        render();
      }
    }
  }, 70);
  render();
}
function go(p) {
  if (!Object.hasOwn(pages, p)) return;
  if (p === 'lab' && (e.waiting || unknown || review || (e.position && manual))) {
    return toast('手动决策期间隐藏完整回测，请先处理当前计划或持仓');
  }
  if (p === 'signals' && inReplay()) dateIndex = Math.min(dateIndex, t.days.indexOf(e.day));
  if (running && p !== 'desk') {
    halt();
    log('切换页面，时钟已暂停');
    store();
  }
  page = p;
  render();
  window.scrollTo(0, 0);
}
function render() {
  $('title').textContent = pages[page];
  const dates = t.days[t.split] + ' — ' + t.days.at(-1);
  $('subtitle').textContent = ({
    desk: '美股常规盘  /  5 分钟历史回放  /  ' + dates,
    signals: inReplay()
      ? '回放中  /  仅显示当前时钟及之前的行情'
      : '单股独立复盘  /  显示完整历史交易日，含后续行情',
    lab: '区间突破 · 样本外  /  ' + dates + '  /  不含手动干预',
    risk: '模拟账户  /  10% 为回撤目标，跳空等风险可能导致超限',
  })[page];
  document.querySelectorAll('[data-page]').forEach((btn) =>
    btn.classList.toggle('on', btn.dataset.page === page)
  );
  for (const p of Object.keys(pages)) $(p).hidden = page !== p;
  $('alert').hidden =
    !(unknown || review || e.halted || e.daily_halt || e.waiting && page !== 'desk' || e.frozen);
  $('alert').textContent = unknown
    ? '委托回报未知，模拟账户已冻结。请到「风控与接管」核对，禁止重复下单。'
    : review
    ? '核对结束，请到「风控与接管」手动恢复。'
    : e.halted
    ? '触发 6% 组合熔断。停止新开仓，剩余持仓下一根退出。'
    : e.daily_halt
    ? '触发 0.75% 日内熔断，今日停止开仓。'
    : e.frozen
    ? '已停止开仓，保护性退出仍然有效。'
    : '待确认的入场计划，请回到模拟交易。';
  $('selection').value = strict ? 'strict' : 'research';
  $('selection').disabled = unknown || review || cfg.short || !t.experiments?.screen;
  $('selection').title = $('selection').disabled
    ? '严格模式仅支持内置做多样本'
    : '滚动筛选仅使用每个窗口以前的数据';
  $('settings').disabled = $('dataset').disabled = unknown || review;
  if (page === 'desk') desk();
  if (page === 'signals') signals();
  if (page === 'risk') risk();
  if (page === 'lab') {
    renderLab(t, cfg);
    alternatives();
  }
}
let lastTable, lastCount, tradeContext = null;
function spark(rows) {
  if (!rows || rows.length < 2) return '<span class="spark"></span>';
  const prices = rows.map((b) => b[3]),
    bottom = Math.min(...prices),
    span = Math.max(.001, Math.max(...prices) - bottom);
  const path = prices.map((p, i) =>
    (i ? 'L' : 'M') + (i * 52 / (prices.length - 1)).toFixed(1) + ' ' +
    (23 - 20 * (p - bottom) / span).toFixed(1)
  ).join(' ');
  return '<svg aria-hidden="true" class="spark ' + tone(prices.at(-1) - prices[0]) +
    '" width="52" height="26" viewBox="0 0 52 26"><path fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.35" d="' +
    path + '"/></svg>';
}
function updateScan(a) {
  if ($('scan').dataset.run !== key) {
    $('scan').dataset.run = key;
    $('scan').innerHTML = t.symbols.map((s) =>
      '<button class="ticker" data-stock="' + s + '">' + badge(s) +
      '<span class="sparkbox"></span><span></span><small></small></button>'
    ).join('');
  }
  for (const b of $('scan').children) {
    const s = b.dataset.stock, v = a.last[s];
    b.children[1].innerHTML = spark(a.history[s]);
    b.children[2].textContent = num(v?.price);
    b.children[3].textContent = v?.msg || '待开盘';
  }
}
function desk() {
  const a = preview || e, p = a.position;
  let from = 0;
  if (period !== 'all') from = Math.max(0, (Math.ceil(a.index / 78) - (period === 'day' ? 1 : 5)) * 78);
  const opening = from ? a.curve[from - 1][1] : cfg.capital;
  const delta = a.nav - opening,
    label = period === 'day' ? '当日' : period === 'week' ? '近 5 日' : '累计';
  $('navLabel').textContent = preview ? '历史预览 · 截至 ' + a.day + ' · USD' : '模拟账户净值 · USD';
  $('equity').textContent = money(a.nav);
  $('profit').textContent = label + ' ' + signed(delta) + '  (' + (delta > 0 ? '+' : '') +
    pct(delta / opening) + ')';
  $('profit').className = tone(delta);
  $('accountCaption').textContent = preview
    ? '上期 ' + a.daily.length + ' 日回测，启动后从 ' + money(cfg.capital) + ' 重新记账。'
    : '当前回撤 ' + pct(a.dd) + '　·　累计费用 ' + money(a.fees) + '　·　估算滑点 ' + money(a.slippage);
  const visible = a.curve.slice(from);
  visible.unshift([t.days[a.start + from / 78] + ' 09:30', opening, from ? a.curve[from - 1][2] : 0]);
  drawLine('line', visible, opening);
  $('accountStats').innerHTML = metric('现金余额', money(a.cash)) +
    metric('持仓浮盈亏', signed(p?.floating || 0), tone(p?.floating || 0)) +
    metric('当日盈亏', signed(a.nav - a.open_nav), tone(a.nav - a.open_nav)) +
    metric('最大回撤', pct(a.maxdd), a.maxdd >= .04 ? 'red' : '');
  $('time').innerHTML = e.clock + ' <small>ET</small>';
  $('status').textContent = unknown
    ? '待核对'
    : review
    ? '待恢复'
    : e.waiting
    ? '待确认'
    : running
    ? '运行中'
    : e.done
    ? '已结束'
    : e.index
    ? '已暂停'
    : '待启动';
  $('status').className = 'pill ' + (unknown || review || e.waiting ? 'bad' : running ? 'active' : '');
  $('days').textContent = '交易日 ' + Math.max(1, Math.ceil(e.index / 78)) + ' / ' + (e.end - e.start);
  $('progress').textContent = (100 * e.index / e.n).toFixed(1) + '%';
  $('bar').style.width = 100 * e.index / e.n + '%';
  $('seed').textContent = money(cfg.capital);
  $('start').innerHTML = icon(running ? 'pause' : 'play') +
    (running
      ? '暂停模拟'
      : e.waiting
      ? '等待核对计划'
      : e.done
      ? '重新模拟'
      : e.index
      ? '继续模拟'
      : '启动模拟');
  $('start').disabled = unknown || review || e.waiting;
  $('step').disabled = $('jump').disabled = running || e.done || e.waiting || unknown || review;
  $('reset').disabled = unknown || review;
  document.querySelectorAll('[data-mode]').forEach((btn) => {
    btn.classList.toggle('on', manual === (btn.dataset.mode === 'manual'));
    btn.disabled = unknown || review || e.waiting;
  });
  const panel = $('intent'), q = e.pending;
  panel.hidden = !e.waiting || unknown || review;
  if (!panel.hidden) {
    panel.innerHTML = '<article><div class="row"><h3>' + badge(q.symbol) + ' ' +
      (q.side === 1 ? '模拟买入' : '模拟卖空') + ' ' + q.qty + ' 股</h3><span>' + q.signal +
      ' ET · 量比 ' + num(q.rv) + '× · 同向 ' + pct(q.breadth) +
      '</span></div><div class="row wraprow"><p>参考 ' + money(q.reference) + '　预计止损 ' +
      money(q.stop) + '　预计止盈 ' + money(q.target) + '<br>按后续开盘价模拟，单向限价 ' +
      money(q.limit) + '，保护价按成交重算。</p><div class="tools">' + (e.waiting
        ? '<button id="skip">跳过</button><button class="main" id="take">确认跟单</button>'
        : '<span class="pill active">等待模拟撮合</span>') +
      '</div></div></article>';
    if (e.waiting) {
      $('skip').onclick = () => {
        op('pass', '跳过 ' + q.symbol);
        render();
      };
      $('take').onclick = () => {
        op('take', '确认 ' + q.symbol);
        advance(q.due - e.index + 1);
      };
    }
  }
  $('accountTitle').textContent = preview
    ? '上期成交预览'
    : ('持仓与成交 · ' + e.trades.length + ' 笔已平仓');
  $('position').innerHTML = p
    ? '<div class="position">' + badge(p.symbol) + metric(p.side > 0 ? '多头' : '空头', p.qty + ' 股') +
      metric('开仓价', money(p.entry)) + metric('现价', money(p.mark)) +
      metric('止损', money(p.stop), 'red') + metric('止盈', money(p.target), 'green') + '</div>'
    : '';
  $('export').disabled = !a.events.length;
  if (lastTable !== a || lastCount !== a.events.length || !a.events.length) {
    $('trades').innerHTML = a.events.slice(-80).reverse().map((v) =>
      '<tr><td>' + v.at + '</td><td><button class="link" data-traded="' + v.symbol + '" data-at="' +
      v.at.slice(0, 10) + '">' + v.symbol + '</button></td><td class="' +
      (['买入', '回补'].includes(v.action) ? 'green' : 'red') + '">' + v.action + '</td><td>' + v.qty +
      '</td><td>' + num(v.price) + '</td><td class="' + tone(v.pnl) + '">' +
      (v.pnl == null ? '—' : signed(v.pnl)) + '</td><td>' + v.reason + '</td></tr>'
    ).join('') ||
      '<tr><td class="empty" colspan="7">' + (e.index ? e.note : '启动模拟后，这里会记录每笔成交') +
        '</td></tr>';
  }
  lastTable = a;
  lastCount = a.events.length;
  updateScan(a);
  $('note').textContent = strict
    ? '严格筛选 · 当前 ' + (e.eligibility.get(e.day) || []).length + ' 只合格，若无信号则持有现金。'
    : preview
    ? '当前预览截至 ' + a.day + '。启动后用初始资金重新记账。'
    : e.note + ' · ' + (cfg.short ? '多空' : '仅做多') + ' · 实盘未准入';
}
function inReplay() {
  return !!(e.index && !e.done);
}
function lastDate() {
  return inReplay() ? t.days.indexOf(e.day) : t.days.length - 1;
}
function daySize(d) {
  return inReplay() && d === lastDate() ? ((e.index - 1) % 78 + 1) : 78;
}
function oneDay(s, d) {
  const sim = new Engine(t, { ...cfg, symbols: [s] }, d, d + 1);
  for (let i = 0, n = daySize(d); i < n; i++) sim.step();
  return sim;
}
function findSignal(includeToday = false) {
  tradeContext = null;
  const length = lastDate() + 1 - 20;
  for (let i = 0; i < length; i++) {
    const k = 20 + (dateIndex - 20 + i + (includeToday ? 0 : 1)) % length;
    if (oneDay(ticker, k).events.length) {
      dateIndex = k;
      return true;
    }
  }
  toast('当前参数下，这只股票没有模拟入场记录');
  return false;
}
function signals() {
  dateIndex = Math.min(dateIndex, lastDate());
  const size = daySize(dateIndex);
  const model = oneDay(ticker, dateIndex),
    bars = t.data[ticker][dateIndex].slice(0, size),
    tr = model.trades[0];
  for (const option of $('date').options) {
    option.hidden = option.disabled = Number(option.value) > lastDate();
  }
  $('date').value = String(dateIndex);
  $('prev').disabled = dateIndex === 20;
  $('next').disabled = dateIndex === lastDate();
  $('watch').innerHTML = t.symbols.map((s) => {
    const rows = t.data[s][dateIndex].slice(0, size),
      price = rows.at(-1)[3],
      ret = price / rows[0][0] - 1;
    return '<button class="ticker ' + (s === ticker ? 'on' : '') + '" data-watch="' + s + '">' +
      badge(s) + '<span>' + num(price) + '</span><small class="' + tone(ret) + '">' + pct(ret) +
      '</small></button>';
  }).join('');
  $('watchExplain').textContent = t.days[dateIndex] +
    (size < 78
      ? ' · 截至 ' + e.clock.slice(-5) + ' 的价格及相对开盘涨跌。'
      : ' · 收盘价及相对当日开盘涨跌。') +
    (dateIndex < t.split ? '开发期' : '样本外') + '，仅历史复盘。';
  $('chartTitle').innerHTML = badge(ticker) + ' <small>' + names[ticker] + '</small>';
  const high = Math.max(...bars.map((b) => b[1])), low = Math.min(...bars.map((b) => b[2]));
  $('ohlc').textContent = '开 ' + num(bars[0][0]) + '　高 ' + num(high) + '　低 ' + num(low) + '　收 ' +
    num(bars.at(-1)[3]);
  const source = preview || e,
    actual = tradeContext && tradeContext.s === ticker && tradeContext.d === dateIndex;
  const fills = actual
    ? source.events.filter((v) => v.symbol === ticker && v.at.startsWith(t.days[dateIndex]))
    : model.events;
  drawCandles('price', bars, fills);
  $('signalInfo').innerHTML = tr
    ? '<strong>' + tr.signal.slice(-5) + ' ' + (tr.side > 0 ? '做多' : '做空') + '信号</strong>　量比 ' +
      num(tr.rv) + '×，同向占比 ' + pct(tr.breadth) + '。' + tr.opened.slice(-5) + ' 模拟成交 ' +
      tr.qty + ' 股 × ' + money(tr.entry) + '。<br>止损 ' + money(tr.stop) + '　止盈 ' +
      money(tr.target) + '　' + tr.exited.slice(-5) + ' ' + tr.reason + ' ' + money(tr.exit) +
      '　<b class="' + tone(tr.pnl) + '">' + signed(tr.pnl) + '</b>'
    : '当日无模拟成交。要求收盘突破 09:35–10:00 区间、量比 ≥ 1.2、同向广度 ≥ 55%，且通过仓位与方向限制。';
  if (size < 78) {
    const live = model.position || model.pending;
    $('signalInfo').textContent = live
      ? live.symbol + ' · ' + model.note + ' · 止损 ' + money(live.stop) + ' · 止盈 ' +
        money(live.target)
      : tr
      ? '已退出 · ' + tr.reason + ' · 净损益 ' + signed(tr.pnl)
      : '截至模拟时钟尚无成交。仅显示已完成的 K 线。';
  }
  $('signalInfo').innerHTML +=
    '<small>区间突破研究模式，按单股和初始资金独立复盘，未计组合占仓。盘中触发时间标至所在 K 线，不能精确到分钟。禁止追随历史价格下单。</small>';
  if (actual) {
    $('signalInfo').innerHTML = '<strong>组合实际模拟记录</strong>　' + fills.map((v) =>
      v.at.slice(-5) + ' ' + v.action + ' ' + v.qty + ' 股 × ' + money(v.price) +
      (v.pnl != null ? '　' + signed(v.pnl) : '')
    ).join('　→　') +
      '<small>已计入当时的仓位和人工决策。选择其他日期或股票可切回单股独立复盘。</small>';
  }
  updatePool();
}
function risk() {
  $('guard').textContent = unknown
    ? '已冻结'
    : review
    ? '待恢复'
    : e.halted
    ? '熔断中'
    : e.frozen
    ? '暂停开仓'
    : e.daily_halt
    ? '日内暂停'
    : '监控中';
  $('limits').innerHTML = item('当前回撤 / 最大回撤', pct(e.dd) + ' / ' + pct(e.maxdd)) +
    item('日内损益率 / 暂停线', pct(e.nav / e.open_nav - 1) + ' / −0.75%') +
    item('减半预算 / 组合熔断', '4% / 6%') + item('单笔风险 / 仓位上限', cfg.risk + '% / 20%') +
    item('当日交易 / 上限', e.taken + ' / 3') +
    item('已扣费用 / 估算滑点', money(e.fees) + ' / ' + money(e.slippage));
  $('freeze').textContent = e.frozen ? '恢复新开仓' : '停止新开仓';
  $('freeze').disabled = unknown || review || e.halted || e.done;
  $('exit').disabled = !e.position || !!e.exit_next || unknown || review;
  if (unknown) {
    const p = e.pending;
    $('drill').innerHTML = '<div class="strip">' + p.signal + ' ET · ' + p.symbol + ' ' +
      (p.side > 0 ? '买入' : '卖空') + ' ' + p.qty + ' 股<br>计划参考 ' + money(p.reference) +
      ' · 待核对回报</div><div class="actions"><button id="filled">按模拟成交记录核对</button><button id="cancelled">已终止且零成交</button></div>';
    $('filled').onclick = () => resolveDrill(true);
    $('cancelled').onclick = () => resolveDrill(false);
  } else if (review) {
    $('drill').innerHTML = '<button class="main" id="unblock">确认恢复模拟</button>';
    $('unblock').onclick = () => {
      review = false;
      log('已解除故障锁，继续前请检查计划');
      store();
      go('desk');
    };
  } else {
    $('drill').innerHTML = '<button id="fault" class="main">在下一次入场模拟超时</button>';
    $('fault').disabled = e.frozen || e.done || e.halted || manual || e.waiting || key === 'local';
    if (manual) $('fault').textContent = '请先切换至自动模拟';
    if (key === 'local') $('fault').textContent = '请使用内置样本演练';
    $('fault').onclick = () => {
      halt();
      preview = null;
      while (!e.pending && e.step()) {}
      if (!e.pending) {
        store();
        render();
        return toast('已到回放结束，没有可用计划');
      }
      unknown = true;
      op('hold', '模拟回报超时 · ' + e.pending.symbol + ' · 冻结');
      render();
    };
  }
  $('audit').replaceChildren(...audit.map(([at, msg]) => {
    const row = document.createElement('div');
    row.className = 'row item';
    const a = document.createElement('span'), b = document.createElement('small');
    a.textContent = msg;
    b.textContent = at + ' ET';
    row.append(a, b);
    return row;
  }));
}
function resolveDrill(filled) {
  unknown = false;
  review = true;
  op(filled ? 'take' : 'pass', filled ? '核对模拟成交记录' : '确认零成交，取消该计划');
  if (filled) {
    const due = e.pending.due;
    while (e.index <= due && e.step()) {}
    const confirmed = e.events.find((v) => v.bar === due);
    const receipt = confirmed
      ? confirmed.symbol + ' ' + confirmed.qty + ' 股 × ' + money(confirmed.price) + ' 已入账'
      : '超出限价，未成交';
    log(receipt + '，等待恢复');
    toast(receipt);
  }
  store();
  render();
}
function fillForm(c) {
  for (const k of ['capital', 'risk', 'slip', 'commission', 'borrow', 'delay']) {
    $('form').elements[k].value = c[k];
  }
  $('form').elements.short.checked = c.short;
}
$('settings').onclick = () => {
  halt();
  render();
  fillForm(cfg);
  $('params').showModal();
};
$('close').onclick = () => $('params').close();
$('defaults').onclick = () => fillForm(BASE);
$('form').onsubmit = (ev) => {
  ev.preventDefault();
  const c = { ...cfg };
  for (const k of ['capital', 'risk', 'slip', 'commission', 'borrow', 'delay']) {
    c[k] = Number($('form').elements[k].value);
  }
  c.short = $('form').elements.short.checked;
  if (!okReset()) return;
  cfg = c;
  if (c.short) strict = false;
  $('params').close();
  fresh(false);
  render();
  toast('模拟账户已重置，参数已更新');
};
$('selection').onchange = () => {
  const next = $('selection').value === 'strict';
  if (!okReset()) return render();
  strict = next;
  fresh(false);
  render();
  toast(strict ? '严格筛选使用过去最多 126 日，允许整段持有现金' : '切换到区间突破研究模式');
};
$('dataset').onchange = () => {
  const k = $('dataset').value;
  if (okReset()) setTape(k);
  else $('dataset').value = key;
};
$('start').onclick = () => {
  if (running) {
    halt();
    log('暂停时钟');
    store();
    render();
  } else start();
};
$('reset').onclick = () => {
  if (okReset()) {
    fresh(false);
    render();
  }
};
$('step').onclick = () => advance();
$('jump').onclick = () => advance(e.n - e.index, true);
$('export').onclick = () =>
  downloadRows(
    'alpha-printer-' + (preview ? 'preview-' : 'replay-') + e.day + '.csv',
    (preview || e).events,
  );
$('exit').onclick = () => {
  op('exit', '安排下一根开盘平仓');
  advance();
  go('desk');
};
$('freeze').onclick = () => {
  op(e.frozen ? 'allow' : 'freeze', e.frozen ? '解除开仓限制' : '停止新开仓');
  render();
};
$('prev').onclick = () => {
  tradeContext = null;
  dateIndex--;
  signals();
};
$('next').onclick = () => {
  tradeContext = null;
  dateIndex++;
  signals();
};
$('date').onchange = () => {
  tradeContext = null;
  dateIndex = Number($('date').value);
  signals();
};
$('find').onclick = () => {
  findSignal();
  signals();
};
$('all').onclick = () => {
  if (okReset()) {
    strict = false;
    cfg = { ...cfg, symbols: [] };
    fresh(false);
    prepare();
    render();
    toast('启用全部合格研究样本');
  }
};
$('applyPool').onclick = () => {
  const selected = Array.from($('pool').querySelectorAll('input:checked')).map((el) => el.value);
  if (!selected.length) return toast('请勾选股票，或选择自动选股');
  if (okReset()) {
    strict = false;
    cfg = { ...cfg, symbols: selected };
    fresh(false);
    updatePool();
    go('desk');
    toast('自选范围已更新 · ' + selected.join(' / '));
  }
};
$('import').onclick = () => {
  if (unknown || review) return toast('请先完成委托核对');
  $('files').click();
};
$('files').onchange = async () => {
  if (!$('files').files.length) return;
  try {
    $('import').disabled = true;
    toast('正在检查时间戳与行情完整性…');
    const uploaded = await importBars($('files').files, Object.keys(names));
    if (!okReset()) return;
    tapes.local = {
      ...uploaded,
      name: '本地导入',
      note: '临时数据，刷新即清除。未核实复权或证券身份，排除 ' + uploaded.excluded.length +
        ' 个不完整日期。',
    };
    setTape('local');
    toast('成功导入 ' + t.days.length + ' 个共同完整交易日');
  } catch (err) {
    toast(err.message);
  } finally {
    $('files').value = '';
    $('import').disabled = false;
  }
};
document.addEventListener('click', (ev) => {
  const btn = ev.target.closest('button');
  if (!btn || btn.disabled) return;
  const a = btn.dataset;
  if (a.page || a.go) {
    tradeContext = null;
    go(a.page || a.go);
    return;
  }
  if (a.period) {
    period = a.period;
    document.querySelectorAll('[data-period]').forEach((b) =>
      b.classList.toggle('on', b.dataset.period === period)
    );
    desk();
  }
  if (a.mode) {
    if (e.waiting || unknown || review) return;
    manual = a.mode === 'manual';
    op(a.mode, manual ? '切换至手动确认' : '启用自动模拟');
    if (manual && e.pending) {
      halt();
      op('hold', '待确认已生成的信号');
    }
    desk();
  }
  if (a.traded) {
    ticker = a.traded;
    dateIndex = t.days.indexOf(a.at);
    tradeContext = { s: ticker, d: dateIndex };
    go('signals');
    return;
  }
  if (a.stock || a.watch) {
    tradeContext = null;
    ticker = a.stock || a.watch;
    if (a.stock) {
      dateIndex = t.days.indexOf((preview || e).day);
      go('signals');
    } else signals();
  }
});
window.addEventListener('pagehide', () => {
  halt();
  store();
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden && running) {
    halt();
    log('离开页面，回放已暂停');
    store();
    render();
  }
});
$('schema').onclick = () => {
  $('allowed').textContent = '支持 ' + Object.keys(names).sort().join(' · ');
  $('schemaModal').showModal();
};
$('dismiss').onclick = () => $('schemaModal').close();
function theme(value) {
  document.documentElement.classList.toggle('dark', value);
  $('theme').innerHTML =
    '<svg width="18" height="18" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" stroke-linecap="round">' +
    (value
      ? '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>'
      : '<path d="M20 15A9 9 0 0 1 9 3a9 9 0 1 0 11 12z"/>') +
    '</svg>';
}
$('theme').onclick = () => {
  theme(!document.documentElement.classList.contains('dark'));
  window.dispatchEvent(new Event('resize'));
};
theme(false);
if (!load()) fresh();
prepare();
render();

function alternatives() {
  const section = $('alternatives'), x = t.experiments;
  section.hidden = !(x?.momentum && x?.reversal && t.report);
  if (section.hidden) return;
  const labels = {
    morning: '早盘反转',
    afternoon: '午后反转',
    late: '尾盘延续',
    leader: '相对强度延续',
  };
  const show = (name, m, stress) =>
    '<tr><td>' + name + '</td><td>' + m.trades + '</td><td class="' + tone(m.total) + '">' +
    pct(m.total) + '</td><td class="' + tone(stress.total) + '">' + pct(stress.total) + '</td><td>' +
    pct(m.mdd) + '</td><td>' + num(m.sharpe) + '</td><td>' + pct(m.win) + '</td><td>' + num(m.payoff) +
    '</td></tr>';
  let rows = show('早盘区间突破', t.report.scenarios[0], t.report.scenarios[2]);
  let notes =
    '<p><b>早盘区间突破</b>　收盘价突破 09:35–10:00 区间，双根量能达到前 20 日同时段中位数的 1.2 倍，同向广度达到 55%。最多 3 笔。</p>';
  for (const group of [x.reversal, x.momentum]) {
    for (const [model, label] of Object.entries(group.models)) {
      const find = (bp) =>
        group.runs.find((r) => r.period === 'out_of_sample' && r.model === model && r.slip === bp);
      rows += show(labels[model], find(3), find(6));
      notes += '<p><b>' + labels[model] + '</b>　' + label + '</p>';
    }
  }
  const screen = x.screen, stress = x.audit?.bootstrap;
  if (screen) rows += show('严格滚动筛选', screen.out_of_sample['3'], screen.out_of_sample['6']);
  section.innerHTML =
    '<div class="row wraprow"><div><h3>策略对照</h3><small>固定实验 · 全池 · 仅做多 · 初始 $50,000 · 仅本表不随参数调整</small></div><span class="pill bad">实盘候选 0</span></div>' +
    '<div class="scroll"><table><thead><tr><th>方法</th><th>交易笔数</th><th>净收益 · 3 bp</th><th>净收益 · 6 bp</th><th>最大回撤</th><th>年化夏普</th><th>胜率</th><th>盈亏比</th></tr></thead><tbody>' +
    rows + '</tbody></table></div>' +
    (stress
      ? '<p>区间突破的 2,000 条分块重采样路径中，以 5 分钟净值计，最大回撤第 95 百分位为 ' +
        pct(stress.five_min_dd95) + '，有 ' + Math.round(stress.five_min_dd_gt10 * stress.paths) +
        ' 条超过 10%。</p>'
      : '') +
    (screen
      ? '<div class="strip">严格筛选每 20 个交易日更新一次，' + screen.eligibility_checks +
        ' 次单股评估中有 ' + screen.selections + ' 次通过。' + screen.windows.length + ' 个窗口里有 ' +
        screen.empty_windows + ' 个空仓。零交易无法估计胜率与夏普。</div>'
      : '') +
    '<details><summary>查看入场逻辑与筛选标准</summary>' + notes +
    '<p><b>严格滚动筛选</b>　按此前最多 126 日的单股突破记录、单边 6 bp 成本评估。要求至少 60 日、30 笔、利润因子 ≥ 1.2、回撤 &lt; 4%，且日净收益均值减去 2.58 倍标准误后仍大于零。未通过时持有现金。</p><p>四种反转与延续方案每天最多一笔，止损 1%，止盈 1.8%。净收益外的指标使用单边 3 bp。不同模型共用同一段历史，横向比较不能替代全新行情。</p></details>';
}
