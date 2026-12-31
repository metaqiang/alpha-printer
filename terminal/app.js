(() => {
  'use strict';
  const $ = (id) => document.getElementById(id), all = (css) => [...document.querySelectorAll(css)];
  const esc = (v) =>
    String(v ?? '').replace(
      /[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]),
    );
  const text = (id, v) => {
    const el = $(id);
    if (el && el.textContent !== String(v)) {
      el.textContent = v;
      el._markup = undefined;
    }
  };
  const html = (id, v) => {
    const el = $(id);
    if (el && el._markup !== v) {
      el.innerHTML = v;
      el._markup = v;
    }
  };
  const fin = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const intFmt = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });
  const num = (v) => v == null || !Number.isFinite(v) ? '—' : fin.format(v);
  const intNum = (v) => v == null || !Number.isFinite(v) ? '—' : intFmt.format(v);
  const cash = (v) => v == null || !Number.isFinite(v) ? '—' : (v < 0 ? '−' : '') + '$' + num(Math.abs(v));
  const sign = (v) => v > 0 ? '+' : v < 0 ? '−' : '';
  const pn = (v) => v == null || !Number.isFinite(v) ? '—' : sign(v) + '$' + num(Math.abs(v));
  const pct = (v, signed = true) =>
    v == null || !Number.isFinite(v) ? '—' : (signed ? sign(v) : '') + num(Math.abs(v) * 100) + '%';
  const limitPct = (fraction) => num(fraction * 100).replace(/\.00$/, '') + '%';
  const riskLimits = (risk) =>
    risk > .25
      ? { cap: .65, brake: .04, quarter: .06, trigger: .11, daily: .0125 }
      : { cap: .20, brake: .04, trigger: .06, daily: .0075 };
  function riskPreview(form) {
    const input = form.elements.namedItem('risk');
    const panel = form.querySelector('.riskPreview');
    if (!input || !panel) return;
    if (!input.validity.valid) {
      panel.textContent = '单笔风险预算范围 0.01% – 0.90%';
      return;
    }
    const { cap, brake, quarter, trigger, daily } = riskLimits(input.valueAsNumber);
    panel.innerHTML = '<span>仓位上限 <b>' + limitPct(cap) + '</b></span>' +
      '<span>回撤 <b>' + limitPct(brake) + '</b> 仓位减半</span>' +
      (quarter ? '<span>回撤 <b>' + limitPct(quarter) + '</b> 降至四分之一</span>' : '') +
      '<span>回撤 <b>' + limitPct(trigger) + '</b> 自动暂停</span>' +
      '<span>日亏 <b>' + limitPct(daily) + '</b> 暂停</span>';
  }
  for (const form of [$('config'), $('runForm')]) {
    const preview = (e) => {
      if (e.target.name === 'risk') riskPreview(form);
    };
    form.addEventListener('input', preview);
    form.addEventListener('change', preview);
  }
  const tone = (v) => v > 0 ? 'good' : v < 0 ? 'bad' : 'neutral';
  const tint = (v, fmt = pn) => `<span class="${tone(v)}">${fmt(v)}</span>`;
  const badge = (yes, label) =>
    `<span class="rule ${yes ? 'pass' : ''}">${yes ? '✓ ' : ''}${esc(label)}</span>`;
  const cell = (name, value) => `<div><small>${esc(name)}</small><b>${value}</b></div>`;
  const kv = (name, value) => `<div class="kv"><span>${esc(name)}</span><b>${value}</b></div>`;
  const empty = (msg) => `<div class="empty">${esc(msg)}</div>`;
  const table = (head, rows, tip = '暂无记录') =>
    rows.length
      ? `<div class="scroll"><table><thead><tr>${
        head.map((h) => '<th>' + esc(h) + '</th>').join('')
      }</tr></thead><tbody>${
        rows.map((row) => `<tr ${row.attrs || ''}>${row.map((v) => '<td>' + v + '</td>').join('')}</tr>`)
          .join('')
      }</tbody></table></div>`
      : empty(tip);
  const rowLink = (row, s, day = '') =>
    Object.assign(row, {
      attrs: `data-stock="${esc(s)}" data-day="${esc(day)}" class="${s === state?.symbol ? 'chosen' : ''}"`,
    });
  const options = (id, values, chosen) => {
    const el = $(id);
    html(id, values.map((v) => `<option value="${esc(v[0])}">${esc(v[1])}</option>`).join(''));
    if (chosen !== undefined && el.value !== String(chosen)) el.value = chosen;
  };
  const action = (f) =>
    `<span class="${['买入', '回补'].includes(f.action) ? 'good' : 'bad'}">${esc(f.action)}</span>`;
  const ticks = (v) => `<b class="${tone(v)}">${pct(v)}</b>`;
  const icons = {
    grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    chart: 'M5 4v4m0 7v5M3 8h4v7H3zM12 2v3m0 8v5M10 5h4v8h-4zM19 7v4m0 6v5m-2-11h4v6h-4z',
    bank: 'm2 8 10-6 10 6zM3 21h18M5 11v7m5-7v7m4-7v7m5-7v7',
    shield: 'm12 2 9 4v5q-1 7-9 11-8-4-9-11V6zM8 11l3 3 5-5',
    settings:
      'M9 4 10 2h4l1 2 2 1 3-.2 2 4-2 2v2l2 2-2 4-3-.2-2 1-1 2h-4l-1-2-2-1-3 .2-2-4 2-2v-2L2 9l2-4 3 .2zM16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
    reset: 'M3 11a9 9 0 1 1 3 8M3 5v6h6',
    play: 'M6 4v16l13-8Z',
    pause: 'M6 4h4v16H6zM14 4h4v16h-4z',
    wallet: 'M21 8V6H4a2 2 0 0 1 0-4h14v4M2 4v15q0 2 2 2h17V9h-6a4 4 0 0 0 0 8h6M16 13h.1',
    scope: 'M12 2v5m0 10v5M2 12h5m10 0h5M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',
    swap: 'M2 7h18l-4-4m6 14H4l4 4',
    pulse: 'M2 13h5l3-9 4 16 3-10 2 3h3',
    right: 'M9 5l7 7-7 7',
    download: 'M12 3v12m-5-5 5 5 5-5M3 16v5h18v-5',
  };
  function icon(key) {
    return `<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" fill="${
      ['play', 'pause'].includes(key) ? 'currentColor' : 'none'
    }" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${
      icons[key]
    }"/></svg>`;
  }
  all('[data-i]').forEach((el) => el.innerHTML = icon(el.dataset.i));
  const marks = {
    AAPL:
      'M16.5 1c.2 2-1.7 5-4.6 5 .1-2.4 2.1-4.6 4.6-5M21 17c-1 2.6-3 5.8-5 5.8-1 0-2.3-.9-4-.9-1.5 0-2.5.9-3.8.9-2.7 0-6.3-6.7-5.7-11C3 8.6 5.1 6.5 8 6.5c1.8 0 3.1.9 4 .9 1.4 0 2.5-1.1 4.7-1.1 2.2 0 3.8 1.2 4.5 2.2-4.7 2.5-3.2 7.4-.2 8.5',
    TSLA:
      'M1 5q11-5 22 0l-.7 1.4q-10.3-4.6-20.6 0zM2 7.5l3 3L6.1 9l3.6-.9L12 23l2.3-14.9 3.6.9 1.1 1.5 3-3Q17 5.5 13.4 6L12 8l-1.4-2Q7 5.5 2 7.5',
    MSFT: 'M2 2h9v9H2zm11 0h9v9h-9zM2 13h9v9H2zm11 0h9v9h-9z',
    AMD: 'M2 2h20v20l-6-6V8H8zm6 9v5h5l6 6H2V17z',
  };
  function coin(s) {
    return `<span class="coin c-${esc(s)}">${
      marks[s]
        ? `<svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor"><path d="${marks[s]}"/></svg>`
        : esc(s.charAt(0))
    }</span>`;
  }
  function spark(b) {
    if (!b.spark || b.spark.length < 2) return '<span class="idleSpark"></span>';
    const lo = Math.min(...b.spark), spread = Math.max(...b.spark) - lo || 1;
    const pts = b.spark.map((v, i) =>
      (100 * i / (b.spark.length - 1)).toFixed(1) + ',' + (28 - 24 * (v - lo) / spread).toFixed(1)
    ).join(' ');
    return `<svg class="spark ${
      tone(b.change)
    }" viewBox="0 0 100 32" preserveAspectRatio="none" aria-hidden="true"><polygon fill="currentColor" fill-opacity=".055" points="0,32 ${pts} 100,32"/><polyline fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" vector-effect="non-scaling-stroke" points="${pts}"/></svg>`;
  }

  let setup,
    state,
    page = 'desk',
    symbol = '',
    interval = 5,
    ledger = 'recent';
  let busy = false,
    online = false,
    timer,
    noticeTimer,
    request = 0,
    settingsSession = '';
  const charts = globalThis.DeskCharts;

  function sizingNote(order) {
    const sizing = charts.openingSizing(order);
    if (!sizing) return '';
    const details = [sizing.boundary, sizing.confirmation];
    if (Number.isFinite(order.priceDispersion)) {
      if (Number.isFinite(order.peerMedianReturn)) {
        details.push(
          '其余量比均值 ' + num(order.peerMeanVolume) + '×，最高 ' + num(order.peerMaxVolume) + '×',
          '首 15 分钟 ' + pct(order.earlyReturn) + '，其余中位数 ' + pct(order.peerMedianReturn),
          order.relativePriority ? '相对强弱优先' : '按量比候选',
        );
      } else details.push('单股模式，跳过横向比较');
      if (order.side < 0) details.push('空头价格离散度 ' + pct(order.priceDispersion, false));
    }
    const reason = details.filter(Boolean)
      .map((part) => '<span>' + esc(part) + '</span>').join('');
    return '<span class="openingSizing' + (sizing.reduced ? ' reduced' : '') + '"><strong>' +
      esc(sizing.label) + '</strong>' + reason + '</span>';
  }
  function toast(msg) {
    const t = $('toast');
    text('toast', msg);
    t.hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => {
      t.hidden = true;
    }, 3800);
  }
  async function api(path, data) {
    const opts = { cache: 'no-store' };
    if (AbortSignal.timeout) {
      opts.signal = AbortSignal.timeout(
        path.startsWith('backtest') || path.startsWith('live/refresh') ? 120000 : 25000,
      );
    }
    if (data !== undefined) {
      Object.assign(opts, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Desk-Token': setup.token },
        body: JSON.stringify(data),
      });
    }
    const r = await fetch('/api/' + path, opts), body = await r.json();
    if (!r.ok) throw new Error(body.error || '本机服务暂不可用');
    return body;
  }
  async function getSetup() {
    setup = await api('setup');
    lab.setup(setup);
    text('liveModelName', setup.models[setup.research.model]);
    $('feedSelect').querySelector('[value=schwab]').disabled = !setup.broker;
    options('brokerSymbol', Object.entries(setup.stocks).sort().map(([k, v]) => [k, k + ' · ' + v]), 'NVDA');
    $('brokerDay').max = $('brokerDay').value = setup.today;
    text('brokerState', setup.broker ? '只读 · 已配置' : '嘉信未配置');
    $('brokerBtn').disabled = !setup.broker;
  }
  function navigation() {
    if (location.hash === '#models') history.replaceState(null, '', '#lab');
    const name = location.hash.slice(1);
    page = ['desk', 'lab', 'risk', 'broker'].includes(name) ? name : 'desk';
    all('main section').forEach((el) => el.hidden = el.id !== page);
    all('nav a').forEach((el) => {
      el.classList.toggle('active', el.hash === '#' + page);
      if (el.hash === '#' + page) el.setAttribute('aria-current', 'page');
      else el.removeAttribute('aria-current');
    });
    globalThis.scrollTo(0, 0);
    if (state) {
      render();
      lab.open(page);
      if (page === 'desk') layoutStocks();
      if (page === 'broker') {
        drawMonitor();
        watch();
      }
    }
  }
  globalThis.addEventListener('hashchange', navigation);
  const lab = globalThis.createLab({
    $,
    all,
    esc,
    text,
    html,
    options,
    icon,
    pn,
    pct,
    num,
    cash,
    tint,
    cell,
    table,
    charts,
    api,
    toast,
    download,
    active,
    action,
    configure,
    riskPreview,
    sizingNote,
  });

  function pollDelay() {
    if (!online) return 3000;
    if (state?.loading || state?.refreshing) return 1200;
    if (document.hidden) return 10000;
    if (!state?.autoRefresh) return 30000;
    return ['opening_scan', 'entry_window', 'intraday'].includes(state?.phase) ? 8000 : 20000;
  }

  async function refresh(force = false) {
    clearTimeout(timer);
    const id = ++request;
    try {
      if (!setup) await getSetup();
      if (id !== request) return;
      const params = new URLSearchParams({ symbol: symbol || '' });
      if (force) params.set('refresh', '1');
      const data = await api('live/desk?' + params);
      if (id !== request) return;
      const reconnect = !online;
      state = data;
      symbol = state.symbol;
      online = true;
      $('connection').hidden = true;
      $('terminal').hidden = false;
      render();
      if (reconnect) {
        lab.open(page);
        if (page === 'broker') watch();
      }
    } catch (err) {
      if (id !== request) return;
      setup = null;
      online = false;
      $('connection').hidden = false;
      text('connection', '未能连接本机实时行情服务：' + err.message);
      if (state) controls();
    } finally {
      if (id === request) {
        timer = setTimeout(() => refresh(false), pollDelay());
      }
    }
  }

  function active(id, name, value) {
    $(id).querySelectorAll('button').forEach((el) => {
      const on = el.dataset[name] === String(value);
      el.classList.toggle('active', on);
      el.setAttribute('aria-pressed', String(on));
    });
  }
  function select(s, scroll = false) {
    if (!state || busy) return;
    symbol = s;
    revealTicker([...tickerBar.children].find((el) => el.dataset.stock === s));
    refresh(false);
    if (scroll) $('candle').closest('article').scrollIntoView({ block: 'center', behavior: 'smooth' });
  }

  function controls() {
    const s = state;
    const acc = s.account;
    const lock = !online || busy;
    text('balance', cash(acc.nav));
    const phaseMap = {
      opening_scan: ['盘中开盘扫描', 'good'],
      entry_window: ['手动跟单窗口', 'good'],
      intraday: ['实时盘中监控', 'good'],
      after_close: ['已收盘 · 真实复盘', ''],
      pre_open: ['盘前等待开盘', ''],
      non_trading: ['休市 · 最近收盘日', ''],
      loading: ['同步实时行情中', ''],
      error: ['行情拉取异常', 'bad'],
    };
    const [statusLabel, statusClass] = !online
      ? ['连接中断', 'bad']
      : s.error
      ? ['行情异常', 'bad']
      : phaseMap[s.phase] || ['实时就绪', 'good'];
    html('status', `<i></i>${esc(statusLabel)}`);
    $('status').className = 'badge ' + statusClass;
    text('clock', s.clock);
    text('progress', !online ? '服务未连接' : s.beijing ? '北京 ' + s.beijing : '');
    text('phaseTag', s.phaseLabel || '');
    text('feed', s.sourceLabel || 'CNBC 实时美股行情');
    text('autoRefreshBtn', s.autoRefresh ? '自动刷新 · 开' : '自动刷新 · 关');
    $('autoRefreshBtn').classList.toggle('active', !!s.autoRefresh);
    $('autoRefreshBtn').disabled = lock;
    $('refreshBtn').disabled = lock || s.refreshing;
    text('refreshBtn', s.refreshing ? '正在同步实时行情…' : '立即刷新实时数据');
    $('refreshBtn').dataset.ready = '1';

    const alerts = [];
    if (s.error) alerts.push(s.error);
    if (acc.frozen) alerts.push('已手动停止新开仓');
    if (acc.halted) alerts.push(acc.drawdownTierLabel);
    else if (acc.dailyHalt) alerts.push('当日亏损已触及日内暂停线 (' + limitPct(acc.limits.daily) + ')');
    else if (acc.drawdownScale < 1) alerts.push(acc.drawdownTierLabel);
    if (s.manualFill?.alert) alerts.push('实盘持仓提醒：' + s.manualFill.alert);
    const noticeMsg = alerts.join('　·　');
    text('notice', noticeMsg);
    $('notice').hidden = !noticeMsg;

    if ($('settings').open) configStatus();
    monitorControls();
  }

  function syncQuickAccount() {
    const s = state;
    const focused = document.activeElement;
    if (focused !== $('quickNav')) $('quickNav').value = String(Math.round(s.account.nav * 100) / 100);
    if (focused !== $('quickPeak')) $('quickPeak').value = String(Math.round(s.account.peak * 100) / 100);
    if (focused !== $('quickRisk')) $('quickRisk').value = String(s.config.risk);
    if (focused !== $('quickShort')) $('quickShort').checked = !!s.config.short;
    $('quickApply').disabled = !online || busy;
  }

  function bindingLabel(code) {
    return ({
      risk: '受单笔风险预算约束',
      cap: '受名义仓位上限约束',
      both: '风险预算与仓位上限同时约束',
      halted: '已触及回撤暂停线',
      insufficient: '单笔风险预算不足 1 股',
    })[code] || '—';
  }

  function renderOptimal() {
    const s = state;
    const acc = s.account;
    const opt = s.optimal;
    text('strategy', s.modelName + ' · ' + (s.config.short ? '多空双向' : '仅做多（现金账户）') + ' · 不隔夜');
    text('countdown', s.countdown || '');
    text('dataStamp', s.fetchedAt ? '实时数据 ' + s.fetchedAt.slice(11) + ' ET' : '等待首次同步');
    text('sessionBadge', '交易日 ' + s.activeDay);
    syncQuickAccount();

    if (!s.ready || !opt) {
      html(
        'optimalHero',
        `<div class="optimalEmpty"><strong>${
          s.loading ? '正在拉取实时美股 5 分钟行情与 20 日开盘基准…' : '暂未获取到实时美股行情'
        }</strong><p>${esc(s.error || '系统直接接入真实交易所实时行情与历史 5 分钟线。')}</p></div>`,
      );
      html('sizingDetail', empty('实时行情加载完成后自动显示最优仓位推导与多档风险对照'));
      return;
    }

    const sz = opt.sizing;
    if (opt.action === 'CASH') {
      html(
        'optimalHero',
        `<div class="decisionBanner cash">
          <div class="decisionTop">
            <span class="actionPill neutral">${esc(opt.actionLabel)}</span>
            ${opt.provisional ? '<span class="tag">盘中实时预估 · 10:00 ET 锁定</span>' : '<span class="tag">10:00 ET 真实数据定稿</span>'}
          </div>
          <div class="heroAmount">最优仓位：<b>0 股 · 0.00%</b></div>
          <p class="heroExplain">${esc(opt.detail || opt.reason)}</p>
          <div class="heroKpis">
            ${cell('建议持有现金', cash(acc.nav) + ' (100%)')}
            ${cell('当前账户回撤', pct(acc.dd, false))}
            ${cell('当前风控档位', esc(acc.drawdownTierLabel))}
            ${cell('单笔可用风险预算', cash(acc.nav * s.config.risk / 100 * acc.drawdownScale))}
            ${cell('单票名义仓位上限', limitPct(acc.limits.cap * acc.drawdownScale) + ' (' + cash(acc.nav * acc.limits.cap * acc.drawdownScale) + ')')}
            ${cell('下一次决策 / 退出', '10:00 ET / 15:50 ET')}
          </div>
        </div>`,
      );
      const lastHit = (s.recentDays || []).find((d) => d.action !== 'CASH');
      html(
        'sizingDetail',
        `<div class="detailBlock">
          <h3>当前实盘跟单风控参数</h3>
          ${kv('实盘净值 / 历史峰值', cash(acc.nav) + ' / ' + cash(acc.peak))}
          ${kv('回撤降仓档位', '4% 减半' + (acc.limits.quarter ? ' · 6% 四分之一' : '') + ' · ' + limitPct(acc.limits.trigger) + ' 暂停')}
          ${kv('日亏熔断 / 持仓上限', limitPct(acc.limits.daily) + ' / ' + limitPct(acc.limits.cap))}
          ${kv('止损 / 止盈 / 尾盘清仓', '−1.50% / +5.00% / 15:50 ET（北京 ' + esc(opt.exitTimeBeijing) + '）')}
          ${
            lastHit
              ? `<div class="recentCallout"><strong>最近一次真实触发信号（${esc(lastHit.day)}）</strong>
                <span>${esc(lastHit.symbol)} ${esc(lastHit.actionLabel)} · 按当前净值最优 <b>${intNum(lastHit.qty)} 股</b>（${pct(lastHit.weight, false)}）· 10:00 信号价 ${cash(lastHit.signalPrice)} · 10:05 真实开盘 ${cash(lastHit.scheduledOpen)} · ${esc(lastHit.status)} ${tint(lastHit.pnl)}</span></div>`
              : ''
          }
        </div>`,
      );
      return;
    }

    const isBuy = opt.side > 0;
    const lc = opt.liveCheck;
    const sc = opt.scheduledCheck;
    const liveBadge = lc
      ? (lc.withinLimit
        ? `<span class="liveVerdict good">✓ 现价 ${cash(lc.livePrice)} 仍在限价内（余量 ${pct(lc.distanceToLimitPct, false)}）</span>`
        : `<span class="liveVerdict bad">✗ 现价 ${cash(lc.livePrice)} 已超限价 ${pct(Math.abs(lc.distanceToLimitPct), false)}，按规则放弃不追价</span>`)
      : '';
    const schedBadge = sc
      ? `<div class="schedBox ${sc.fillable ? 'good' : 'bad'}">
          <strong>${esc(sc.scheduledAt.slice(11))} ET 真实开盘复核 · ${esc(sc.status)}</strong>
          <span>开盘价 ${cash(sc.scheduledOpen)}（计滑点 ${cash(sc.slippedEntry)}）· ${esc(sc.reason)}${
            sc.fillable ? ' · 估算净盈亏 ' + tint(sc.pnl) + ' (' + tint(sc.ret, pct) + ')' : ''
          }</span>
        </div>`
      : '';

    html(
      'optimalHero',
      `<div class="decisionBanner ${isBuy ? 'buy' : 'short'}">
        <div class="decisionTop">
          <span class="actionPill ${isBuy ? 'good' : 'bad'}">${esc(opt.actionLabel)} · ${esc(opt.symbol)}</span>
          <span class="sub">${esc(opt.name)}</span>
          ${opt.provisional ? '<span class="tag">盘中实时预估 · 10:00 ET 锁定</span>' : '<span class="tag">10:00 ET 真实数据锁定</span>'}
          ${opt.isProbe ? '<span class="tag">恢复试单 ' + Math.round(opt.probeScale * 100) + '%</span>' : ''}
        </div>
        <div class="heroAmount">
          最优仓位：<b>${intNum(sz.qty)} 股</b>
          <span class="heroSub">${cash(sz.notional)} · 占净值 <b>${pct(sz.weight, false)}</b> · 留存现金 ${cash(sz.cashRemaining)}</span>
        </div>
        <div class="liveVerdictRow">${liveBadge}</div>
        <div class="heroKpis">
          ${cell('10:00 信号参考价', cash(sz.signalPrice))}
          ${cell(isBuy ? '最高买入限价 (+0.5%)' : '最低卖空限价 (−0.5%)', '<span class="gold">' + cash(sz.limitPrice) + '</span>')}
          ${cell('预设止损 (−1.5%)', '<span class="bad">' + cash(sz.stopPrice) + '</span> <small>预计 −' + cash(sz.estStopLoss).slice(1) + '</small>')}
          ${cell('预设止盈 (+5.0%)', '<span class="good">' + cash(sz.targetPrice) + '</span> <small>预计 +' + cash(sz.estTargetProfit).slice(1) + '</small>')}
          ${cell('计划入场时点', esc(opt.scheduledEntryET.slice(11)) + ' ET <small>北京 ' + esc(opt.scheduledEntryBeijing) + '</small>')}
          ${cell('最晚清仓（不隔夜）', esc(opt.exitTimeET) + ' ET <small>北京 ' + esc(opt.exitTimeBeijing) + '</small>')}
        </div>
        ${schedBadge}
      </div>`,
    );

    const extLabel = opt.extensionFactor < 1
      ? `<span class="gold">${(opt.extensionFactor * 100).toFixed(1)}%（突破未确认减仓）</span>`
      : '100%（无越界减仓）';
    const liveRecalcHtml = lc && lc.withinLimit
      ? kv(
        '按当前实时价重算 (' + cash(lc.livePrice) + ')',
        intNum(lc.liveQty) + ' 股 (' + pct(lc.liveWeight, false) + ') · 止损 ' + cash(lc.liveStop) + ' / 止盈 ' + cash(lc.liveTarget),
      )
      : '';
    const tiersHtml = opt.tiers?.length
      ? `<h3>不同风险预算下的最优仓位对照</h3>` + table(
        ['档位', '最优股数', '名义金额', '仓位占比', '预计止损额', '瓶颈约束'],
        opt.tiers.map((t) => {
          const r = [
            esc(t.label),
            `<b>${intNum(t.qty)} 股</b>`,
            cash(t.notional),
            pct(t.weight, false),
            cash(-t.estStopLoss),
            esc(bindingLabel(t.bindingConstraint)),
          ];
          return Object.assign(r, { attrs: t.current ? 'class="chosen"' : '' });
        }),
      )
      : '';

    html(
      'sizingDetail',
      `<div class="detailBlock">
        <h3>最优仓位推导公式与约束拆解</h3>
        ${kv('基础风险预算 (净值 × ' + num(sz.riskPct) + '%)', cash(sz.baseBudget))}
        ${kv('回撤档位系数 (回撤 ' + pct(sz.dd, false) + ')', esc(sz.drawdownTierLabel))}
        ${kv('开盘突破确认系数', extLabel)}
        ${kv('有效风险预算 → 风险约束股数', cash(sz.effectiveBudget) + ' → ' + intNum(sz.qtyByRisk) + ' 股')}
        ${kv('名义上限 (' + limitPct(sz.capPct / 100 * sz.drawdownScale) + ') → 仓位约束股数', cash(sz.nav * sz.capPct / 100 * sz.drawdownScale) + ' → ' + intNum(sz.qtyByCap) + ' 股')}
        ${kv('最终最优股数与约束', '<b>' + intNum(sz.qty) + ' 股</b> · ' + esc(bindingLabel(sz.bindingConstraint)))}
        ${liveRecalcHtml}
        ${sizingNote(opt) ? '<div class="sizingMetaRow">' + sizingNote(opt) + '</div>' : ''}
        ${tiersHtml}
      </div>`,
    );
  }

  function renderManualFill() {
    const s = state;
    const mf = s.manualFill;
    const focusedInside = $('manualFillBody')?.contains(document.activeElement);
    if (mf) {
      const isBuy = mf.side > 0;
      const progress = mf.ret;
      const limit = progress < 0 ? -0.015 : 0.05;
      const fillPct = Math.min(100, Math.abs(progress) / Math.abs(limit) * 100);
      html(
        'manualFillBody',
        `<div class="manualFillActive">
          <div class="row wrapline">
            <div class="line wrapline">
              <span class="actionPill ${isBuy ? 'good' : 'bad'}">${isBuy ? '已实盘做多' : '已实盘做空'} ${esc(mf.symbol)} × ${intNum(mf.qty)} 股</span>
              <span>成交价 <b>${cash(mf.entryPrice)}</b></span>
              <span>实时价 <b>${cash(mf.mark)}</b></span>
              <span>实时浮盈亏 <b>${tint(mf.floating)} (${tint(mf.ret, pct)})</b></span>
              <span>仓位占比 <b>${pct(mf.weight, false)}</b></span>
            </div>
            <button type="button" class="danger" data-act="clearFill">已平仓 / 清除跟踪</button>
          </div>
          <div class="row wrapline manualStops">
            <span>精确止损 (−1.5%)：<b class="bad">${cash(mf.stopPrice)}</b></span>
            <span>精确止盈 (+5.0%)：<b class="good">${cash(mf.targetPrice)}</b></span>
            <span>最晚清仓：<b>15:50 ET（不隔夜）</b></span>
            <span>${progress < 0 ? '止损进度' : '止盈进度'}：<b>${fillPct.toFixed(1)}%</b></span>
            ${mf.alert ? '<span class="bad"><b>⚠ ' + esc(mf.alert) + '</b></span>' : ''}
            ${mf.staleDay ? '<span class="gold">（记录日期 ' + esc(mf.day) + '，非当前展示交易日）</span>' : ''}
          </div>
        </div>`,
      );
      return;
    }
    if (focusedInside) return;
    const opt = s.optimal;
    const defaultSym = (opt && opt.symbol) || s.symbol || s.config.symbols[0];
    const defaultSide = opt && opt.side ? opt.side : 1;
    const defaultQty = opt && opt.sizing?.qty > 0 ? opt.sizing.qty : '';
    const defaultPx = opt && opt.sizing?.signalPrice ? opt.sizing.signalPrice.toFixed(2) : '';
    const symOpts = s.config.symbols.map((code) =>
      `<option value="${esc(code)}" ${code === defaultSym ? 'selected' : ''}>${esc(code)}</option>`
    ).join('');
    html(
      'manualFillBody',
      `<form id="manualFillForm" class="manualFillForm row wrapline">
        <label>标的<select name="symbol" id="mfSymbol">${symOpts}</select></label>
        <label>方向<select name="side" id="mfSide">
          <option value="1" ${defaultSide > 0 ? 'selected' : ''}>做多买入</option>
          <option value="-1" ${defaultSide < 0 ? 'selected' : ''}>做空卖出</option>
        </select></label>
        <label>实盘成交股数<input name="qty" id="mfQty" type="number" min="1" max="1000000" step="1" placeholder="股数" value="${esc(defaultQty)}" required></label>
        <label>实盘成交均价 (USD)<input name="price" id="mfPrice" type="number" min="0.01" max="1000000" step="0.01" placeholder="成交价" value="${esc(defaultPx)}" required></label>
        <button type="submit" class="primary">记录并实时监控止损/止盈</button>
      </form>`,
    );
  }

  function render() {
    controls();
    if (page === 'desk') desk();
    if (page === 'risk') risk();
  }

  const tickerBar = $('tickers');
  const prevStock = $('stockPrev'), nextStock = $('stockNext');
  function updateArrows() {
    const remaining = tickerBar.scrollWidth - tickerBar.clientWidth - tickerBar.scrollLeft;
    prevStock.disabled = tickerBar.scrollLeft < 2;
    nextStock.disabled = remaining < 2;
  }
  function revealTicker(card) {
    if (!card) return;
    const box = tickerBar.getBoundingClientRect(), rect = card.getBoundingClientRect();
    if (rect.left < box.left) tickerBar.scrollLeft += rect.left - box.left;
    else if (rect.right > box.right) tickerBar.scrollLeft += rect.right - box.right;
    updateArrows();
  }
  function layoutStocks() {
    if (!tickerBar.clientWidth) return;
    prevStock.hidden = nextStock.hidden = true;
    const overflow = tickerBar.scrollWidth > tickerBar.clientWidth + 1;
    prevStock.hidden = nextStock.hidden = !overflow;
    revealTicker(tickerBar.querySelector('.active'));
  }
  function scrollStocks(dir) {
    const card = tickerBar.firstElementChild;
    if (!card) return;
    const width = card.offsetWidth + (parseFloat(getComputedStyle(tickerBar).columnGap) || 0);
    if (!width) return;
    tickerBar.scrollLeft += dir * width * Math.max(1, Math.floor(tickerBar.clientWidth / width));
  }
  prevStock.onclick = () => scrollStocks(-1);
  nextStock.onclick = () => scrollStocks(1);
  tickerBar.addEventListener('scroll', updateArrows, { passive: true });
  tickerBar.addEventListener('keydown', (event) => {
    const card = event.target.closest('[data-stock]');
    if (!card) return;
    const next = {
      ArrowRight: card.nextElementSibling,
      ArrowLeft: card.previousElementSibling,
      Home: tickerBar.firstElementChild,
      End: tickerBar.lastElementChild,
    }[event.key];
    if (!next) return;
    event.preventDefault();
    next.focus({ preventScroll: true });
    revealTicker(next);
    next.click();
  });
  globalThis.addEventListener('resize', layoutStocks);

  function desk() {
    const s = state;
    const key = s.books.map((b) => b.symbol).join();
    const bar = tickerBar;
    const changed = bar.dataset.key !== key;
    if (changed) {
      bar.innerHTML = s.books.map((b) =>
        `<button class="ticker" data-stock="${esc(b.symbol)}" aria-label="选择 ${esc(b.symbol)}">${
          coin(b.symbol)
        }<span class="quotes"><strong>${
          esc(b.symbol)
        }</strong><b class="price"></b></span><span class="graph"></span><span class="result"></span></button>`
      ).join('');
      bar.dataset.key = key;
    }
    [...bar.children].forEach((el, i) => {
      const b = s.books[i], on = b.symbol === s.symbol;
      if (on && !changed && !el.classList.contains('active')) revealTicker(el);
      el.classList.toggle('active', on);
      el.setAttribute('aria-pressed', String(on));
      el.title = b.name + ' · 量比 ' + (b.rv == null ? '—' : num(b.rv) + '×') + ' · ' + (b.msg || '');
      el.querySelector('.price').textContent = b.price == null ? '同步中' : cash(b.price);
      el.querySelector('.graph').innerHTML = spark(b);
      el.querySelector('.result').innerHTML =
        (b.change == null ? '<span class="muted">—</span>' : ticks(b.change)) +
        `<small>${b.rv == null ? esc(b.msg || '—') : '量比 ' + num(b.rv) + '×'}</small>`;
    });
    if (changed) layoutStocks();

    renderOptimal();
    renderManualFill();
    renderPrice();
    renderScanMatrix();
    showLedger();
  }

  function aggregate(bars, mins) {
    if (mins === 5) return bars;
    const out = [];
    let prev = '';
    for (const [t, o, h, l, c, v] of bars) {
      const key = t.slice(0, 10) + Math.floor((+t.slice(11, 13) * 60 + Number(t.slice(14, 16)) - 570) / mins);
      if (prev !== key) {
        out.push([t, o, h, l, c, v]);
        prev = key;
      } else {
        const b = out.at(-1);
        b[2] = Math.max(b[2], h);
        b[3] = Math.min(b[3], l);
        b[4] = c;
        b[5] += v;
      }
    }
    return out;
  }

  function renderPrice() {
    const s = state;
    const b = s.books.find((v) => v.symbol === s.symbol) || s.books[0];
    if (!b) return;
    const plan = s.chartPlan;
    html('coin', coin(s.symbol));
    text('ticker', s.symbol);
    text('px', b.price == null ? '—' : cash(b.price));
    html('change', tint(b.change, pct));
    const rules = Array.isArray(b.rules) && b.rules.length
      ? b.rules.map((rule) => badge(rule.pass, rule.label))
      : [badge(false, b.msg || '等待行情')];
    if (plan) {
      rules.push(badge(true, '止损 ' + cash(plan.stop)), badge(true, '止盈 ' + cash(plan.target)));
    } else {
      rules.push(badge(false, '止损 1.50%'), badge(false, '止盈 5.00%'));
    }
    html('rules', rules.join(''));

    const hold = plan?.entry > 0 && b.price > 0;
    $('targetGauge').hidden = !hold;
    if (hold) {
      const progress = plan.side * (b.price / plan.entry - 1);
      const target = Math.abs(plan.target / plan.entry - 1);
      const stop = Math.abs(plan.stop / plan.entry - 1);
      const limit = progress < 0 ? -stop : target;
      const amount = Math.min(100, 100 * Math.abs(progress) / Math.max(.0001, Math.abs(limit)));
      html(
        'targetGauge',
        '<svg width="32" height="32" viewBox="0 0 36 36" aria-hidden="true"><circle cx="18" cy="18" r="15"/>' +
          '<circle class="' + tone(progress) +
          '" cx="18" cy="18" r="15" pathLength="100" stroke-dasharray="' + amount + ' 100"/></svg>' +
          '<span><small>' + (plan.side > 0 ? '多头' : '空头') + ' · ' + intNum(plan.qty) +
          ' 股　' + (progress < 0 ? '止损' : '止盈') + '进度</small><b>' + tint(progress, pct) + ' / ' +
          pct(limit) + '</b></span>',
      );
    }

    text(
      'barStamp',
      s.bars.length
        ? '最新真实 K 线 ' + s.bars.at(-1)[0] + ' ET' + (b.quoteTime ? ' · 报价 ' + b.quoteTime.slice(11) + ' ET' : '')
        : '',
    );
    const has = !!s.bars.length;
    $('emptyPrice').hidden = has;
    $('candle').hidden = !has;
    if (has) {
      charts.candles(
        $('candle'),
        aggregate(s.bars, interval).slice(-156),
        s.chartFills || [],
        plan || null,
        s.chartSignals || [],
      );
    } else {
      text('idleTitle', s.loading ? '正在加载实时真实 K 线' : '暂无该股票实时 K 线');
      text('idleHint', s.error || s.sourceLabel || 'CNBC 实时美股行情');
    }

    const refSz = b.referenceSizing;
    const baseText = b.refVolume30m
      ? '20 日开盘均量 ' + intNum(b.refVolume30m) + ' · 14 日波动宽度 ' + pct(b.width14, false) + ' · 昨收 ' + cash(b.previousClose)
      : '';
    const refText = refSz && refSz.qty > 0
      ? '单股参考最优仓位 ' + intNum(refSz.qty) + ' 股 (' + cash(refSz.notional) + ' · ' + pct(refSz.weight, false) + ')'
      : '';
    html(
      'explain',
      '<span>' + esc(s.symbol) + ' · ' + esc(b.msg || '观察中') + '</span>' +
        '<span>' + esc(baseText) + '</span>' +
        '<span>' + esc(refText) + '</span>',
    );
  }

  function renderScanMatrix() {
    const s = state;
    text(
      'baselineNote',
      s.ready
        ? '交易日 ' + s.activeDay + ' · 20 日开盘量基准与 14 日波动边界全部取自真实历史交易日'
        : '等待实时数据',
    );
    if (!s.ready) {
      html('scanMatrix', empty('等待实时行情加载完成'));
      return;
    }
    html(
      'scanMatrix',
      table(
        [
          '标的',
          '实时现价',
          '日涨跌',
          '首 5m 振幅 (≥0.90%)',
          '开盘量比 (多≥1.15×/空≥1.25×)',
          '10:00 vs 均价',
          '末 5m 顺向 (≥−0.50%)',
          '突破确认系数',
          '按当前净值单股参考仓位',
          '判定结果',
        ],
        s.books.map((b) => {
          const rngOk = b.firstRange != null && b.firstRange + 1e-12 >= 0.009;
          const dirThresh = b.close1000 < b.open0930 ? 1.25 : 1.15;
          const rvOk = b.rv != null && b.rv >= dirThresh;
          const lastOk = b.signedLastMove != null && b.signedLastMove + 1e-12 >= -0.005;
          const vwapAligned = b.vwap != null && b.open0930 != null && b.close1000 != null && (
            (b.close1000 > b.open0930 && b.close1000 > b.vwap) ||
            (b.close1000 < b.open0930 && b.close1000 < b.vwap)
          );
          const dirText = b.open0930 != null && b.close1000 != null
            ? (b.close1000 > b.open0930 ? '偏多' : b.close1000 < b.open0930 ? '偏空' : '持平') +
              (vwapAligned ? ' · 同向 ✓' : ' · 背离')
            : '—';
          const extText = b.extensionFactor == null
            ? '—'
            : b.extensionFactor < 1
            ? `<span class="gold">${(b.extensionFactor * 100).toFixed(0)}% 减仓</span>`
            : '100%';
          const rsz = b.referenceSizing;
          const sizeText = rsz && rsz.qty > 0
            ? `${intNum(rsz.qty)} 股 <span class="muted">(${pct(rsz.weight, false)})</span>`
            : '0 股';
          const statusCls = b.selected ? 'good' : b.direction ? 'gold' : 'muted';
          return rowLink([
            `<b>${esc(b.symbol)}</b>`,
            cash(b.price),
            b.change == null ? '—' : ticks(b.change),
            b.firstRange == null ? '—' : `<span class="${rngOk ? 'good' : 'muted'}">${pct(b.firstRange, false)}</span>`,
            b.rv == null
              ? '—'
              : `<span class="depth ${rvOk ? 'good' : ''}"><svg viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true"><rect width="${
                Math.min(100, b.rv * 40)
              }" height="10"/></svg>${num(b.rv)}×</span>`,
            `<span class="${vwapAligned ? 'good' : 'muted'}">${esc(dirText)}</span>`,
            b.signedLastMove == null
              ? '—'
              : `<span class="${lastOk ? 'good' : 'bad'}">${pct(b.signedLastMove)}</span>`,
            extText,
            sizeText,
            `<b class="${statusCls}">${esc(b.msg || '—')}</b>`,
          ], b.symbol);
        }),
      ),
    );
  }

  function showLedger() {
    const s = state;
    active('ledgerTabs', 'ledger', ledger);
    let output;
    if (ledger === 'logs') {
      output = table(
        ['美东时间', '记录'],
        (s.logs || []).slice().reverse().map((x) => [esc(x.at), esc(x.reason)]),
        '暂无日志',
      );
    } else {
      const days = s.recentDays || [];
      output = table(
        ['交易日', '结论 / 标的', '方向', '最优股数', '仓位占比', '10:00 信号价', '限价', '10:05 真实开盘', '结果', '按当前净值盈亏'],
        days.map((d) => {
          const isCash = d.action === 'CASH';
          const row = [
            esc(d.day),
            isCash ? '<span class="muted">空仓观望</span>' : `<b>${esc(d.symbol)}</b>`,
            isCash ? '—' : `<span class="${d.side > 0 ? 'good' : 'bad'}">${d.side > 0 ? '做多' : '做空'}</span>`,
            isCash ? '0' : intNum(d.qty),
            isCash ? '0.00%' : pct(d.weight, false),
            cash(d.signalPrice),
            cash(d.limitPrice),
            cash(d.scheduledOpen),
            esc(d.status),
            isCash ? '<span class="muted">$0.00</span>' : tint(d.pnl),
          ];
          return isCash ? row : rowLink(row, d.symbol, d.day);
        }),
        s.source === 'schwab' ? '嘉信只读行情仅展示当日数据；切换至 CNBC 实时行情可查看近 12 个真实交易日复盘' : '暂无近期真实交易日数据',
      );
    }
    html(
      'ledgerRows',
      output +
        `<div class="foot">全部基于真实美股 5 分钟历史与实时报价计算，按当前实盘净值 ${cash(s.account.nav)}、单笔风险 ${num(s.config.risk)}% 实时核算。</div>`,
    );
  }

  function risk() {
    const s = state, acc = s.account, r = acc.limits;
    const off = !online || busy;
    text(
      'riskStatus',
      acc.frozen
        ? '已手动停止开仓'
        : acc.halted
        ? '触及暂停线'
        : acc.dailyHalt
        ? '日内熔断'
        : acc.drawdownScale <= 0.25
        ? '预算四分之一'
        : acc.drawdownScale <= 0.5
        ? '预算减半'
        : '正常满档',
    );
    html(
      'limits',
      kv('当前实盘净值 / 历史峰值', cash(acc.nav) + ' / ' + cash(acc.peak)) +
        kv('当前回撤', pct(acc.dd, false) + ' · ' + esc(acc.drawdownTierLabel)) +
        (r.quarter
          ? kv('减半 / 四分之一 / 暂停', [r.brake, r.quarter, r.trigger].map(limitPct).join(' / '))
          : kv('回撤降仓 / 自动暂停', limitPct(r.brake) + ' / ' + limitPct(r.trigger))) +
        kv('日亏损暂停 / 名义仓位上限', limitPct(r.daily) + ' / ' + limitPct(r.cap)) +
        kv('单笔风险预算上限', num(s.config.risk) + '% (' + cash(acc.nav * s.config.risk / 100) + ')') +
        kv('当前有效单笔预算', cash(acc.nav * s.config.risk / 100 * acc.drawdownScale)) +
        kv('实盘跟踪持仓', s.manualFill ? esc(s.manualFill.symbol) + ' × ' + intNum(s.manualFill.qty) + ' @ ' + cash(s.manualFill.entryPrice) : '未录入'),
    );
    text('freeze', acc.frozen ? '恢复允许新开仓' : '手动停止新开仓');
    $('freeze').disabled = off;
    html(
      'audit',
      table(['美东时间', '操作与行情记录'], (s.logs || []).slice().reverse().map((v) => [esc(v.at), esc(v.reason)])),
    );
  }

  const maxSymbols = () => setup?.research.maxSymbols ?? 13;
  function defaultConfig() {
    const { short, delay, symbols } = setup.research;
    return { ...setup.defaults, short, delay, symbols };
  }
  function pool(list = setup.research.symbols) {
    if (!list?.length) list = Object.keys(setup.stocks).slice(0, maxSymbols());
    $('pool').innerHTML = Object.keys(setup.stocks).sort().map((code) =>
      '<label class="check"><input type="checkbox" value="' + esc(code) + '" ' +
      (list.includes(code) ? 'checked' : '') + '>' + esc(code) + '</label>'
    ).join('');
    configStatus();
  }
  function configStatus() {
    const count = all('#pool :checked').length, maximum = maxSymbols();
    const broker = $('feedSelect').value === 'schwab';
    const notAllowed = broker && !setup?.broker;
    const msg = notAllowed
      ? '嘉信只读行情未授权，请先注入凭据或使用 CNBC 实时美股行情。'
      : !count || count > maximum
      ? '请选择 1 至 ' + maximum + ' 只股票。'
      : broker
      ? '将使用嘉信只读真实行情计算实盘最优仓位。'
      : '使用 CNBC 真实美股 5 分钟线与实时报价计算最优仓位。';
    text('settingsTip', msg);
    $('apply').disabled = !online || busy || !count || count > maximum || notAllowed ||
      settingsSession !== state?.session;
    all('#pool input').forEach((el) => el.disabled = !el.checked && count >= maximum);
    text('poolNote', count + ' / ' + maximum);
  }
  function setFields(cfg, acc) {
    for (const k of ['capital', 'slip', 'risk', 'borrow', 'commission', 'delay']) {
      $('config').elements.namedItem(k).value = cfg[k];
    }
    $('config').elements.namedItem('short').checked = !!cfg.short;
    $('peakInput').value = acc ? acc.peak : cfg.capital;
    $('dailyOpenInput').value = acc ? acc.dailyOpenNav : cfg.capital;
    riskPreview($('config'));
    pool(cfg.symbols);
  }
  function configure(preset) {
    if (!setup || !state) return;
    settingsSession = state.session;
    const src = preset?.source && ['live', 'schwab'].includes(preset.source) ? preset.source : state.source;
    $('feedSelect').value = src === 'schwab' && !setup.broker ? 'live' : src;
    const cfg = preset?.config || { ...state.config, capital: state.account.nav };
    const acc = preset?.config
      ? { peak: Math.max(cfg.capital, state.account.peak), dailyOpenNav: cfg.capital }
      : state.account;
    setFields(cfg, acc);
    configStatus();
    $('settings').showModal();
  }

  async function saveConfig(payload, successMsg) {
    if (!state || busy || !online) return false;
    busy = true;
    clearTimeout(timer);
    ++request;
    controls();
    try {
      state = await api('live/config', payload);
      symbol = state.symbol;
      render();
      if (successMsg) toast(successMsg);
      return true;
    } catch (err) {
      toast(err.message);
      if ($('settings').open) text('settingsTip', err.message);
      if (err.message.includes('重新加载')) setup = null;
      return false;
    } finally {
      busy = false;
      controls();
      timer = setTimeout(() => refresh(false), pollDelay());
    }
  }

  $('quickAccount').onsubmit = async (e) => {
    e.preventDefault();
    const nav = Number($('quickNav').value);
    let peak = Number($('quickPeak').value);
    const riskVal = Number($('quickRisk').value);
    const allowShort = $('quickShort').checked;
    if (peak < nav) {
      peak = nav;
      $('quickPeak').value = String(peak);
    }
    await saveConfig(
      {
        nav,
        peak,
        dailyOpenNav: nav,
        config: { ...state.config, capital: nav, risk: riskVal, short: allowShort },
      },
      '已按最新真实净值重算最优仓位',
    );
  };

  $('config').onsubmit = async (e) => {
    e.preventDefault();
    if (settingsSession !== state.session || $('apply').disabled) return;
    const cfg = {};
    for (const k of ['capital', 'slip', 'risk', 'borrow', 'commission', 'delay']) {
      cfg[k] = Number($('config').elements.namedItem(k).value);
    }
    cfg.short = $('config').elements.namedItem('short').checked;
    cfg.symbols = all('#pool :checked').map((el) => el.value);
    const nav = cfg.capital;
    let peak = Number($('peakInput').value);
    if (!Number.isFinite(peak) || peak < nav) peak = nav;
    const dailyOpenNav = Number($('dailyOpenInput').value) || nav;
    if (!cfg.symbols.length) {
      text('settingsTip', '请至少选择一只股票');
      return;
    }
    const ok = await saveConfig(
      { source: $('feedSelect').value, nav, peak, dailyOpenNav, config: cfg },
      '实盘账户参数已保存，已基于实时行情重算最优仓位',
    );
    if (ok) {
      $('settings').close();
      if (page !== 'desk') location.hash = 'desk';
    }
  };

  document.addEventListener('submit', async (e) => {
    if (e.target.id !== 'manualFillForm') return;
    e.preventDefault();
    if (!state || busy || !online) return;
    const form = e.target;
    const payload = {
      action: 'record',
      symbol: form.elements.namedItem('symbol').value,
      side: Number(form.elements.namedItem('side').value),
      qty: Number(form.elements.namedItem('qty').value),
      price: Number(form.elements.namedItem('price').value),
    };
    busy = true;
    controls();
    try {
      state = await api('live/fill', payload);
      symbol = state.symbol;
      render();
      toast('已录入实盘成交，正在按实时报价监控止损/止盈');
    } catch (err) {
      toast(err.message);
    } finally {
      busy = false;
      controls();
    }
  });

  function fillTable(rows) {
    return table(
      ['美东时间', '股票', '方向', '股数', '成交价', '费用', '净盈亏', '原因'],
      rows.slice().reverse().map((f) => [
        esc(f.at),
        esc(f.symbol),
        action(f),
        f.qty,
        cash(f.price),
        cash(f.cost),
        tint(f.pnl),
        esc(f.reason),
      ]),
      '当前区间没有成交',
    );
  }
  function download(rows, label) {
    if (!rows?.length) return toast('暂无可导出的记录');
    const keys = Object.keys(rows[0]);
    const data = [keys, ...rows.map((r) => keys.map((k) => r[k]))].map((row) =>
      row.map((x) => '"' + String(x ?? '').replaceAll('"', '""') + '"').join(',')
    ).join('\r\n');
    const href = URL.createObjectURL(new Blob(['\ufeff' + data], { type: 'text/csv;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = href;
    a.download = 'Alpha-Printer-' + label + '.csv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }

  let monitor = null,
    watchTimer,
    watchBusy = false,
    watchSymbol = '',
    watchDisplay = false,
    manualRead = false;
  function monitorControls() {
    const activeWatch = !!monitor?.active,
      blocked = watchBusy || !online || !setup?.watch || !setup?.broker || manualRead;
    $('watchStart').disabled = blocked || activeWatch;
    $('watchStop').disabled = blocked || !monitor?.day;
    $('watchSymbols').disabled = activeWatch || watchBusy;
    $('brokerBtn').disabled = !setup?.broker || !online || manualRead || activeWatch;
    $('brokerDay').disabled = $('brokerSymbol').disabled = activeWatch || manualRead;
  }
  function showBroker(r, code, date) {
    $('brokerData').hidden = false;
    $('brokerEmpty').hidden = true;
    charts.candles($('brokerChart'), r.bars, r.fills, null, []);
    html('brokerRows', fillTable(r.fills));
    text(
      'brokerMsg',
      code + ' · ' + date + ' · ' + r.fills.length + ' 笔 · ' + r.bars.length +
        ' 根已收盘 K 线。流水可能延迟。',
    );
  }
  function drawMonitor() {
    const m = monitor;
    if (!m) return;
    const msg = m.error ||
      (m.active
        ? '跟踪中 · 关闭页面后仍会读取'
        : m.day
        ? '已停止 · 仅保留最后快照'
        : '启动后切换页面不影响跟踪');
    text('watchMsg', msg + (m.updated ? ' · 更新于 ' + m.updated + ' ET' : ''));
    $('watchMsg').classList.toggle('bad', !!m.error);
    if (!m.symbols.includes(watchSymbol)) watchSymbol = m.symbols[0] || '';
    if (m.active) $('watchSymbols').value = m.symbols.join(', ');
    html(
      'watchList',
      m.symbols.map((code) =>
        '<button class="' + (watchSymbol === code && watchDisplay ? 'active' : '') + '" data-watch="' +
        esc(code) + '">' + esc(code) + '<small>' +
        (m.results[code] ? m.results[code].fills.length + ' 笔成交' : '正在读取') + '</small></button>'
      ).join(''),
    );
    if (watchDisplay) {
      clearBroker();
      if (watchSymbol) {
        $('brokerSymbol').value = watchSymbol;
        $('brokerDay').max = $('brokerDay').value = m.day;
        if (m.results[watchSymbol]) showBroker(m.results[watchSymbol], watchSymbol, m.day);
      } else watchDisplay = false;
    }
    monitorControls();
  }
  async function watch(act = 'status') {
    clearTimeout(watchTimer);
    if (watchBusy || !setup?.broker || !setup?.watch) return;
    if (
      act === 'start' &&
      !confirm(
        '允许本机后台按分钟读取所选股票的嘉信行情与成交？关闭页面后仍会继续读取，直到你停止、当日收盘或服务终止。',
      )
    ) return;
    watchBusy = true;
    monitorControls();
    try {
      const payload = { action: act };
      if (act === 'start') {
        payload.symbols = $('watchSymbols').value.trim().toUpperCase().split(/[,，\s]+/).filter(Boolean);
      }
      const prev = monitor;
      monitor = await api('schwab/watch', payload);
      if (monitor.active || (!prev && monitor.day)) watchDisplay = true;
      if (act === 'stop') {
        watchSymbol = '';
        watchDisplay = true;
      }
      drawMonitor();
    } catch (err) {
      text('watchMsg', '未能确认跟踪状态 · ' + err.message);
      $('watchMsg').classList.add('bad');
    } finally {
      watchBusy = false;
      monitorControls();
      if (monitor?.active || page === 'broker') watchTimer = setTimeout(() => watch(), 10000);
    }
  }
  $('watchStart').onclick = () => watch('start');
  $('watchStop').onclick = () => watch('stop');
  $('watchList').onclick = (e) => {
    const code = e.target.closest('[data-watch]')?.dataset.watch;
    if (code) {
      watchSymbol = code;
      watchDisplay = true;
      drawMonitor();
    }
  };
  function clearBroker() {
    $('brokerData').hidden = true;
    $('brokerEmpty').hidden = false;
    text('brokerMsg', '');
    html('brokerRows', '');
  }
  $('brokerSymbol').onchange = $('brokerDay').onchange = () => {
    watchDisplay = false;
    clearBroker();
  };
  $('brokerForm').onsubmit = async (e) => {
    e.preventDefault();
    if (!online || !setup?.broker || $('brokerBtn').disabled) return;
    manualRead = true;
    watchDisplay = false;
    monitorControls();
    const code = $('brokerSymbol').value, date = $('brokerDay').value;
    clearBroker();
    $('brokerBtn').disabled = $('brokerSymbol').disabled = $('brokerDay').disabled = true;
    text('brokerMsg', '正在读取嘉信…');
    try {
      const r = await api('schwab/day', { symbol: code, day: date });
      showBroker(r, code, date);
    } catch (err) {
      text('brokerMsg', err.message);
    } finally {
      manualRead = false;
      monitorControls();
    }
  };

  $('pool').onchange = configStatus;
  $('feedSelect').onchange = configStatus;

  document.addEventListener('click', async (e) => {
    const el = e.target.closest('button,[data-stock]');
    if (!el || el.disabled || !state) return;
    const d = el.dataset, a = d.act, s = state;
    if (d.stock) return select(d.stock, el.tagName === 'TR');
    if (d.min) {
      interval = +d.min;
      active('interval', 'min', d.min);
      renderPrice();
      return;
    }
    if (d.ledger) {
      ledger = d.ledger;
      showLedger();
      return;
    }
    switch (a) {
      case 'settings':
        configure();
        break;
      case 'refresh':
        busy = true;
        controls();
        try {
          state = await api('live/refresh', { symbol });
          symbol = state.symbol;
          render();
          toast('实时美股数据已更新');
        } catch (err) {
          toast(err.message);
        } finally {
          busy = false;
          controls();
        }
        break;
      case 'autoRefresh':
        await saveConfig({ autoRefresh: !s.autoRefresh }, s.autoRefresh ? '已关闭自动刷新' : '已开启实时自动刷新');
        break;
      case 'clearFill':
        busy = true;
        controls();
        try {
          state = await api('live/fill', { action: 'clear' });
          render();
          toast('已清除实盘成交跟踪');
        } catch (err) {
          toast(err.message);
        } finally {
          busy = false;
          controls();
        }
        break;
      case 'export':
        download(s.recentDays, 'live-recent-' + s.activeDay);
        break;
      case 'close':
        el.closest('dialog').close();
        break;
      case 'defaults':
        $('feedSelect').value = 'live';
        setFields(defaultConfig(), { peak: defaultConfig().capital, dailyOpenNav: defaultConfig().capital });
        configStatus();
        break;
      case 'all':
        pool();
        break;
      case 'freeze':
        await saveConfig(
          { frozen: !s.account.frozen },
          s.account.frozen ? '已恢复允许新开仓' : '已手动停止新开仓',
        );
        break;
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !busy) refresh(false);
  });
  navigation();
  refresh(false);
})();
