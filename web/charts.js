// CSS pixels throughout. Prices and timestamps always come from the supplied tape.
(() => {
  'use strict';
  const states = new WeakMap();

  const font = '-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif';
  const money = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const number = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const hhmm = (i) => {
    const m = 570 + i * 5, pad = (v) => String(v).padStart(2, '0');
    return pad(Math.floor(m / 60)) + ':' + pad(m % 60);
  };
  function segment(c, x1, y1, x2, y2, color, dash = []) {
    c.strokeStyle = color;
    c.lineWidth = 1;
    c.setLineDash(dash);
    c.beginPath();
    c.moveTo(x1, y1);
    c.lineTo(x2, y2);
    c.stroke();
  }
  function dot(c, x, y, r, color) {
    c.fillStyle = color;
    c.beginPath();
    c.arc(x, y, r, 0, 2 * Math.PI);
    c.fill();
  }
  function timeTicks(rows, candles, span) {
    if (candles) {
      const ticks = span > 715
        ? [0, 6, 18, 30, 42, 54, 66, 78]
        : span > 435
        ? [0, 18, 30, 42, 54, 66, 78]
        : span > 265
        ? [0, 18, 42, 60, 78]
        : [0, 30, 54, 78];
      return ticks.map((i) => [i / 78, hhmm(i)]);
    }
    if (rows.length === 1) return [[.5, rows[0][0]]];
    const n = rows.length, days = [];
    for (let i = 0; i < n; i++) {
      if (!i || rows[i][0].slice(0, 10) !== rows[i - 1][0].slice(0, 10)) days.push(i);
    }
    const count = clamp(Math.floor(span / 90) + 1, 2, 8);
    const single = days.length === 1;
    const length = single ? n : days.length, stops = Math.min(count, length);
    const multiYear = rows[0][0].slice(0, 4) !== rows[n - 1][0].slice(0, 4);
    const out = [];
    for (let k = 0; k < stops; k++) {
      const j = Math.round(k * (length - 1) / (stops - 1));
      const i = single ? j : days[j], stamp = rows[i][0];
      const label = single
        ? (stamp.slice(11, 16) || stamp.slice(5, 10))
        : (multiYear ? stamp.slice(2, 10) : stamp.slice(5, 10)).replaceAll('-', '/');
      const t = i / (n - 1);
      if (!out.length || (t - out[out.length - 1][0]) * span > (multiYear ? 70 : 48)) {
        out.push([t, label]);
      }
    }
    return out;
  }

  function paint(s) {
    const dark = document.documentElement.classList.contains('dark');
    const teal = dark ? '#54d8b0' : '#006c60',
      up = dark ? '#51d6b4' : '#09896c',
      down = dark ? '#fc8784' : '#d25650',
      muted = dark ? '#9cb0b7' : '#728487';
    const { canvas, tip, rows, candles, events, initial, hover } = s;
    const box = canvas.getBoundingClientRect(), w = box.width, h = box.height;
    if (w < 130 || h < 110) {
      tip.hidden = true;
      return;
    }
    const dpr = window.devicePixelRatio || 1;
    const width = Math.round(w * dpr), height = Math.round(h * dpr);
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    const c = canvas.getContext('2d');
    c.setTransform(width / w, 0, 0, height / h, 0, 0);
    c.clearRect(0, 0, w, h);
    c.font = '11px ' + font;
    c.textAlign = 'center';
    c.textBaseline = 'middle';
    const n = rows.length;
    if (!n) {
      tip.hidden = true;
      c.fillStyle = muted;
      c.fillText(candles ? '暂无行情' : '等待回放', w / 2, h / 2);
      return;
    }

    let min = Infinity, max = -Infinity, volume = 0;
    for (const row of rows) {
      min = Math.min(min, row[candles ? 2 : 1]);
      max = Math.max(max, row[1]);
      if (candles) volume = Math.max(volume, row[4]);
    }
    const span = Math.max(max - min, candles ? .04 : Math.max(.04, Math.abs(max) * .001));
    const center = (min + max) / 2, pad = candles ? .18 : .09;
    const low = center - span * (.5 + pad), high = center + span * (.5 + pad);
    const top = 10, bottom = h - 27, base = candles ? bottom - 30 : bottom;
    const y = (v) => top + (high - v) * (base - top) / (high - low);
    const scale = (high - low) / (w < 420 ? 4 : 5);
    const mag = Math.pow(10, Math.floor(Math.log10(scale)));
    const step = [1, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10].find((v) => v * mag >= scale) * mag;
    let decimals = candles ? 2 : 0;
    while (decimals < 4 && Math.abs(step - Number(step.toFixed(decimals))) > 1e-8) decimals++;
    const format = new Intl.NumberFormat('en-US', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
    const left = 5,
      right = w - 11 -
        Math.max(c.measureText(format.format(low)).width, c.measureText(format.format(high)).width);
    const spanX = right - left;
    const x = (i) => left + (candles ? (i + .5) / 78 : n > 1 ? i / (n - 1) : .5) * spanX;
    c.textAlign = 'right';
    c.fillStyle = muted;
    for (let k = 0, start = Math.ceil(low / step); k < 8; k++) {
      const v = (start + k) * step;
      if (v > high) break;
      const py = y(v);
      segment(c, left, py, right, py, dark ? '#314149' : '#dfe8e7', [3, 4]);
      c.fillText(format.format(v), w - 1, py);
    }
    c.textAlign = 'center';
    for (const [fraction, label] of timeTicks(rows, candles, spanX)) {
      const px = left + fraction * spanX, half = c.measureText(label).width / 2;
      segment(c, px, top, px, bottom, dark ? '#273840' : '#e9efee', [2, 5]);
      c.fillText(label, clamp(px, half + 1, w - half - 1), h - 10);
    }
    if (!candles) {
      if (initial > low && initial < high) {
        segment(c, left, y(initial), right, y(initial), '#9ab5b0', [5, 5]);
      }
      c.setLineDash([]);
      c.lineJoin = 'round';
      c.lineCap = 'round';
      c.beginPath();
      for (let i = 0; i < n; i++) c.lineTo(x(i), y(rows[i][1]));
      c.lineWidth = 1.8;
      c.strokeStyle = teal;
      c.stroke();
      const fill = c.createLinearGradient(0, top, 0, base);
      fill.addColorStop(0, 'rgba(10,155,121,.19)');
      fill.addColorStop(1, 'rgba(10,155,121,.01)');
      c.lineTo(x(n - 1), base);
      c.lineTo(x(0), base);
      c.closePath();
      c.fillStyle = fill;
      c.fill();
      const lastX = x(n - 1), lastY = y(rows[n - 1][1]);
      dot(c, lastX, lastY, 7, '#0c937425');
      dot(c, lastX, lastY, 4.4, 'white');
      dot(c, lastX, lastY, 3.2, teal);
    } else {
      if (n >= 6) {
        const morning = rows.slice(1, 6);
        for (
          const price of [
            Math.max(...morning.map((r) => r[1])),
            Math.min(...morning.map((r) => r[2])),
          ]
        ) {
          segment(c, x(1), y(price), right, y(price), '#829baf', [5, 4]);
        }
      }
      const bw = Math.max(1, spanX / 78 * .68);
      for (let i = 0; i < n; i++) {
        const [o, h, l, close, v] = rows[i], color = close >= o ? up : down;
        const px = x(i);
        segment(c, px, y(h), px, y(l), color);
        c.fillStyle = color;
        c.fillRect(px - bw / 2, Math.min(y(o), y(close)), bw, Math.max(1, Math.abs(y(o) - y(close))));
        c.fillStyle = color + '55';
        if (volume) c.fillRect(px - bw / 2, bottom, bw, -24 * v / volume);
      }
      c.font = '600 11px ' + font;
      for (const e of events) {
        const i = e.bar % 78;
        if (!rows[i]) continue;
        const buy = e.action === '买入' || e.action === '回补', d = buy ? 1 : -1;
        const px = x(i), py = y(rows[i][buy ? 2 : 1]) + d * 4;
        const color = buy ? teal : down;
        c.fillStyle = color;
        c.beginPath();
        c.moveTo(px, py);
        c.lineTo(px - 4.5, py + d * 7);
        c.lineTo(px + 4.5, py + d * 7);
        c.closePath();
        c.fill();
        const label = e.action + (spanX > 560 ? ' ' + money.format(e.price) : '');
        const half = c.measureText(label).width / 2 + 4,
          tx = clamp(px, left + half, right - half),
          ty = py + d * 16;
        c.fillStyle = dark ? '#142127ed' : 'rgba(255,255,255,.94)';
        c.fillRect(tx - half, ty - 8, half * 2, 16);
        c.fillStyle = color;
        c.fillText(label, tx, ty);
      }
    }

    if (hover == null || hover < left - 5 || hover > right + 6) {
      tip.hidden = true;
      return;
    }
    const fraction = (hover - left) / spanX;
    const i = clamp(candles ? Math.floor(fraction * 78) : Math.round(fraction * (n - 1)), 0, n - 1);
    const row = rows[i], px = x(i), py = y(row[candles ? 3 : 1]);
    segment(c, px, top, px, bottom, '#779692', [3, 3]);
    segment(c, left, py, right, py, '#779692', [3, 3]);
    dot(c, px, py, 4.8, '#fff');
    dot(c, px, py, 3.4, teal);
    let content;
    if (candles) {
      const [o, h, l, close] = row.slice(0, 4).map((val) => money.format(val));
      content = [
        hhmm(i) + ' – ' + hhmm(i + 1) + '  美东',
        '开 ' + o + '   高 ' + h,
        '收 ' + close + '   低 ' + l,
        '量 ' + number.format(row[4]),
      ];
      for (const e of events) {
        if (e.bar % 78 === i) content.push(e.action + '  ' + e.qty + ' 股  $' + money.format(e.price));
      }
    } else {
      content = [
        row[0],
        '净值  $' + money.format(row[1]),
        '区间盈亏  $' + money.format(row[1] - initial),
      ];
      if (Number.isFinite(row[2])) content.push('回撤  ' + (Math.abs(row[2]) * 100).toFixed(2) + '%');
    }
    tip.textContent = content.join('\n');
    tip.hidden = false;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    tip.style.left = clamp(px + tw + 15 < w ? px + 15 : px - tw - 15, 0, w - tw) + 'px';
    tip.style.top = clamp(py - th / 2, 0, h - th) + 'px';
  }

  function update(id, rows, candles, events, initial) {
    const canvas = document.getElementById(id);
    if (!canvas) return;
    let s = states.get(canvas);
    if (!s) {
      const tip = canvas.nextElementSibling;
      s = { canvas, tip };
      states.set(canvas, s);
      tip.style.whiteSpace = 'pre';
      canvas.style.cursor = 'crosshair';
      s.draw = () => {
        if (s.pending) return;
        s.pending = true;
        requestAnimationFrame(() => {
          s.pending = false;
          paint(s);
        });
      };
      const move = (e) => {
        s.hover = e.clientX - canvas.getBoundingClientRect().left;
        s.draw();
      };
      const leave = () => {
        s.hover = null;
        s.draw();
      };
      canvas.addEventListener('pointermove', move);
      canvas.addEventListener('pointerdown', move);
      canvas.addEventListener('pointerleave', leave);
      canvas.addEventListener('pointercancel', leave);
      if (window.ResizeObserver) new ResizeObserver(s.draw).observe(canvas);
      window.addEventListener('resize', s.draw);
    }
    Object.assign(s, { rows, candles, events, initial });
    s.draw();
  }
  globalThis.drawLine = (id, curve, initial) => update(id, curve, false, [], initial);
  globalThis.drawCandles = (id, rows, events = []) => update(id, rows, true, events);
})();
