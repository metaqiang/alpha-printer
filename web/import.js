// Local files only. Bar timestamps denote the start, never the completion time.
async function importBars(files, allowedSymbols) {
  const allowed = new Set(allowedSymbols);
  const inputs = Array.from(files || []);
  const fail = (reason) => {
    throw new Error(reason);
  };
  if (!inputs.length || inputs.length > allowed.size) fail('请选择白名单内每只美股各一份 CSV');
  if (
    inputs.some((f) => !Number.isSafeInteger(f.size) || f.size <= 0) ||
    inputs.reduce((sum, f) => sum + f.size, 0) > 32 * 1024 * 1024
  ) {
    fail('文件不能为空，所选 CSV 总计最多 32 MiB');
  }

  const ny = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });
  // Same full-day calendar as marketdata.py, including early closes.
  const closed = {
    2024: '0101 0115 0219 0329 0527 0619 0703 0704 0902 1128 1129 1224 1225',
    2025: '0101 0109 0120 0217 0418 0526 0619 0703 0704 0901 1127 1128 1224 1225',
    2026: '0101 0119 0216 0403 0525 0619 0703 0907 1126 1127 1224 1225',
    2027: '0101 0118 0215 0326 0531 0618 0705 0906 1125 1126 1224',
    2028: '0117 0221 0414 0529 0619 0703 0704 0904 1123 1124 1225',
  };
  const stamp =
    /^(\d{4}-\d\d-\d\d)[T ]([01]\d|2[0-3]):([0-5]\d)(?::([0-5]\d)(\.\d{1,9})?)?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;
  const numeric = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;
  const now = Date.now(), panels = new Map(), dates = new Set();
  for (const file of inputs) {
    const symbol = /^([a-z]{1,5}(?:[.-][a-z])?)\.csv$/i.exec(file.name)?.[1].toUpperCase();
    if (!symbol || !allowed.has(symbol)) fail('请用白名单内的代码命名文件，例如 MU.csv');
    if (panels.has(symbol)) fail(symbol + ' 出现多次，请合并为一个文件');
    let raw;
    try {
      raw = await file.text();
    } catch {
      fail(symbol + ' 文件读取失败');
    }
    if (/["\0\uFFFD]/.test(raw)) fail(symbol + ' 请提供 UTF-8 无引号 CSV');
    const lines = raw.trim().split(/\r?\n/, 600001);
    if (lines.length > 600000 || lines[0].length > 2048) fail(symbol + ' 行数过多或表头过长');
    const fields = lines[0].split(',').map((s) =>
      s.trim().toLowerCase().replace(/^datetime$/, 'timestamp')
    );
    const indices = ['timestamp', 'open', 'high', 'low', 'close', 'volume'].map((x) =>
      fields.indexOf(x)
    );
    if (fields.length > 32 || new Set(fields).size !== fields.length || indices.includes(-1)) {
      fail(symbol + ' 请检查列名 timestamp,open,high,low,close,volume');
    }
    const labels = ['ticker', 'symbol'].map((k) => fields.indexOf(k)).filter((i) => i >= 0);
    const panel = new Map();
    panels.set(symbol, panel);
    for (let n = 1; n < lines.length; n++) {
      if (!lines[n].trim()) continue;
      const error = (reason) => fail(symbol + ' 第 ' + (n + 1) + ' 行' + reason);
      if (lines[n].length > 2048) error('过长');
      const row = lines[n].split(',').map((s) => s.trim());
      if (row.length !== fields.length || labels.some((i) => row[i].toUpperCase() !== symbol)) {
        error('列数或股票代码不符');
      }
      const t = stamp.exec(row[indices[0]]);
      if (!t) error('需要带时区的 ISO 8601 开始时间');
      const ms = Date.parse(t[1] + 'T' + t[2] + ':' + t[3] + ':00' + t[6]);
      if (!Number.isFinite(ms) || new Date(t[1]).toISOString().slice(0, 10) !== t[1]) {
        error('日期无效');
      }
      const parts = {};
      for (const p of ny.formatToParts(ms)) parts[p.type] = p.value;
      const minute = Number(parts.hour) * 60 + Number(parts.minute) - 570;
      if (minute < 0 || minute >= 390) continue;
      const key = parts.year + '-' + parts.month + '-' + parts.day;
      dates.add(key);
      if (!panel.has(key)) panel.set(key, { bars: [], count: 0 });
      const day = panel.get(key), slot = minute / 5;
      if (day.bad) continue;
      if (!day.count) {
        const dow = new Date(key).getUTCDay();
        day.bad = dow === 0 || dow === 6 || closed[parts.year]?.includes(parts.month + parts.day);
      }
      const values = indices.slice(1).map((i) => numeric.test(row[i]) ? Number(row[i]) : NaN);
      const [o, h, l, c, v] = values;
      if (
        day.bad || !Number.isInteger(slot) || Number(t[4] || 0) || Number(t[5] || 0) ||
        ms + 300000 > now || day.bars[slot] || !values.every(Number.isFinite) ||
        !(0 < l && l <= Math.min(o, c) && Math.max(o, c) <= h && v >= 0)
      ) {
        day.bad = true;
        continue;
      }
      day.bars[slot] = values;
      day.count++;
    }
  }
  const symbols = [...panels.keys()].sort(), days = [], excluded = [], data = {};
  for (const key of [...dates].sort()) {
    const complete = symbols.every((s) => {
      const d = panels.get(s).get(key);
      return d && !d.bad && d.count === 78;
    });
    (complete ? days : excluded).push(key);
  }
  if (days.length < 25) {
    fail('仅有 ' + days.length + ' 个共同完整交易日，至少需要 25 天，每天 78 根 5 分钟线');
  }
  for (const s of symbols) data[s] = days.map((k) => panels.get(s).get(k).bars);
  return { symbols, days, split: 20 + Math.floor((days.length - 20) * .4), data, excluded };
}
