'use strict';
// Historical workspaces never call the paper-account mutation endpoint.
globalThis.createLab = function (
  {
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
  },
) {
  let conf,
    range,
    run,
    lastParams,
    sourceKey = 'market',
    activePage = '',
    pinned = '',
    view = 'trades';
  let seq = 0,
    lookup = 0,
    detailRequest = 0,
    stressRequest = 0,
    busy = false,
    initialized = false,
    exportRows = [];
  const isoShift = (date, days) =>
    new Date(Date.parse(date + 'T00:00:00Z') + 86400000 * days).toISOString().slice(0, 10);
  const trailingYears = (end, years) => {
    const stop = new Date(isoShift(end, 1) + 'T00:00:00Z');
    const month = stop.getUTCMonth();
    stop.setUTCFullYear(stop.getUTCFullYear() - years);
    if (stop.getUTCMonth() !== month) stop.setUTCDate(0);
    return stop.toISOString().slice(0, 10);
  };
  const latest = (a, b) => a > b ? a : b;
  function stepState() {
    const a = $('from').value, b = $('to').value;
    const invalid = !range || !a || !b || a > b || a < range.days[0] || b > range.end;
    $('blockBack').disabled = invalid || a <= range.days[0];
    $('blockNext').disabled = invalid || b >= range.end;
  }
  function stepBlock(sign) {
    if (!range) return;
    const a = $('from').value, b = $('to').value;
    if (!a || !b || a > b) return;
    const length = Math.round((Date.parse(b) - Date.parse(a)) / 86400000);
    const earliest = range.days[0], lastStart = isoShift(range.end, -length);
    let start = isoShift(a, sign * (length + 1));
    if (start < earliest) start = earliest;
    if (start > lastStart) start = lastStart;
    $('from').value = start;
    $('to').value = isoShift(start, length);
    active('presets', 'span', '');
    runTest();
  }
  const pc = (v) => pct(v, false);
  const form = $('runForm');
  const formFields = ['capital', 'slip', 'risk', 'commission', 'delay', 'borrow'];
  const cfg = () => Object.fromEntries(formFields.map((k) => [k, Number(form.elements.namedItem(k).value)]));
  const number = (v) => v == null ? '—' : String(v);
  const filters = () => all('#universe input:checked').map((el) => el.value);
  const portfolioView = () => ['years', 'windows', 'scenarios', 'symbols'].includes(view);
  const sel = (s) => s.slice(11, 16);
  const names = (d) => d.symbols.filter((x) => x.trades).map((x) => x.symbol).join(' · ') || '空仓';
  const clickable = (data, attrs) => Object.assign(data, { attrs });
  const go = (s, d) =>
    `data-inspect="${esc(s)}" data-session="${esc(d)}" tabindex="0" role="button" aria-label="${esc(s)} ${
      esc(d)
    } 买卖点"`;
  const clickLabel = (s) => `<span class="symbolLink">${esc(s)} ↗</span>`;
  const pool = () =>
    html(
      'universe',
      range.symbols.map((s) =>
        `<label class="pick"><input type="checkbox" checked value="${esc(s)}">${esc(s)}</label>`
      ).join(''),
    );
  const status = (message, bad = false) => {
    $('labError').hidden = !message;
    $('labError').classList.toggle('bad', bad);
    text('labError', message);
  };
  function setup(data) {
    const updated = conf && JSON.stringify(data.research) !== JSON.stringify(conf.research);
    conf = data;
    $('review').hidden = !data.review;
    text('modelName', data.models[data.research.model]);
    if (!$('labFields').children.length) $('labFields').innerHTML = $('costFields').innerHTML;
    if (updated) {
      ++lookup;
      ++seq;
      ++stressRequest;
      initialized = false;
      range = run = null;
      $('report').hidden = true;
    }
  }
  function defaults() {
    const { short, delay } = conf.research;
    const symbols = range.defaults ?? conf.research.symbols;
    const values = { ...conf.defaults, delay };
    for (const key of formFields) form.elements.namedItem(key).value = values[key];
    form.elements.namedItem('short').checked = short;
    riskPreview(form);
    all('#universe input').forEach((el) => el.checked = !symbols?.length || symbols.includes(el.value));
  }
  function setPreset(which) {
    if (!range) return;
    const start = range.days[0], end = range.end;
    const periods = { full: start, 365: trailingYears(end, 1), 1095: trailingYears(end, 3), 1825: trailingYears(end, 5) };
    $('from').value = latest(start, periods[which] ?? isoShift(end, 1 - Number(which)));
    $('to').value = end;
    active('presets', 'span', which);
  }
  function toggleBusy(flag) {
    busy = flag;
    stepState();
    $('runLab').disabled = flag;
    html('runLab', flag ? '<span class="spinner"></span> 计算中' : icon('play') + ' 运行回测');
    $('report').setAttribute('aria-busy', String(flag));
  }
  async function dataset(keyOverride) {
    const key = keyOverride || sourceKey || conf.research.key;
    sourceKey = key;
    const { period } = conf.research;
    const id = ++lookup;
    ++seq;
    ++stressRequest;
    initialized = true;
    status(key === 'live' ? '正在同步近期真实美股 5 分钟行情…' : '正在校验真实历史行情…');
    $('runForm').hidden = true;
    $('report').hidden = true;
    run = null;
    range = null;
    toggleBusy(true);
    try {
      const response = await api('backtest/options?key=' + encodeURIComponent(key));
      if (id !== lookup) return;
      range = response;
      $('runForm').hidden = false;
      $('labSource').value = key;
      $('syncLiveLab').hidden = !range.syncable;
      text('labSourceNote', range.note || '');
      pool();
      for (const id of ['from', 'to']) {
        $(id).min = range.days[0];
        $(id).max = range.end;
      }
      const spanDays = (Date.parse(range.end) - Date.parse(range.days[0])) / 86400000 + 1;
      $('fiveYear').hidden = !range.longSymbols;
      text('allPeriod', range.longSymbols ? '全部 10 年' : Math.abs(spanDays - 365.25 * 5) <= 7 ? '全部 5 年' : '全部');
      text('extent', range.days[0] + ' — ' + range.end);
      defaults();
      setPreset(period || 'full');
      toggleBusy(false);
      await runTest();
    } catch (e) {
      if (id === lookup) {
        status(e.message, true);
        $('runForm').hidden = false;
        $('labSource').value = key;
        $('syncLiveLab').hidden = key !== 'live';
        initialized = false;
        toggleBusy(false);
      }
    }
  }
  function dirty() {
    ++seq;
    ++stressRequest;
    toggleBusy(false);
    $('report').hidden = true;
    status('');
  }
  function syncUniverse() {
    if (!range?.longSymbols) return;
    const early = $('from').value < range.recentStart;
    all('#universe input').forEach((el) => {
      el.disabled = early && !range.longSymbols.includes(el.value);
      if (el.disabled) el.checked = false;
    });
    $('historyScope').hidden = !early;
    text('historyScope', '十年行情覆盖 6 只股票。从 ' + range.recentStart + ' 起可选全部 13 只。');
  }
  function params() {
    syncUniverse();
    const symbols = filters();
    if (!range) throw new Error('正在加载行情');
    if (!symbols.length) throw new Error('请至少选择一只股票');
    if (!form.reportValidity()) throw new Error('请检查区间与数值范围');
    if ($('from').value > $('to').value) throw new Error('开始日期不能晚于结束日期');
    const config = { ...cfg(), short: form.elements.namedItem('short').checked, symbols };
    return {
      key: range.key,
      start: $('from').value,
      end: $('to').value,
      model: conf.research.model,
      config,
      stress: false,
    };
  }
  async function runTest() {
    if (!range) return dataset();
    const id = ++seq;
    ++stressRequest;
    toggleBusy(true);
    $('report').hidden = true;
    try {
      const ask = params();
      status('正在回测…');
      const result = await api('backtest', ask);
      if (id !== seq) return;
      run = result;
      lastParams = ask;
      view = 'trades';
      pinned = '';
      options('filterSymbol', [['', '全部股票'], ...run.symbols.map((r) => [r.symbol, r.symbol])], '');
      $('filterOutcome').value = '';
      $('locate').min = run.start;
      $('locate').max = run.end;
      $('locate').value = '';
      $('report').hidden = false;
      status('');
      summary();
      showDates();
      showTable();
    } catch (e) {
      if (id === seq) {
        status(e.message, true);
        $('report').hidden = true;
      }
    } finally {
      if (id === seq) toggleBusy(false);
    }
  }
  function summary() {
    const a = run.stats;
    text('labTitle', run.config.short ? '回测表现 · 多空' : '回测表现 · 只做多');
    text(
      'labRange',
      run.requestedStart + ' — ' + run.requestedEnd + ' · ' + run.days.length + ' 个交易日 · ' +
        cash(run.config.capital),
    );
    const original = range.published && conf.research.symbols.join() === run.config.symbols.join();
    text('segment', original ? '含筛选期' : '自选回测');
    $('cagr').hidden = a.cagr == null;
    html('cagr', a.cagr == null ? '' : '<small>年化收益率</small><b>' + tint(a.cagr, pct) + '</b>');
    html('labReturn', tint(a.total, pct));
    text('labDrawdown', pc(a.mdd));
    text('labSharpe', num(a.sharpe));
    html('labNet', tint(a.pnl));
    html(
      'tradeStats',
      cell('平仓笔数', a.trades) + cell('单笔胜率', pc(a.win)) + cell('盈亏比', num(a.payoff)) +
        cell('总费用', cash(a.fees)) + cell('滑点影响', cash(a.impact)),
    );
    if (activePage === 'lab') charts.equity($('labLine'), run.points, run.events, run.config.capital);
    const sideLabel = (r) =>
      '<span>' + (r.side === 1 ? '做多' : '做空') + ' · ' + r.trades + ' 笔　<b>' + tint(r.pnl) +
      '</b></span>';
    html(
      'attribution',
      run.sides.map(sideLabel).join('') +
        '<span>信号至入场等待　<b>' + (run.config.delay * 5) + ' 分钟</b></span>' +
        (run.coverage?.skipped?.length ? '<span title="开盘或历史基准不完整，保留在净值曲线中">缺数停开　<b>' + run.coverage.skipped.length + ' 天</b></span>' : '') +
        (a.pauses == null ? '' : '<span>自动暂停　<b>' + esc(a.pauses) + ' 次</b></span>'),
    );

    if (run.coverage?.affectedWindows) {
      status(run.coverage.affectedWindows + ' 个窗口有行情缺口', true);
    }
  }
  function showDates() {
    const rows = run.days.slice().reverse();
    html(
      'dateList',
      rows.map((d) =>
        `<button data-date="${d.day}" title="查看 ${d.day} 逐股持仓"><span><b>${d.day}</b><small>${
          esc(names(d))
        }</small></span><span>${
          tint(d.pnl)
        }<small>峰值 ${d.peakQty} · 收盘 ${d.closeQty}</small></span></button>`
      ).join(''),
    );
    $('dateList').scrollTop = 0;
    dateButtons();
  }
  function dateButtons() {
    const index = run.days.findIndex((d) => d.day === pinned);
    $('prevDate').disabled = index === 0;
    $('nextDate').disabled = index === run.days.length - 1;
    $('locate').value = pinned;
    $('clearDate').disabled = !pinned;
    all('#dateList button').forEach((el) => el.classList.toggle('chosen', el.dataset.date === pinned));
    $('dayCard').hidden = !pinned;
    if (index < 0) return;
    const d = run.days[index];
    text('dayName', d.day + ' · 盘中持仓');
    html('dayValue', '净值 ' + cash(d.nav) + '　日盈亏 ' + tint(d.pnl) + '　费用 ' + cash(d.fees));
    html(
      'stockDay',
      table(
        ['股票', '首次开仓', '最后退出', '买入股数', '卖出股数', '峰值股数', '收盘股数', '费用', '净盈亏'],
        d.symbols.map((r) =>
          clickable([
            clickLabel(r.symbol),
            r.first ? sel(r.first) : '—',
            r.last ? sel(r.last) : '—',
            r.bought,
            r.sold,
            r.peakQty,
            r.closeQty,
            cash(r.fees),
            tint(r.pnl),
          ], go(r.symbol, d.day))
        ),
      ),
    );
  }
  function chooseDate(date) {
    if (!run) return;
    if (date && !run.days.some((d) => d.day === date)) {
      $('locate').value = pinned;
      return toast('该日没有完整行情，请选择列表中的交易日。');
    }
    pinned = date;
    $('filterOutcome').value = $('filterSymbol').value = '';
    view = 'trades';
    dateButtons();
    showTable();
    if (date) {
      const el = $('dateList').querySelector('.chosen');
      if (el) $('dateList').scrollTop = el.offsetTop - 60;
    }
  }
  function tradeRows(trades, link) {
    return table(
      ['交易日', '股票', '方向', '开仓时间 / 价格', '平仓时间 / 价格', '股数', '费用', '净盈亏', '退出原因'],
      trades.map((t) => {
        const row = [
          t.opened.slice(0, 10),
          link ? clickLabel(t.symbol) : esc(t.symbol),
          t.side === 1 ? '多' : '空',
          sel(t.opened) + ' · ' + num(t.entry),
          sel(t.exited) + ' · ' + num(t.exit),
          t.qty,
          cash(t.entry_fee + t.exit_fee),
          tint(t.pnl),
          esc(t.reason),
        ];
        return link ? clickable(row, go(t.symbol, t.opened.slice(0, 10))) : row;
      }),
      '选定条件下没有平仓交易',
    );
  }
  function showTargets() {
    const target = run.targets;
    const visible = view === 'years' && target && target.rolling.count + target.rolling.excluded > 0;
    $('yearTargets').hidden = !visible;
    if (!visible) return;
    const { calendar, rolling } = target;
    const rate = num(target.threshold * 100).replace(/\.00$/, '') + '%';
    const label = (name, period) => {
      const value = period.count ? period.met + ' / ' + period.count : '—';
      const detail = period.count ? pc(period.rate) : '';
      return '<div><span>' + name + ' ≥ ' + rate + '</span><b>' + value + '</b>' + detail + '</div>';
    };
    const interval = rolling.worstStart ? rolling.worstStart + ' — ' + rolling.worstEnd : '';
    html(
      'yearTargets',
      label('完整自然年', calendar) + label('滚动一年', rolling) +
        '<div title="' + esc(interval) + '"><span>最差滚动一年</span><b>' +
        tint(rolling.worst, pct) + '</b></div>' +
        (rolling.excluded ? '<span>已剔除 ' + rolling.excluded + ' 个不完整窗口</span>' : ''),
    );
  }
  function windowSummary(w) {
    const label = w.window + ' 天盈利窗口占比';
    if (!w.count) return '<div>' + label + '　—<br>区间不足 ' + w.window + ' 个自然日</div>';
    const gain = 100 * w.positive / w.count;
    const flat = 100 * w.flat / w.count;
    return `<div>${label}　<b>${pc(w.rate)}</b>
      <span>盈利 ${w.positive}　持平 ${w.flat}　亏损 ${w.negative}</span>
      <svg viewBox="0 0 100 3" preserveAspectRatio="none" aria-hidden="true">
        <rect width="100" height="3" fill="var(--red)"/>
        <rect width="${gain + flat}" height="3" fill="#77666a"/>
        <rect width="${gain}" height="3" fill="var(--up)"/>
      </svg>
      收益中位数 ${pct(w.median)}　最差 ${pct(w.worst)}</div>`;
  }
  function networkStudy() {
    const panel = $('networkStudy');
    panel.hidden = view !== 'scenarios' || !run.network;
    if (panel.hidden) return;
    const { results, mixed } = run.network;
    const rows = results.filter((r) => r.complete && r.extraMinutes != null);
    const delivery = (r) => r.closeDelayMinutes ? '尾盘平仓晚 1 分钟'
      : r.extraMinutes ? '入场晚 ' + r.extraMinutes + ' 分钟' : '计划 10:05 入场';
    const distribution = mixed?.cagr && mixed?.mdd
      ? '历史路径抽样 ' + mixed.paths + ' 次，年化收益中位数 ' + pct(mixed.cagr.median) +
        '，最大回撤中位数 ' + pc(mixed.mdd.median) + '。' : '';
    html('networkStudy',
      '<h3>逐分钟真实历史延迟复核</h3>' +
      '<p>固定十年真实信号，按 Alpaca 真实 1 分钟报价重算股数、限价和保护单。分钟收盘净值决定降仓，持仓期间有少量缺失分钟。</p>' +
      table(['执行情景', '年化收益率', '最大回撤', '成交', '超限未成交'],
        rows.map((r) => [delivery(r), tint(r.cagr, pct), pc(r.mdd), r.filled, r.limitRejected])) +
      '<p>' + distribution + '按 90% 准时、5%/2%/1% 分别晚 1/2/5 分钟、2% 放弃入场的情景重算真实历史成交，仅检验到达延迟敏感度。</p>');
  }
  function showTable() {
    if (!run) return;
    networkStudy();
    const stock = $('filterSymbol').value, result = $('filterOutcome').value;
    const hit = (d, s) => (!pinned || d.startsWith(pinned)) && (!stock || stock === s);
    const rows = run.trades.filter((t) =>
      hit(t.opened, t.symbol) && (view !== 'trades' || !result || (result === 'won' ? t.pnl > 0 : t.pnl < 0))
    ).reverse();
    const net = rows.reduce((a, t) => a + t.pnl, 0);
    $('filters').hidden = portfolioView();
    showTargets();
    $('windowStats').hidden = view !== 'windows';
    $('filterOutcome').hidden = view !== 'trades';
    active('views', 'view', view);
    let body, exporting;
    if (view === 'trades') {
      body = tradeRows(rows, true);
      exporting = rows;
    } else if (view === 'years') {
      exporting = (run.years ?? []).map(({ year, start, end, mdd, sharpe, total, pnl, days, trades }) => ({
        year,
        start,
        end,
        mdd,
        sharpe,
        total,
        pnl,
        days,
        trades,
      })).reverse();
      const md = (date) => esc(date.slice(5).replace('-', '/'));
      body = table(
        ['年度 · 交易区间', '最大回撤', '年化夏普', '净收益率', '净盈亏', '交易日数', '平仓笔数'],
        exporting.map((r) => [
          `<b>${esc(r.year)}</b> <span class="yearSpan">${md(r.start)} – ${md(r.end)}</span>`,
          pc(r.mdd),
          num(r.sharpe),
          tint(r.total, pct),
          tint(r.pnl),
          r.days,
          r.trades,
        ]),
        '暂无年度表现',
      );
    } else if (view === 'events') {
      exporting = run.events.filter((f) => hit(f.at, f.symbol)).reverse();
      body = table(
        ['成交时间', '股票', '动作', '股数', '成交价', '费用', '平仓净盈亏', '原因'],
        exporting.map((f) =>
          clickable([
            f.at,
            clickLabel(f.symbol),
            action(f),
            f.qty,
            num(f.price),
            cash(f.cost),
            tint(f.pnl),
            esc(f.reason),
          ], go(f.symbol, f.at.slice(0, 10)))
        ),
      );
    } else if (view === 'symbols') {
      exporting = run.symbols;
      body = table(
        ['股票', '活跃日', '平仓笔数', '胜率', '峰值股数', '收盘股数', '总费用', '净盈亏', '收益贡献'],
        exporting.map((r) =>
          clickable([
            clickLabel(r.symbol),
            r.active,
            r.trades,
            pc(r.win),
            r.peakQty,
            r.closeQty,
            cash(r.fees),
            tint(r.pnl),
            tint(r.contribution, pct),
          ], 'data-drill="' + esc(r.symbol) + '" tabindex="0"')
        ),
      );
    } else if (view === 'windows') {
      html('windowRates', windowSummary(run.weekly) + windowSummary(run.month));
      exporting = run.windows.slice().reverse();
      body = table(
        ['窗口开始', '窗口结束', '交易日', '平仓笔数', '缺数日', '净盈亏', '区间收益率'],
        exporting.map((w) =>
          clickable(
            [w.start, w.end, w.days, w.trades, w.gaps || 0, tint(w.pnl), tint(w.ret, pct)],
            `data-window="${w.start}" data-end="${w.end}" tabindex="0"`,
          )
        ),
        '没有满 14 天的窗口',
      );
    } else {
      exporting = run.scenarios.map(({ weekly, ...m }) => ({ ...m, rate: weekly.rate }));
      const annual = run.stats.cagr != null;
      body = table(
        [
          '情景',
          ...(annual ? ['年化收益率'] : []),
          '总收益率',
          '最大回撤',
          '年化夏普',
          '交易',
          '滑点影响',
          '费用',
          '14 天盈利占比',
        ],
        exporting.map(
          (m) => [
            esc(m.label),
            ...(annual ? [tint(m.cagr, pct)] : []),
            tint(m.total, pct),
            pc(m.mdd),
            num(m.sharpe),
            m.trades,
            cash(m.impact),
            cash(m.fees),
            pc(m.rate),
          ],
        ),
      );
    }
    html('rowCount', number(exporting.length) + ' 条　净盈亏 ' + tint(net));
    $('matrix').classList.toggle('annual', view === 'years');
    html('matrix', body);
    text('matrixNote', '');
    $('downloadLab').disabled = !exporting.length;
    exportRows = exporting;
  }
  async function stress() {
    if (!run || run.stressed) return;
    const id = ++stressRequest, data = run;
    text('matrixNote', '正在重新撮合成本与延迟情景…');
    try {
      const extra = await api('backtest', { ...lastParams, stress: true });
      if (id !== stressRequest || data !== run) return;
      run.scenarios = extra.scenarios;
      run.network = extra.network;
      run.stressed = true;
      if (view === 'scenarios') showTable();
    } catch (e) {
      if (id === stressRequest && view === 'scenarios') text('matrixNote', e.message);
    }
  }
  async function inspect(symbol, day) {
    const id = ++detailRequest;
    const trades = run.trades.filter((t) => t.symbol === symbol && t.opened.startsWith(day));
    const belongs = (f) => f.symbol === symbol && f.at.startsWith(day);
    const signals = run.signals.filter(belongs);
    text('detailTitle', day + '　' + symbol);
    html('detailSizing', sizingNote(trades[0]) || sizingNote(signals[0]));
    text('detailHint', '加载 5 分钟行情…');
    $('detailChart').hidden = true;
    html('detailTrades', tradeRows(trades, false));
    $('detail').showModal();
    try {
      const bars = await api('backtest/bars?' + new URLSearchParams({ key: run.key, symbol, day }));
      if (id !== detailRequest || !$('detail').open) return;
      $('detailChart').hidden = false;
      charts.candles($('detailChart'), bars, run.events.filter(belongs), null, signals);
      text('detailHint', trades.length + ' 笔 · 净盈亏 ' + pn(trades.reduce((s, x) => s + x.pnl, 0)));
    } catch (e) {
      text('detailHint', e.message);
    }
  }

  function open(page) {
    activePage = page;
    if (page === 'lab') {
      if (!initialized) dataset();
      else if (run && !$('report').hidden) summary();
    }
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    if (!busy) runTest();
  };
  $('labMore').onclick = () => {
    $('extra').hidden = !$('extra').hidden;
    $('labMore').setAttribute('aria-expanded', String(!$('extra').hidden));
  };
  for (const id of ['allLab', 'clearLab']) {
    $(id).onclick = () => {
      if (!range) return;
      all('#universe input').forEach((el) => el.checked = !el.disabled && id === 'allLab');
      dirty();
    };
  }
  $('restoreLab').onclick = () => {
    if (!range) return;
    defaults();
    dirty();
  };
  $('labSource').onchange = () => {
    const nextKey = $('labSource').value;
    if (nextKey !== sourceKey) dataset(nextKey);
  };
  $('syncLiveLab').onclick = async () => {
    if (busy) return;
    toggleBusy(true);
    status('正在从交易所实时接口重新同步近期真实 5 分钟行情…');
    try {
      await api('backtest/sync', {});
      await dataset('live');
      toast('已同步最新真实美股行情');
    } catch (e) {
      status(e.message, true);
      toggleBusy(false);
    }
  };
  form.addEventListener('change', (e) => {
    if (e.target.id === 'labSource') return;
    if (['from', 'to'].includes(e.target.id)) {
      active('presets', 'span', '');
      syncUniverse();
    }
    dirty();
  });
  $('blockBack').onclick = () => stepBlock(-1);
  $('blockNext').onclick = () => stepBlock(1);
  $('copySettings').onclick = () => {
    if (!run || $('report').hidden) return;
    const maximum = conf.research.maxSymbols ?? 13;
    if (run.config.symbols.length > maximum) {
      $('extra').hidden = false;
      $('labMore').setAttribute('aria-expanded', 'true');
      $('universe').scrollIntoView({ block: 'center', behavior: 'smooth' });
      toast('交易台最多 ' + maximum + ' 只股票，请缩小范围后重跑回测。');
      return;
    }
    configure({ source: 'live', model: run.model, config: run.config });
  };
  $('saveDays').onclick = () =>
    download(
      run.days.flatMap((d) =>
        d.symbols.map((r) => ({ day: d.day, openNav: d.openNav, nav: d.nav, dayPnl: d.pnl, ...r }))
      ),
      run.key + '-' + run.model + '-holdings-' + run.requestedStart + '-' + run.requestedEnd,
    );
  $('presets').onclick = (e) => {
    const btn = e.target.closest('[data-span]');
    if (!btn || !range) return;
    setPreset(btn.dataset.span);
    runTest();
  };
  $('dateList').onclick = (e) => {
    const item = e.target.closest('[data-date]');
    if (item) chooseDate(item.dataset.date);
  };
  $('clearPin').onclick = $('clearDate').onclick = () => chooseDate('');
  $('locate').onchange = () => chooseDate($('locate').value);
  function moveDate(offset) {
    const index = run.days.findIndex((d) => d.day === pinned);
    const row = run.days[index === -1 ? (offset < 0 ? run.days.length - 1 : 0) : index + offset];
    if (row) chooseDate(row.day);
  }
  $('prevDate').onclick = () => moveDate(-1);
  $('nextDate').onclick = () => moveDate(1);
  $('views').onclick = (e) => {
    const btn = e.target.closest('[data-view]');
    if (!btn || !run) return;
    view = btn.dataset.view;
    if (portfolioView()) {
      pinned = '';
      dateButtons();
    }
    showTable();
    if (view === 'scenarios') stress();
  };
  $('filterOutcome').onchange = $('filterSymbol').onchange = showTable;
  $('downloadLab').onclick = () =>
    download(
      exportRows,
      run.key + '-' + run.model + '-' + run.requestedStart + '-' + run.requestedEnd + '-' + view,
    );
  $('labLine').addEventListener('selectfill', (e) => inspect(e.detail.symbol, e.detail.at.slice(0, 10)));
  $('report').addEventListener('click', (e) => {
    const el = e.target.closest('tr[data-inspect],tr[data-drill],tr[data-window]');
    if (!el) return;
    const d = el.dataset;
    if (d.inspect) inspect(d.inspect, d.session);
    if (d.drill) {
      chooseDate('');
      $('filterSymbol').value = d.drill;
      showTable();
    }
    if (d.window) {
      $('from').value = d.window;
      $('to').value = d.end;
      active('presets', 'span', '');
      dirty();
      form.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  });
  $('report').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.matches('tr[tabindex]')) e.target.click();
  });
  return { setup, open };
};
