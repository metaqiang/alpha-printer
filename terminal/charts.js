// Prices and times are from the server. All coordinates below are in CSS pixels.
(() => {
  'use strict';
  const charts = new WeakMap();
  const up = '#0ed291', down = '#ff515f', ma5 = '#ff949a', ma20 = '#ffb652';
  const ink = '#fff0e6', muted = '#bc938f', bg = '#210d10';
  const grid = 'rgba(239,166,140,.086)';
  const font = 'ui-monospace, "SFMono-Regular", Menlo, Consolas, "PingFang SC", monospace';
  const dollars = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const money = (n) => '$' + dollars.format(n);
  const profit = (n) => (n > 0 ? '+' : n < 0 ? '−' : '') + money(Math.abs(n));
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const px = (n) => Math.floor(n) + .5;
  const buy = (f) => f.action === '买入' || f.action === '回补';
  const tone = (n) => n < 0 ? down : up;
  const sideColor = (f) => buy(f) ? up : down;
  const stamp = (t) => t.slice(0, 19).replace('T', ' ');
  const minute = (t) => +t.slice(11, 13) * 60 + +t.slice(14, 16) + (Number(t.slice(17, 19)) || 0) / 60;
  const day = (t) => t.slice(0, 10);

  // The multiplier relates to the proposed order, not to total account value.
  function openingSizing(order) {
    const factor = order?.extensionFactor;
    if (!Number.isFinite(factor) || factor < .5 || factor > 1) return null;
    const reduced = factor < 1;
    const reduction = (100 * (1 - factor)).toFixed(2).replace(/\.?0+$/, '');
    const label = reduced ? '减仓 ' + (reduction === '0' ? '<0.01' : reduction) + '%' : '按原计划';
    const confirmed = order.openingConfirmed;
    const confirmation = typeof confirmed === 'boolean'
      ? '首 5 分钟放量突破' + (confirmed ? '已确认' : '未确认')
      : '';
    const boundary = Number.isFinite(order.openingBand) && order.openingBand > 0
      ? (reduced ? '越过' : confirmed === false ? '未越过' : '') + '波动边界 ' + money(order.openingBand)
      : '';
    return { label, confirmation, boundary, reduced };
  }

  function line(c, x, y, a, b, color, dash = [], width = 1) {
    c.beginPath();
    c.moveTo(x, y);
    c.lineTo(a, b);
    c.strokeStyle = color;
    c.lineWidth = width;
    c.setLineDash(dash);
    c.stroke();
    c.setLineDash([]);
  }
  function circle(c, x, y, radius, color) {
    c.fillStyle = color;
    c.beginPath();
    c.arc(x, y, radius, 0, Math.PI * 2);
    c.fill();
  }
  function box(c, x, y, w, h, r, color) {
    c.beginPath();
    if (c.roundRect) c.roundRect(x, y, w, h, r);
    else c.rect(x, y, w, h);
    c.fillStyle = color;
    c.fill();
  }
  function label(c, text, x, y, color = muted, size = 10, align = 'left', weight = 500, limit = 1e4) {
    c.fillStyle = color;
    c.font = weight + ' ' + size + 'px ' + font;
    c.textAlign = align;
    c.textBaseline = 'middle';
    c.fillText(text, x, y, limit);
  }
  function tag(c, value, x, y, w, color, size = 11) {
    box(c, x, y - 9, w, 18, 4, color);
    label(c, value, x + w / 2, y + .5, bg, size, 'center', 750, w - 7);
  }

  // Find the NY session bucket without parsing local dates in the browser's timezone.
  // A fill at 10:05 belongs to the 10:05 candle and to the 10:10 NAV point.
  // A signal known at 10:05 belongs to the candle just closed, including at 16:00.
  function locate(rows, at, kind, interval) {
    const t = stamp(at);
    let low = 0, high = rows.length;
    while (low < high) {
      const m = (low + high) >>> 1;
      const key = stamp(rows[m][0]);
      if (key < t || (kind !== 'signal' && key === t)) low = m + 1;
      else high = m;
    }
    const index = kind === 'nav' ? low : low - 1;
    const row = rows[index];
    if (!row || day(row[0]) !== day(t)) return -1;
    const dt = minute(t) - minute(row[0]);
    if (t.length >= 19 && kind === 'fill' && minute(row[0]) === minute(t)) return index;
    if (t.length >= 19 && kind === 'signal' && dt > 0) return index;
    if (kind === 'nav') return dt >= -interval ? index : -1;
    return (kind === 'signal' ? dt <= interval : dt < interval) ? index : -1;
  }
  function group(rows, items, kind, interval) {
    const groups = new Map();
    for (const item of items) {
      // An execution in the closing auction is reported at exactly 16:00.
      // Plot only that broker exception on the final completed candle.
      const auction = kind === 'fill' && item.reason === '嘉信成交' && minute(item.at) === 960;
      const i = locate(rows, item.at, auction ? 'signal' : kind, interval);
      if (i < 0) continue;
      if (!groups.has(i)) groups.set(i, []);
      groups.get(i).push(item);
    }
    return groups;
  }
  function timeGrid(s, left, right, bottom, x) {
    const { c, rows, h } = s;
    const multiple = day(rows[0][0]) !== day(rows.at(-1)[0]);
    const multiYear = rows[0][0].slice(0, 4) !== rows.at(-1)[0].slice(0, 4);
    const spaced = (right - left) / rows.length;
    const showTime = !multiple || !s.equity || rows.length < 78;
    let lastX = -Infinity;
    for (let i = 0; i < rows.length; i++) {
      const t = rows[i][0];
      const newDay = multiple && (!i || day(t) !== day(rows[i - 1][0]));
      const width = 30, a = clamp(x(i), left + width / 2, right - width / 2);
      if (t.length >= 19) { if (a - lastX < 76) continue; }
      else if (!newDay && (!showTime || (i && minute(t) % (spaced < 3 ? 60 : spaced < 25 ? 30 : 15)))) {
        continue;
      }
      if (a - lastX < 54) continue;
      const text = newDay ? (multiYear ? t.slice(2, 7) : t.slice(5, 10)).replace('-', '/') : t.slice(11, 19);
      line(c, px(x(i)), 6, px(x(i)), bottom, newDay ? '#ffffff20' : grid, newDay ? [3, 4] : []);
      label(c, text, a, h - 10, muted, 10, 'center');
      lastX = a;
    }
  }
  function scale(lo, hi, top, bottom, minGap) {
    if (hi - lo < minGap) {
      const mid = (hi + lo) / 2;
      lo = mid - minGap / 2;
      hi = mid + minGap / 2;
    }
    const y = (v) => bottom - (v - lo) / (hi - lo) * (bottom - top);
    const raw = (hi - lo) / Math.max(2, (bottom - top) / 38);
    const unit = 10 ** Math.floor(Math.log10(raw));
    const tick = [1, 2, 2.5, 5, 10].find((n) => n * unit >= raw) * unit;
    const ticks = [];
    for (let k = Math.ceil(lo / tick); k <= Math.floor(hi / tick); k++) ticks.push(k * tick);
    return { y, ticks };
  }

  function tradeDetails(f) {
    return [
      [
        f.at.slice(11, 19) + '  ' + f.symbol + ' ' + f.action + '  ' + f.qty + '股 × ' + money(f.price),
        sideColor(f),
      ],
      [f.reason + (f.pnl == null ? '' : '  ' + profit(f.pnl)), f.pnl == null ? muted : tone(f.pnl)],
    ];
  }
  function tooltip(s, x, top, rows) {
    const { c, w, h } = s;
    const width = Math.min(w - 10, 236);
    const gap = clamp((h - 20) / rows.length, 13, 18);
    const count = Math.min(rows.length, Math.floor((h - 20) / gap));
    const height = count * gap + 12;
    const a = x > w / 2 ? 5 : w - width - 5;
    const b = clamp(top, 4, h - height - 4);
    box(c, a, b, width, height, 8, '#3d4752');
    box(c, a + 1, b + 1, width - 2, height - 2, 7, '#0b0d10fa');
    for (let k = 0; k < count; k++) {
      const [text, color] = rows[k];
      label(c, text, a + 10, b + 6 + (k + .5) * gap, color || ink, 11, 'left', k ? 500 : 700, width - 20);
    }
  }
  function hit(s, p) {
    return p && s.hits.find((m) => Math.hypot(m.x - p.x, m.y - p.y) <= m.r + 3);
  }
  function cross(s, x, y, left, right, bottom) {
    const { c, pointer } = s;
    line(c, px(x), 4, px(x), bottom, '#d9e5faa3', [3, 3]);
    if (pointer.y > 4 && pointer.y < bottom) {
      line(c, left, px(pointer.y), right, px(pointer.y), '#f6ddd363', [3, 3]);
    }
    circle(c, x, y, 4.6, bg);
    circle(c, x, y, 3, ink);
  }

  // Preserve each pixel's extremes rather than skipping short-lived drawdowns.
  function equityPath(c, rows, x, y) {
    c.beginPath();
    for (let i = 0; i < rows.length;) {
      let j = i + 1, min = i, max = i;
      const column = Math.floor(x(i));
      while (j < rows.length && Math.floor(x(j)) === column) {
        if (rows[j][1] < rows[min][1]) min = j;
        if (rows[j][1] > rows[max][1]) max = j;
        j++;
      }
      c.lineTo(x(i), y(rows[i][1]));
      if (j - i > 1) {
        for (const k of [Math.min(min, max), Math.max(min, max), j - 1]) c.lineTo(x(k), y(rows[k][1]));
      }
      i = j;
    }
  }
  function equityMarkers(s, x, y, groups, bottom, right) {
    const { c, rows, w, h } = s;
    const small = w < 380 || h < 130;
    const r = small ? 8 : 11;
    const marks = [];
    for (const [i, trades] of groups) {
      const f = trades.at(-1);
      marks.push({ x: x(i), y: y(rows[i][1]), i, f, r });
    }
    // Retain exits first. All fills in the hovered time bucket remain inspectable.
    marks.sort((a, b) => Number(a.f.pnl == null) - Number(b.f.pnl == null) || b.i - a.i);
    for (const m of marks) {
      // A year of trades can occupy less than a pixel per day. Keep the curve legible.
      if (
        s.hits.some((a) =>
          marks.length > right / 12
            ? Math.abs(a.x - m.x) < (small ? 34 : 58)
            : Math.abs(a.x - m.x) < 2 * r + 7 && Math.abs(a.y - m.y) < 2 * r + 9
        )
      ) continue;
      s.hits.push(m);
    }
    const annotations = [];
    // Check each candidate against the local line segment as well as other labels.
    const dx = rows.length < 2 ? right : x(1) - x(0);
    const crosses = (tx, span, ty) => {
      const from = Math.max(1, Math.floor((tx - span - x(0)) / dx));
      const to = Math.min(rows.length - 1, Math.ceil((tx + span - x(0)) / dx));
      for (let i = from; i <= to; i++) {
        const a = y(rows[i - 1][1]), b = y(rows[i][1]);
        if (ty > Math.min(a, b) - 7 && ty < Math.max(a, b) + 7) return true;
      }
      return false;
    };
    for (const m of s.hits) {
      const { f, x: a, y: b } = m;
      const color = f.pnl == null ? sideColor(f) : tone(f.pnl);
      if (f.pnl != null && !small) {
        const text = profit(f.pnl);
        const half = text.length * 3.1;
        const tx = clamp(a, half + 2, right - half);
        const ty = [b - r - 11, b + r + 11].find((t) =>
          t > 6 && t < bottom - 6 && !crosses(tx, half, t) &&
          !s.hits.some((v) => Math.abs(v.x - tx) < half + r && Math.abs(v.y - t) < r + 6) &&
          !annotations.some((v) => Math.abs(v.x - tx) < half + v.half + 4 && Math.abs(v.y - t) < 14)
        );
        if (ty) {
          label(c, text, tx, ty, color, 10, 'center', 650);
          annotations.push({ x: tx, y: ty, half });
        }
      }
      circle(c, a, b, r + 3, color + '21');
      circle(c, a, b, r, color);
      circle(c, a, b, r - 1.6, bg);
      label(
        c,
        small ? (buy(f) ? 'B' : 'S') : f.symbol,
        a,
        b + .5,
        ink,
        small ? 9 : 8,
        'center',
        750,
        2 * r - 4,
      );
    }
  }
  function drawEquity(s) {
    const { c, w, h, rows, fills, initial, pointer } = s;
    const last = rows.length - 1, nav = rows[last][1];
    const pnl = nav - initial;
    const compact = w < 380;
    const left = compact ? 13 : 17, right = w - (compact ? 79 : 101);
    const bottom = h - 22, pad = h < 140 ? 15 : 23;
    const dx = (right - left) / Math.max(1, last);
    const x = (i) => last ? left + i * dx : (right + left) / 2;
    let lo = initial, hi = initial;
    for (const [, value] of rows) {
      lo = Math.min(lo, value);
      hi = Math.max(hi, value);
    }
    const { y, ticks } = scale(lo, hi, pad, bottom - pad, .1);
    const color = pnl === 0 ? '#c4958e' : tone(pnl);
    const end = y(nav);
    timeGrid(s, left, right, bottom, x);
    for (const tick of ticks) {
      const b = px(y(tick));
      line(c, 3, b, right, b, grid);
      if (Math.abs(b - end) > 16) {
        label(c, profit(tick - initial), w - 6, b, muted, 10, 'right', 500, w - right - 11);
      }
    }
    line(c, 3, px(y(initial)), right, px(y(initial)), '#b6888259', [3, 4]);
    if (last) {
      const gradient = c.createLinearGradient(0, pad / 2, 0, bottom);
      gradient.addColorStop(0, color + '50');
      gradient.addColorStop(.6, color + '19');
      gradient.addColorStop(1, color + '00');
      equityPath(c, rows, x, y);
      c.save();
      c.strokeStyle = color;
      c.lineJoin = c.lineCap = 'round';
      c.lineWidth = 2.1;
      c.shadowColor = color + '99';
      c.shadowBlur = 7;
      c.stroke();
      c.restore();
      c.lineTo(x(last), bottom);
      c.lineTo(x(0), bottom);
      c.closePath();
      c.fillStyle = gradient;
      c.fill();
    }
    line(c, x(last), end, right + 12, end, color + '88', [2, 3]);
    circle(c, x(last), end, 8, color + '34');
    circle(c, x(last), end, 3.6, color);
    tag(c, profit(pnl), right + 13, end, w - right - 15, color, compact ? 10 : 11);
    const groups = group(rows, fills, 'nav', 5);
    equityMarkers(s, x, y, groups, bottom, right);
    if (!pointer) return;
    const mark = hit(s, pointer);
    s.canvas.style.cursor = mark ? 'pointer' : 'crosshair';
    const i = mark ? mark.i : clamp(Math.round((pointer.x - left) / dx), 0, last);
    const [t, value, dd] = rows[i];
    cross(s, x(i), y(value), 3, right, bottom);
    tooltip(s, x(i), 6, [
      [stamp(t) + ' ET', muted],
      ['账户净值  ' + money(value)],
      [
        '累计盈亏  ' + profit(value - initial) + '   回撤 ' + (100 * dd).toFixed(2) + '%',
        tone(value - initial),
      ],
      ...(groups.get(i) || []).flatMap(tradeDetails),
    ]);
  }

  function average(c, rows, x, y, period, color) {
    if (rows.length < period) return null;
    let sum = 0;
    c.beginPath();
    for (let i = 0; i < rows.length; i++) {
      sum += rows[i][4];
      if (i >= period) sum -= rows[i - period][4];
      if (i >= period - 1) c.lineTo(x(i), y(sum / period));
    }
    c.lineWidth = 1.35;
    c.strokeStyle = color;
    c.stroke();
    const value = sum / period;
    circle(c, x(rows.length - 1), y(value), 1.8, color);
    return value;
  }
  function marker(c, x, y, long, signal, r, offset = 0) {
    const sign = long ? 1 : -1, color = long ? up : down;
    const b = y + sign * (r + 8 + offset);
    if (offset > 0) {
      line(c, x, y + sign * 2, x, b, color + '80', [1, 2]);
      y += sign * offset;
    }
    c.beginPath();
    c.moveTo(x, y + sign * 2);
    c.lineTo(x - 4, b - sign * (r - 1));
    c.lineTo(x + 4, b - sign * (r - 1));
    c.closePath();
    c.fillStyle = color;
    c.fill();
    if (signal) {
      c.save();
      c.translate(x, b);
      c.rotate(Math.PI / 4);
      c.fillStyle = bg;
      c.fillRect(-4, -4, 8, 8);
      c.strokeStyle = color;
      c.lineWidth = 1.6;
      c.strokeRect(-4, -4, 8, 8);
      c.restore();
    } else {
      circle(c, x, b, r + 1.5, bg);
      circle(c, x, b, r, color);
      label(c, long ? 'B' : 'S', x, b + .5, bg, r + 2, 'center', 850);
    }
    return b;
  }
  function drawCandles(s) {
    const { c, rows, w, h, fills, plan, signals, pointer } = s;
    const n = rows.length, last = rows.at(-1), close = last[4];
    const right = w - (w < 420 ? 64 : 77), left = 10;
    const bottom = h - 21;
    const volumeHeight = Math.floor(h * .145), divider = bottom - volumeHeight - 4;
    const dx = (right - left) / Math.max(n, 30);
    const start = left + (Math.max(30 - n, 0) / 2 + .5) * dx;
    const x = (i) => start + dx * i;
    const body = clamp(Math.floor(.69 * dx), .85, 19);
    const radius = h < 185 ? 6 : 8.5;
    const padding = Math.min(2 * radius + (signals.length ? 24 : 11), divider * .27);
    let lo = Infinity, hi = -Infinity, volume = 1, interval = 30;
    for (let i = 0; i < n; i++) {
      const [at, , high, low, , v] = rows[i];
      lo = Math.min(lo, low);
      hi = Math.max(hi, high);
      volume = Math.max(volume, v);
      if (i && day(at) === day(rows[i - 1][0])) {
        interval = Math.min(interval, minute(at) - minute(rows[i - 1][0]));
      }
    }
    if (plan) {
      for (const v of [plan.stop, plan.target, plan.entry]) {
        if (Number.isFinite(v)) {
          lo = Math.min(lo, v);
          hi = Math.max(hi, v);
        }
      }
    }
    const events = group(rows, fills, 'fill', interval);
    const ideas = group(rows, signals, 'signal', interval);
    const { y, ticks } = scale(lo, hi, padding, divider - padding, .1);
    const latest = y(close);
    const color = tone(close - last[1]);
    timeGrid(s, left, right, bottom, x);
    line(c, 0, px(divider), right, px(divider), grid);
    line(c, 0, px(bottom), right, px(bottom), grid);

    const levels = [];
    if (plan) {
      for (
        const [name, price, color] of [['止盈', plan.target, ma20], ['止损', plan.stop, down], [
          '入场',
          plan.entry,
          plan.side === -1 ? down : up,
        ]]
      ) {
        if (!Number.isFinite(price) || y(price) < 11 || y(price) > divider - 11) continue;
        line(c, left, px(y(price)), right, px(y(price)), color + 'bb', [6, 5]);
        if (Math.abs(y(price) - latest) < 14 || levels.some((t) => Math.abs(t.b - y(price)) < 16)) continue;
        levels.push({ b: y(price), name, price, color });
      }
    }
    for (const tick of ticks) {
      const b = px(y(tick));
      line(c, 0, b, right, b, grid);
      if (Math.abs(b - latest) > 15 && !levels.some((l) => Math.abs(l.b - b) < 15)) {
        label(c, tick.toFixed(2), w - 9, b, muted, 10, 'right');
      }
    }
    for (let i = 0; i < n; i++) {
      const [, open, high, low, close, size] = rows[i];
      const color = tone(close - open);
      const a = px(x(i));
      const barHeight = size / volume * volumeHeight;
      c.fillStyle = color + '67';
      c.fillRect(a - body / 2, bottom - barHeight, body, barHeight);
      line(c, a, y(high), a, y(low), color);
      c.fillStyle = color;
      c.fillRect(a - body / 2, y(Math.max(close, open)), body, Math.max(1.1, Math.abs(y(close) - y(open))));
    }
    average(c, rows, x, y, 5, ma5);
    average(c, rows, x, y, 20, ma20);
    for (const { b, name, price, color } of levels) {
      box(c, right + 2, b - 8, w - right - 4, 16, 4, color + '22');
      label(c, name + ' ' + price.toFixed(2), w - 6, b, color, 10, 'right', 600, w - right - 10);
    }
    line(c, left, px(latest), right + 3, px(latest), color + 'aa', [2, 4]);
    tag(c, close.toFixed(2), right + 3, latest, w - right - 7, color);

    // A signal and its later execution may land in one 15/30-minute candle.
    // Keep both visible and keep the x coordinate of each marker on its own bar.
    for (const [i, items] of ideas) {
      for (const long of new Set(items.map((t) => t.side > 0))) {
        const edge = (j) => y(rows[j][long ? 3 : 2]);
        const sign = long ? 1 : -1;
        let offset = 0;
        for (const [j, trades] of events) {
          if (Math.abs(x(j) - x(i)) > radius + 7 || !trades.some((f) => buy(f) === long)) continue;
          const distance = sign * (edge(j) - edge(i));
          if (Math.abs(distance + radius - 5) < radius + 7) {
            offset = Math.max(offset, distance + 2 * radius + 2);
          }
        }
        const room = (long ? divider - edge(i) : edge(i)) - 20;
        const b = marker(c, x(i), edge(i), long, true, 5, clamp(offset, 0, room));
        s.hits.push({ x: x(i), y: b, i, r: 5 });
      }
    }
    for (const [i, items] of events) {
      for (const long of new Set(items.map(buy))) {
        const b = marker(c, x(i), y(rows[i][long ? 3 : 2]), long, false, radius);
        s.hits.push({ x: x(i), y: b, i, r: radius });
      }
    }
    if (!pointer) return;
    const m = hit(s, pointer);
    const i = m ? m.i : Math.round((pointer.x - start) / dx);
    if (i < 0 || i >= n) return;
    const [t, o, high, low, price, v] = rows[i];
    const details = (events.get(i) || []).flatMap(tradeDetails);
    for (const idea of ideas.get(i) || []) {
      details.push([
        idea.at.slice(11, 19) + (idea.side > 0 ? ' 看多信号  ' : ' 看空信号  ') + money(idea.price),
        tone(idea.side),
      ]);
      const sizing = openingSizing(idea);
      if (sizing) {
        details.push([
          [sizing.label, sizing.boundary].filter(Boolean).join(' · '),
          sizing.reduced ? ma20 : ink,
        ]);
        if (sizing.confirmation) details.push([sizing.confirmation, muted]);
      }
    }
    cross(s, x(i), y(price), left, right, bottom);
    tooltip(s, x(i), 6, [
      [stamp(t) + ' ET', muted],
      ...details,
      ['开 ' + money(o) + '    收 ' + money(price), tone(price - o)],
      ['高 ' + money(high) + '    低 ' + money(low)],
      ['成交量  ' + v.toLocaleString('en-US') + ' 股', muted],
    ]);
  }

  function paint(s) {
    const { canvas, c, rows } = s;
    const { width: w, height: h } = canvas.getBoundingClientRect();
    s.w = w;
    s.h = h;
    s.hits = [];
    if (w <= 0 || h <= 0) return;
    const ratio = globalThis.devicePixelRatio || 1;
    const width = Math.round(w * ratio), height = Math.round(h * ratio);
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    c.setTransform(ratio, 0, 0, ratio, 0, 0);
    c.clearRect(0, 0, w, h);
    if (w < 128 || h < 82) return;
    if (!rows.length) {
      for (let i = 1; i < 5; i++) line(c, 6, px(h * i / 5), w - 6, px(h * i / 5), grid);
      label(c, s.equity ? '等待第一笔估值' : '等待已完成的 K 线', w / 2, h / 2, muted, 12, 'center');
      return;
    }
    if (s.equity) drawEquity(s);
    else drawCandles(s);
  }

  function bind(canvas) {
    if (charts.has(canvas)) return charts.get(canvas);
    const s = { canvas, c: canvas.getContext('2d'), pointer: null, rows: [], hits: [] };
    function redraw() {
      if (s.frame) return;
      s.frame = requestAnimationFrame(() => {
        s.frame = null;
        paint(s);
      });
    }
    function point(e) {
      const box = canvas.getBoundingClientRect();
      return { x: e.clientX - box.left, y: e.clientY - box.top };
    }
    const clear = () => {
      s.pointer = null;
      canvas.style.cursor = 'crosshair';
      redraw();
    };
    canvas.style.cursor = 'crosshair';
    canvas.addEventListener('pointermove', (e) => {
      s.pointer = point(e);
      redraw();
    });
    canvas.addEventListener('pointerleave', clear);
    canvas.addEventListener('pointercancel', clear);
    canvas.addEventListener('click', (e) => {
      s.pointer = point(e);
      const marker = hit(s, s.pointer);
      if (s.equity && marker) {
        canvas.dispatchEvent(new CustomEvent('selectfill', { detail: marker.f }));
      }
      redraw();
    });
    if (typeof ResizeObserver === 'function') {
      s.observer = new ResizeObserver(redraw);
      s.observer.observe(canvas);
    }
    charts.set(canvas, s);
    return s;
  }

  globalThis.DeskCharts = Object.freeze({
    openingSizing,
    equity(canvas, points, fills, initial) {
      const s = bind(canvas);
      Object.assign(s, {
        equity: true,
        rows: points || [],
        fills: fills || [],
        initial: initial ?? points?.[0]?.[1] ?? 0,
      });
      paint(s);
    },
    candles(canvas, bars, fills, plan, signals) {
      const s = bind(canvas);
      Object.assign(s, { equity: false, rows: bars || [], fills: fills || [], plan, signals: signals || [] });
      paint(s);
    },
  });
})();
