(() => {
  'use strict';
  const $ = (id) => document.getElementById(id), all = (css) => [...document.querySelectorAll(css)];
  const esc = (v) =>
    String(v ?? '').replace(
      /[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]),
    );
  const text = (id, v) => {
    if ($(id).textContent !== String(v)) $(id).textContent = v;
  };
  const html = (id, v) => {
    if ($(id)._markup !== v) {
      $(id).innerHTML = v;
      $(id)._markup = v;
    }
  };
  const fin = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const num = (v) => v == null ? '—' : fin.format(v);
  const cash = (v) => v == null ? '—' : (v < 0 ? '−' : '') + '$' + num(Math.abs(v));
  const sign = (v) => v > 0 ? '+' : v < 0 ? '−' : '';
  const pn = (v) => v == null ? '—' : sign(v) + '$' + num(Math.abs(v));
  const pct = (v, signed = true) => v == null ? '—' : (signed ? sign(v) : '') + num(Math.abs(v) * 100) + '%';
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
      attrs: `data-stock="${esc(s)}" data-day="${esc(day)}" class="${s === state.symbol ? 'chosen' : ''}"`,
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
    layers: 'm2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
    bank: 'm2 8 10-6 10 6zM3 21h18M5 11v7m5-7v7m4-7v7m5-7v7',
    shield: 'm12 2 9 4v5q-1 7-9 11-8-4-9-11V6zM8 11l3 3 5-5',
    settings:
      'M9 4 10 2h4l1 2 2 1 3-.2 2 4-2 2v2l2 2-2 4-3-.2-2 1-1 2h-4l-1-2-2-1-3 .2-2-4 2-2v-2L2 9l2-4 3 .2zM16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
    step: 'M5 4l11 8-11 8zM20 4v16',
    skip: 'M2 5l10 7-10 7zM12 5l10 7-10 7z',
    reset: 'M3 11a9 9 0 1 1 3 8M3 5v6h6',
    play: 'M6 4v16l13-8Z',
    pause: 'M6 4h4v16H6zM14 4h4v16h-4z',
    wallet: 'M21 8V6H4a2 2 0 0 1 0-4h14v4M2 4v15q0 2 2 2h17V9h-6a4 4 0 0 0 0 8h6M16 13h.1',
    scope: 'M12 2v5m0 10v5M2 12h5m10 0h5M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',
    swap: 'M2 7h18l-4-4m6 14H4l4 4',
    pulse: 'M2 13h5l3-9 4 16 3-10 2 3h3',
    right: 'M9 5l7 7-7 7',
    download: 'M12 3v12m-5-5 5 5 5-5M3 16v5h18v-5',
    plus: 'M12 4v16M4 12h16',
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
    report,
    study,
    page = 'desk',
    symbol = '',
    day = '',
    period = 'all',
    interval = 5,
    ledger = 'hold',
    panel = 'scenarios',
    follow = true;
  let busy = false,
    online = false,
    timer,
    noticeTimer,
    request = 0,
    studyRequest = 0,
    labRequest = 0,
    lastLab = '',
    settingsSession = '';
  const charts = window.DeskCharts;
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
    if (AbortSignal.timeout) opts.signal = AbortSignal.timeout(data?.files ? 90000 : 20000);
    if (data) {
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
    options('dataset', Object.entries(setup.datasets).map(([k, v]) => [k, v.name]));
    options('labKey', Object.entries(setup.datasets).map(([k, v]) => [k, v.name]), state?.key || 'archive');
    options('brokerSymbol', Object.entries(setup.stocks).sort().map(([k, v]) => [k, k + ' · ' + v]), 'NVDA');
    $('brokerDay').max = $('brokerDay').value = setup.today;
    text('brokerState', setup.broker ? '只读 · 已配置' : '嘉信未配置');
    $('brokerBtn').disabled = !setup.broker;
    text('allowed', '可用代码　' + Object.keys(setup.stocks).sort().join(' · '));
  }
  function navigation() {
    const name = location.hash.slice(1);
    page = ['desk', 'study', 'lab', 'risk', 'broker'].includes(name) ? name : 'desk';
    all('main section').forEach((el) => el.hidden = el.id !== page);
    all('nav a').forEach((el) => {
      el.classList.toggle('active', el.hash === '#' + page);
      if (el.hash === '#' + page) el.setAttribute('aria-current', 'page');
      else el.removeAttribute('aria-current');
    });
    window.scrollTo(0, 0);
    if (state) {
      render();
      if (page === 'study') {
        loadStudy(
          study?.session === state.session ? study.symbol : state.symbol,
          study?.session === state.session ? study.day : '',
        );
      }
      if (page === 'lab') loadLab();
      if (page === 'broker') {
        drawMonitor();
        watch();
      }
    }
  }
  window.addEventListener('hashchange', navigation);
  function query() {
    return 'state?' + new URLSearchParams({ symbol: follow ? '' : symbol, day, period });
  }
  async function refresh() {
    clearTimeout(timer);
    const id = ++request;
    try {
      if (!setup) await getSetup();
      if (id !== request) return;
      const view = query();
      let path = view;
      if (online && state?.version && state.view === view) {
        path += '&since=' + encodeURIComponent(state.version);
      }
      if (
        state && !state.preview && state.index && period === 'all' && state.points.length === state.index + 1
      ) {
        path += '&tail=' + encodeURIComponent(state.session + '.' + state.index);
      }
      const data = await api(path);
      if (id !== request) return;
      if (data.unchanged) {
        controls();
        return;
      }
      if (data.offset) {
        if (data.session !== state.session || state.points.length !== data.offset) {
          throw new Error('历史数据游标已改变，请刷新。');
        }
        data.points = state.points.concat(data.points);
      }
      data.view = view;
      const changed = data.session !== state?.session;
      if (changed && state && $('settings').open && settingsSession !== data.session) $('settings').close();
      if (!setup.datasets[data.key]) {
        await getSetup();
        if (id !== request) return;
      }
      if (changed) {
        study = null;
        $('labKey').value = data.key;
      }
      const before = state, reconnect = !online;
      state = data;
      online = true;
      symbol = state.symbol;
      day = state.pinned;
      $('connection').hidden = true;
      $('terminal').hidden = false;
      if (
        reconnect || changed || !before || before.view !== view || before.index !== data.index ||
        before.running !== data.running || before.note !== data.note || before.manual !== data.manual ||
        before.speed !== data.speed || before.logs.length !== data.logs.length || before.symbol !== symbol ||
        before.pinned !== day || before.preview !== data.preview ||
        before.points.length !== data.points.length || busy || !$('play').dataset.ready
      ) render();
      else controls();
      if (page === 'study' && changed) loadStudy(symbol);
      if (page === 'lab' && changed) loadLab();
      if (page === 'broker' && (changed || reconnect)) watch();
    } catch (err) {
      if (id !== request) return;
      online = false;
      setup = null;
      $('connection').hidden = false;
      text('connection', '交易台连接中断，显示最后快照。后台可能仍在运行，请检查本机服务。' + err.message);
      if (state) {
        controls();
        if (page === 'risk') risk();
      }
    } finally {
      if (id === request) {
        timer = setTimeout(
          refresh,
          !online ? 2200 : state.running ? (document.hidden ? 1500 : state.index > 8000 ? 500 : 245) : 1000,
        );
      }
    }
  }
  async function command(which, values = {}) {
    if (!state || busy || !online) return false;
    busy = true;
    clearTimeout(timer);
    ++request;
    controls();
    let ok = false;
    try {
      await api('paper', { session: state.session, action: which, ...values });
      if (which === 'reset') {
        follow = true;
        symbol = day = '';
        ledger = 'hold';
        period = 'all';
        active('period', 'period', period);
      }
      ok = true;
    } catch (err) {
      toast(err.message);
      if (err.message.includes('重新加载')) setup = null;
    } finally {
      busy = false;
      await refresh();
    }
    return ok;
  }
  function active(id, name, value) {
    $(id).querySelectorAll('button').forEach((el) => {
      const on = el.dataset[name] === String(value);
      el.classList.toggle('active', on);
      el.setAttribute('aria-pressed', String(on));
    });
  }
  function select(s, d = '', scroll = false) {
    if (!state || busy) return;
    symbol = s;
    day = d;
    follow = false;
    text('follow', '跟随成交');
    $('follow').classList.remove('active');
    $('follow').setAttribute('aria-pressed', 'false');
    refresh();
    if (scroll) $('candle').closest('article').scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
  function controls() {
    const s = state, lock = !online || busy || s.blocked || !!s.error;
    const paused = lock || s.waiting || s.done, run = s.running;
    text('balance', cash(s.account));
    html(
      'status',
      `<i></i>${
        !online
          ? '连接中断'
          : s.error
          ? '任务异常'
          : s.blocked
          ? '故障锁定'
          : s.waiting
          ? '待确认'
          : s.done
          ? '模拟完成'
          : run
          ? '模拟运行中'
          : s.index
          ? '模拟已暂停'
          : '模拟待机'
      }`,
    );
    $('status').className = 'badge ' + (s.blocked || s.error || !online ? 'bad' : run ? 'good' : '');
    text('clock', s.clock);
    text(
      'progress',
      '进度 ' + (s.index / s.total * 100).toFixed(1) + '% · ' + (setup?.datasets?.[s.key]?.name || '离线'),
    );
    $('mode').value = s.manual ? 'manual' : 'auto';
    $('mode').disabled = lock || s.done;
    $('speed').value = s.speed;
    $('speed').disabled = lock || s.done;
    html(
      'play',
      icon(run ? 'pause' : 'play') +
        (run ? '暂停模拟' : s.done ? '重新模拟' : s.index ? '继续模拟' : '启动模拟'),
    );
    $('play').dataset.ready = '1';
    $('play').disabled = lock || s.waiting;
    all('[data-act="step"],[data-act="next"]').forEach((el) => el.disabled = paused || run);
    document.querySelector('[data-act="reset"]').disabled = lock || run || s.waiting;
    const msg = s.error ||
      (s.blocked
        ? '交易已锁定。请到「风控接管」核对模拟委托。'
        : s.exitNext
        ? '计划在下根开盘平仓 · ' + s.exitNext
        : s.halted
        ? '已触发组合熔断，停止新开仓。'
        : s.dailyHalt
        ? '当日亏损触及限制，停止当日新开仓。'
        : s.frozen
        ? '已停止新开仓，持仓退出规则继续生效。'
        : s.strict && !s.books.some((b) => b.enabled)
        ? '严格筛选下暂无合格股票，模拟账户保持现金。'
        : s.key === 'sample'
        ? '流程演练专用。行情存在拼接疑点，量能单位待核实。'
        : '');
    text('notice', msg);
    $('notice').hidden = !msg;
    const p = s.pending;
    $('approval').hidden = !s.waiting || s.blocked;
    if (s.waiting && !s.blocked) {
      html(
        'approval',
        `<div class="row"><div class="line"><strong>模拟跟单 · ${esc(p.signal)}</strong><b>${esc(p.symbol)} ${
          p.side > 0 ? '买入' : '卖空'
        } ${p.qty} 股</b><span>限价 ${cash(p.limit)}　参考止损 ${cash(p.stop)}　目标 ${
          cash(p.target)
        }</span></div><div class="line"><button data-act="skip">跳过</button><button class="primary" data-act="accept">确认模拟委托</button></div></div>`,
      );
      $('approval').querySelectorAll('button').forEach((el) => el.disabled = lock);
    }
    if ($('settings').open) configStatus();
    monitorControls();
    if (setup) {
      text('source', setup.datasets[s.key].name + ' · ' + s.start + ' — ' + s.end + ' · 5 分钟历史回放');
    }
  }
  function render() {
    controls();
    if (page === 'desk') desk();
    if (page === 'risk') risk();
  }
  function desk() {
    const s = state, m = s.stats;
    const key = s.books.map((b) => b.symbol).join();
    const bar = $('tickers');
    if (bar.dataset.key !== key) {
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
      if (on && !el.classList.contains('active') && follow && bar.clientWidth < bar.scrollWidth) {
        bar.scrollLeft = Math.max(0, el.offsetLeft - bar.offsetLeft - 70);
      }
      el.classList.toggle('active', on);
      el.setAttribute('aria-pressed', String(on));
      el.title = b.name + ' · ' + b.count + ' 笔成交 · ' + (b.enabled ? '在选股范围' : '仅观察');
      el.querySelector('.price').textContent = num(b.price);
      el.querySelector('.graph').innerHTML = spark(b);
      el.querySelector('.result').innerHTML = ticks(b.change) + `<small>盈亏 ${tint(b.pnl)}</small>`;
    });
    $('preview').hidden = !s.preview;
    text(
      'strategy',
      s.preview
        ? '区间突破 · 预览截至 ' + s.day
        : (s.strict ? '严格筛选' : '区间突破') + ' · ' + (s.config.short ? '多空' : '只做多') + ' · ' +
          s.config.slip + ' bp / 边',
    );
    text('pnl', pn(m.pnl));
    $('pnl').className = 'big ' + tone(m.pnl) + (pn(m.pnl).length >= 12 ? ' long' : '');
    text('navLabel', s.preview ? '预览净值' : '账户净值');
    text('nav', cash(m.nav));
    html('roi', tint(m.total, pct));
    html(
      'stats',
      cell('浮动盈亏', tint(m.floating)) + cell('已实现', tint(m.realized)) +
        cell('最大回撤', pct(m.mdd, false)) + cell('平仓笔数', m.trades) + cell('胜率', pct(m.win, false)) +
        cell('盈亏比', num(m.payoff)),
    );
    charts.equity($('line'), s.points, s.events, s.config.capital);
    renderPrice();
    micro();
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
    const s = state, b = s.books.find((v) => v.symbol === s.symbol);
    const fills = s.events.filter((f) => f.symbol === s.symbol),
      sig = s.signals.filter((f) => f.symbol === s.symbol);
    const pinned = !!s.pinned, price = s.bars.at(-1)?.[4] ?? b.price;
    const up = s.books.filter((x) => x.price > x.mid).length / s.books.length;
    const down = s.books.filter((x) => x.price < x.mid).length / s.books.length;
    const breadth = b.direction === -1 ? down : up;
    const plan = !pinned && [s.position, s.pending].find((p) => p?.symbol === s.symbol);
    html('coin', coin(s.symbol));
    text('ticker', s.symbol);
    text('px', num(price));
    html('change', pinned ? '' : tint(b.change, pct));
    html(
      'rules',
      pinned ? badge(false, '复盘 ' + s.pinned) : badge(
        !!b.direction,
        b.direction === 1 ? '向上突破' : b.direction === -1 ? '向下突破' : '等待突破',
      ) +
        badge(b.rv >= 1.2, '量比 ' + num(b.rv)) +
        badge(
          breadth >= .55,
          (b.direction === -1 ? '下跌' : '上涨') + '广度 ' + (b.mid ? pct(breadth, false) : '—'),
        ) +
        badge(!!plan, plan ? '保护计划' : '止盈 1.8R'),
    );
    $('last').disabled = !fills.length;
    $('follow').classList.toggle('active', follow);
    $('follow').setAttribute('aria-pressed', String(follow));
    text('follow', follow ? '✓ 跟随成交' : '跟随成交');
    const days = new Set(fills.map((f) => f.at.slice(0, 10)));
    options('day', [
      ['', s.preview ? '预览 · ' + s.day : '跟随 · ' + s.day],
      ...s.days.slice().reverse().map((d) => [d, d + (days.has(d) ? ' · 成交' : '')]),
    ], s.pinned);
    charts.candles($('candle'), aggregate(s.bars, interval), fills, plan || null, sig);
    const time = s.bars.at(-1)?.[0]?.slice(0, 10);
    const detail = fills.filter((f) => f.at.startsWith(time)).map((f) =>
      `${action(f)} ${f.at.slice(11)} · ${num(f.price)} × ${f.qty}`
    );
    html(
      'explain',
      `<span>${s.preview ? '历史预览' : '模拟账户'}　<b>${esc(time)} · ${esc(s.symbol)}</b>　${
        detail.length ? detail.join('　') : '当日暂无成交'
      }</span><span>${
        plan
          ? '止损 ' + num(plan.stop) + '　止盈 ' + num(plan.target)
          : pinned
          ? '固定复盘日期 · 模拟时钟独立运行'
          : esc(b.msg)
      }　·　${fills.length} 笔成交</span>`,
    );
  }
  function fillTable(rows, interactive = false) {
    return table(
      ['美东时间', '股票', '方向', '股数', '成交价', '费用', '净盈亏', '原因'],
      rows.slice().reverse().map((f) => {
        const row = [
          esc(f.at),
          esc(f.symbol),
          action(f),
          f.qty,
          cash(f.price),
          cash(f.cost),
          tint(f.pnl),
          esc(f.reason),
        ];
        return interactive ? rowLink(row, f.symbol, f.at.slice(0, 10)) : row;
      }),
      '当前区间没有成交',
    );
  }
  function micro() {
    const s = state;
    html(
      'scan',
      table(
        ['标的', '最新价', '量比', '状态'],
        s.books.map((b) => rowLink([esc(b.symbol), num(b.price), num(b.rv), esc(b.msg)], b.symbol)),
      ),
    );
    html(
      'recent',
      table(
        ['时间', '标的', '方向', '价格', '净盈亏'],
        s.events.slice(-7).reverse().map((f) =>
          rowLink(
            [
              f.at.slice(11),
              esc(f.symbol),
              action(f),
              num(f.price),
              tint(f.pnl),
            ],
            f.symbol,
            f.at.slice(0, 10),
          )
        ),
        '等待第一笔模拟成交',
      ),
    );
    const logs = s.preview
      ? s.events.slice(-10).map((f) => ({
        at: f.at,
        reason: f.action + ' ' + f.symbol + ' × ' + f.qty + ' · ' + f.reason,
      }))
      : s.logs.slice(-10);
    if (!s.preview) logs.push({ at: s.clock, reason: s.note });
    text('logSource', s.preview ? '历史预览' : '模拟 · ET');
    html(
      'decisions',
      logs.reverse().map((x) =>
        `<div class="item"><time>${esc(x.at.slice(5))}</time><span class="${
          /买入|止盈/.test(x.reason) ? 'good' : /止损|熔断|暂停/.test(x.reason) ? 'bad' : ''
        }">${esc(x.reason)}</span></div>`
      ).join('') || empty('暂无记录'),
    );
  }
  function showLedger() {
    const s = state, p = s.position;
    active('ledgerTabs', 'ledger', ledger);
    let output;
    if (ledger === 'events') output = fillTable(s.events, true);
    else if (ledger === 'signals') {
      output = table(
        ['信号时间', '股票', '方向', '股数', '参考价', '限价', '初始止损', '初始目标', '状态'],
        s.signals.slice().reverse().map((v) =>
          rowLink(
            [
              esc(v.at),
              esc(v.symbol),
              v.side === 1 ? '买入' : '卖空',
              v.qty,
              num(v.price),
              num(v.limit),
              num(v.stop),
              num(v.target),
              esc(v.status),
            ],
            v.symbol,
            v.at.slice(0, 10),
          )
        ),
        '还没有符合条件的信号',
      );
    } else {output = table(
        ['股票', '方向', '持股', '开仓时间', '成本', '最新价', '止损', '目标', '浮动盈亏'],
        p
          ? [
            rowLink([
              esc(p.symbol),
              p.side === 1 ? '多' : '空',
              p.qty,
              esc(p.opened),
              num(p.entry),
              num(p.mark),
              num(p.stop),
              num(p.target),
              tint(p.floating),
            ], p.symbol),
          ]
          : [],
        s.pending
          ? '待执行 · ' + s.pending.symbol + ' × ' + s.pending.qty
          : '当前空仓 · ' + (s.preview ? '历史预览已结束' : s.note),
      );}
    html(
      'ledgerRows',
      output +
        `<div class="foot">${s.preview ? '历史预览' : '本次模拟'}　现金 ${cash(s.stats.cash)}　累计费用 ${
          cash(s.stats.fees)
        }　滑点影响 ${cash(s.stats.impact)}（已计入成交价）</div>`,
    );
  }
  function risk() {
    const s = state, off = s.done || !online || s.blocked || !!s.error || busy;
    text(
      'riskStatus',
      s.blocked ? '锁定' : s.halted || s.dailyHalt ? '熔断' : s.frozen ? '禁止开仓' : '保护中',
    );
    html(
      'limits',
      kv('当前回撤 / 降仓 / 熔断', pct(s.accountDD, false) + ' / 4% / 6%') +
        kv('日亏损熔断 / 回撤目标', '0.75% / < 10%') +
        kv('单笔风险 / 名义仓位目标', num(s.config.risk) + '% / 20%') +
        kv('日内开仓上限 / 尾盘清仓', '3 笔 / 15:50 ET') +
        kv('当前持仓', s.position ? esc(s.position.symbol) + ' × ' + s.position.qty : '空仓'),
    );
    text('freeze', s.frozen ? '恢复开仓' : '停止开仓');
    $('freeze').disabled = off || s.halted || s.dailyHalt || !!s.exitNext;
    $('flatten').disabled = off || !s.position || !!s.exitNext;
    html(
      'fault',
      s.blocked
        ? '<p class="gold">已暂停。仅在确认委托终态后解除锁定，解除后仍停止开仓。</p><div class="line wrapline"><button data-act="filled">演练已成交</button><button data-act="canceled">演练已撤销</button></div>'
        : '<button class="danger" data-act="fault">模拟接口超时</button>',
    );
    $('fault').querySelectorAll('button').forEach((b) =>
      b.disabled = !online || busy || (!s.blocked && s.done)
    );
    html(
      'audit',
      table(['美东时间', '操作'], s.logs.slice().reverse().map((v) => [esc(v.at), esc(v.reason)])),
    );
  }
  async function loadStudy(code, date = '') {
    const id = ++studyRequest;
    options('studySymbol', state.books.map((b) => [b.symbol, b.symbol]), code);
    text('studyName', setup?.stocks[code] || code);
    text('studyNote', '正在计算独立账户…');
    $('prevHit').disabled = $('nextHit').disabled = $('studyDay').disabled = true;
    $('studyChart').hidden = true;
    html('studyRows', '');
    try {
      const result = await api('study?' + new URLSearchParams({ symbol: code, day: date }));
      if (id !== studyRequest || result.session !== state.session) return;
      study = result;
      const hits = new Set(study.hits);
      options(
        'studyDay',
        study.days.slice().reverse().map((d) => [d, d + (hits.has(d) ? ' · 成交' : '')]),
        study.day,
      );
      $('prevHit').disabled = !study.hits.some((d) => d < study.day);
      $('nextHit').disabled = !study.hits.some((d) => d > study.day);
      $('studyDay').disabled = false;
      text('studyNote', '可见至 ' + study.until + ' ET · 5m');
      $('studyChart').hidden = false;
      charts.candles($('studyChart'), study.bars, study.events, null, study.signals);
      html('studyRows', fillTable(study.events));
    } catch (err) {
      if (id === studyRequest) text('studyNote', err.message);
    }
  }
  async function loadLab() {
    const id = ++labRequest, key = $('labKey').value || state.key;
    $('report').hidden = true;
    text('labError', '读取固定报告…');
    try {
      const r = lastLab === key && report ? report : await api('report?key=' + encodeURIComponent(key));
      if (id !== labRequest) return;
      lastLab = key;
      report = r;
      text('labError', '');
      $('report').hidden = false;
      const m = r.scenarios[0], b = r.bootstrap;
      text('labRange', m.start + ' — ' + m.end + ' · ' + m.days + ' 日');
      html(
        'labStats',
        cell('总收益率', tint(m.total, pct)) + cell('最大回撤', pct(m.mdd, false)) +
          cell('年化夏普', num(m.sharpe)) + cell('胜率', pct(m.win, false)) + cell('盈亏比', num(m.payoff)) +
          cell('已平仓', m.trades + ' 笔'),
      );
      let peak = r.config.capital;
      const path = r.daily.map((v) => {
        peak = Math.max(v.nav, peak);
        return [v.day + ' 16:00', v.nav, 1 - v.nav / peak];
      });
      charts.equity($('labLine'), [[m.start + ' 09:30', r.config.capital, 0], ...path], [], r.config.capital);
      text(
        'labCaption',
        '初始 ' + cash(r.config.capital) + ' · 单边 ' + r.config.slip + ' bp · 费用 ' + cash(m.fees) +
          ' · 滑点影响 ' + cash(m.impact) + '。' + setup.datasets[key].note,
      );
      html(
        'bootstrap',
        kv('5 日区块重采样', b.n + ' 条路径') + kv('收益第 5 / 95 百分位', pct(b.lo) + ' / ' + pct(b.hi)) +
          kv('日终回撤第 95 百分位', pct(b.dd95, false)) + kv('日终回撤超 10% 的路径', pct(b.exceed, false)) +
          (r.audit ? kv('5 分钟回撤超 10% 的路径', pct(r.audit.five_min_dd_gt10, false)) : '') +
          kv('亏损路径占比', pct(b.loss, false)) +
          '<p>重采样只反映样本内路径敏感性，无法推断未来胜率或最大亏损。</p>',
      );
      html(
        'checks',
        r.checks.map(([label, pass]) =>
          kv(label, pass ? '<span class="good">通过</span>' : '<span class="bad">未通过</span>')
        ).join('') +
          (r.screen ? kv('严格筛选通过次数', r.screen.selections + ' / ' + r.screen.eligibility_checks) : ''),
      );
      matrix();
    } catch (err) {
      if (id === labRequest) text('labError', err.message);
    }
  }
  function matrix() {
    if (!report) return;
    const labels = { late: '尾盘动量', leader: '相对强度', morning: '早盘反转', afternoon: '午后反转' };
    const rows = report[panel];
    active('panels', 'panel', panel);
    html(
      'matrix',
      table(
        ['情景', '收益率', '最大回撤', '夏普', '笔数', '胜率', '盈亏比', '单笔期望', '费用', '滑点影响'],
        rows.map((m) => [
          esc(
            m.label || m.symbol ||
              (m.model ? labels[m.model] + ' · ' + m.slip + ' bp' : m.start + ' — ' + m.end),
          ),
          tint(m.total, pct),
          pct(m.mdd, false),
          num(m.sharpe),
          m.trades,
          pct(m.win, false),
          num(m.payoff),
          tint(m.expectancy),
          cash(m.fees),
          cash(m.impact),
        ]),
      ),
    );
    const tips = {
      scenarios: '相对固定基准单独改变冲击成本、额外等待时间或方向。',
      blocks: '每 20 个交易日独立重置本金，最后一个窗口可能不足 20 日。',
      symbols: '每只股票单独入场，广度按全池计算。单股收益不可直接相加。',
      other: '同一历史已多次用于研究。额外模型结果仅供比较。',
    };
    text('matrixNote', tips[panel]);
  }
  function configStatus() {
    const s = state;
    $('apply').disabled = !online || busy || s.running || s.blocked || s.waiting || !!s.error ||
      s.session !== settingsSession;
    text(
      'settingsTip',
      s.blocked
        ? '请先核对故障委托。'
        : s.running || s.waiting
        ? '你可以查看设置。应用前请暂停模拟并处理待确认信号。'
        : $('strict').value === '1'
        ? '严格筛选目前没有合格股票，账户将保持现金。'
        : '配置仅影响模拟。应用后会重置当前账户和交易记录。',
    );
  }
  function pool(symbols = []) {
    const d = setup.datasets[$('dataset').value];
    $('pool').innerHTML = d.symbols.map((s) =>
      `<label class="check"><input type="checkbox" value="${esc(s)}" ${
        !symbols.length || symbols.includes(s) ? 'checked' : ''
      }>${esc(s)}</label>`
    ).join('');
    text('poolNote', d.note);
  }
  function setFields(cfg) {
    for (const k of ['capital', 'slip', 'risk', 'borrow', 'commission', 'delay']) {
      $('config').elements.namedItem(k).value = cfg[k];
    }
    $('config').elements.namedItem('short').checked = cfg.short;
    pool(cfg.symbols);
  }
  function configure() {
    if (!setup || !state) return;
    settingsSession = state.session;
    $('dataset').value = state.key;
    $('strict').value = state.strict ? '1' : '0';
    setFields(state.config);
    configStatus();
    $('settings').showModal();
  }
  async function reset(cfg = state.config, key = state.key, strict = state.strict) {
    if (state.index && !confirm('重置将清除本次模拟持仓、进度与记录，是否继续？')) return false;
    return command('reset', { config: cfg, key, strict, speed: state.speed, manual: state.manual });
  }
  $('config').onsubmit = async (e) => {
    e.preventDefault();
    if (settingsSession !== state.session || $('apply').disabled) return;
    const cfg = {};
    for (const k of ['capital', 'slip', 'risk', 'borrow', 'commission', 'delay']) {
      cfg[k] = Number($('config').elements.namedItem(k).value);
    }
    cfg.short = $('config').elements.namedItem('short').checked;
    cfg.symbols = all('#pool :checked').map((el) => el.value);
    if (!cfg.symbols.length) {
      text('settingsTip', '请至少选择一只股票');
      return;
    }
    if (cfg.symbols.length === all('#pool input').length) cfg.symbols = [];
    if (await reset(cfg, $('dataset').value, $('strict').value === '1')) {
      $('settings').close();
      toast('已新建模拟账户');
    } else text('settingsTip', '未重置账户，请确认当前交易状态与设置。');
  };
  async function upload() {
    const list = [...$('files').files], btn = document.querySelector('[data-act="upload"]');
    try {
      btn.disabled = true;
      if (!list.length || list.reduce((s, f) => s + f.size, 0) > 30 * 1024 * 1024) {
        throw new Error('请选择合计不超过 30 MiB 的 CSV 文件。');
      }
      const files = {};
      for (const f of list) {
        const code = f.name.toUpperCase().replace(/\.CSV$/, '');
        if (!Object.hasOwn(setup.stocks, code) || Object.hasOwn(files, code)) {
          throw new Error('股票代码重复或不在白名单中');
        }
        files[code] = await f.text();
      }
      text('importNote', '正在导入并核验…');
      const r = await api('import', { files });
      await getSetup();
      $('importModal').close();
      configure();
      $('dataset').value = 'custom';
      pool();
      text('poolNote', '已导入 ' + r.days + ' 个共同交易日。核对参数后应用至新模拟。');
    } catch (err) {
      text('importNote', err.message);
    } finally {
      btn.disabled = false;
    }
  }
  function download(rows, label) {
    if (!rows?.length) return toast('暂无可导出的成交');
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
    const active = !!monitor?.active,
      blocked = watchBusy || !online || !setup?.watch || !setup?.broker || manualRead;
    $('watchStart').disabled = blocked || active;
    $('watchStop').disabled = blocked || !monitor?.day;
    $('watchSymbols').disabled = active || watchBusy;
    $('brokerBtn').disabled = !setup?.broker || !online || manualRead || active;
    $('brokerDay').disabled = $('brokerSymbol').disabled = active || manualRead;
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
  async function watch(action = 'status') {
    clearTimeout(watchTimer);
    if (watchBusy || !setup?.broker || !setup?.watch) return;
    if (
      action === 'start' &&
      !confirm(
        '允许本机后台按分钟读取所选股票的嘉信行情与成交？关闭页面后仍会继续读取，直到你停止、当日收盘或服务终止。',
      )
    ) return;
    watchBusy = true;
    monitorControls();
    try {
      const payload = { action };
      if (action === 'start') {
        payload.symbols = $('watchSymbols').value.trim().toUpperCase().split(/[,，\s]+/).filter(Boolean);
      }
      const prev = monitor;
      monitor = await api('schwab/watch', payload);
      if (monitor.active || (!prev && monitor.day)) watchDisplay = true;
      if (action === 'stop') {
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
  $('mode').onchange = (e) => command('manual', { manual: e.target.value === 'manual' });
  $('speed').onchange = (e) => command('speed', { speed: Number(e.target.value) });
  $('day').onchange = (e) => select(state.symbol, e.target.value);
  $('studySymbol').onchange = (e) => loadStudy(e.target.value);
  $('studyDay').onchange = (e) => loadStudy(study.symbol, e.target.value);
  $('prevHit').onclick = () => loadStudy(study.symbol, study.hits.filter((d) => d < study.day).at(-1));
  $('nextHit').onclick = () => loadStudy(study.symbol, study.hits.find((d) => d > study.day));
  $('dataset').onchange = () => pool();
  $('strict').onchange = configStatus;
  $('labKey').onchange = loadLab;
  $('line').addEventListener('selectfill', (e) => select(e.detail.symbol, e.detail.at.slice(0, 10), true));
  document.addEventListener('click', async (e) => {
    const el = e.target.closest('button,[data-stock]');
    if (!el || el.disabled || !state) return;
    const d = el.dataset, a = d.act, s = state;
    if (d.stock) return select(d.stock, d.day || '', el.tagName === 'TR');
    if (d.min) {
      interval = +d.min;
      active('interval', 'min', d.min);
      renderPrice();
      return;
    }
    if (d.period) {
      period = d.period;
      active('period', 'period', period);
      refresh();
      return;
    }
    if (d.ledger) {
      ledger = d.ledger;
      showLedger();
      return;
    }
    if (d.panel) {
      panel = d.panel;
      matrix();
      return;
    }
    switch (a) {
      case 'settings':
        configure();
        break;
      case 'toggle':
        if (s.done) await reset();
        else await command(s.running ? 'pause' : 'play');
        break;
      case 'next':
      case 'step':
        await command(a);
        break;
      case 'reset':
        await reset();
        break;
      case 'skip':
      case 'accept':
        if (s.pending) await command(a, { signal: s.pending.signal });
        break;
      case 'follow':
        follow = !follow;
        day = '';
        renderPrice();
        refresh();
        break;
      case 'last': {
        const f = s.events.filter((f) => f.symbol === s.symbol).at(-1);
        if (f) select(f.symbol, f.at.slice(0, 10));
        break;
      }
      case 'ledger':
        ledger = 'events';
        showLedger();
        $('ledger').scrollIntoView({ behavior: 'smooth' });
        break;
      case 'export':
        download(s.events, s.preview ? 'preview' : s.key + '-' + s.day);
        break;
      case 'labExport':
        if (report && !$('report').hidden) download(report.trades, report.key + '-research');
        break;
      case 'close':
        el.closest('dialog').close();
        break;
      case 'defaults':
        $('strict').value = '0';
        setFields(setup.defaults);
        configStatus();
        break;
      case 'all':
        pool();
        break;
      case 'import':
        $('importModal').showModal();
        break;
      case 'upload':
        await upload();
        break;
      case 'freeze':
        await command(s.frozen ? 'unfreeze' : 'freeze');
        break;
      case 'flatten':
        if (s.position && confirm('冻结新开仓，在下一根开盘模拟平掉 ' + s.position.symbol + ' 的仓位？')) {
          await command(a, { symbol: s.position.symbol, opened: s.position.opened });
        }
        break;
      case 'fault':
        if (confirm('开始接口超时演练？模拟会暂停并锁定，直到手动核对。')) await command(a);
        break;
      case 'filled':
      case 'canceled':
        if (confirm('确认已核对演练委托终态？本操作不产生或补发任何成交。')) {
          await command('reconcile', { outcome: a });
        }
        break;
    }
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !busy) refresh();
  });
  navigation();
  refresh();
})();
