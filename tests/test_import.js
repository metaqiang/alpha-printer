// jsc web/import.js tests/test_import.js
(async function () {
  const assert = (ok, reason) => {
    if (!ok) throw Error(reason);
  };
  const file = (name, text) => ({ name, size: text.length, text: async () => text });
  const allowed = ['MU', 'NVDA'];
  const head = 'Datetime,Open,High,Low,Close,Volume,Ticker\n';
  function bars(day, symbol = 'MU') {
    const utc = Date.parse(day + (day < '2025-03-10' ? 'T14:30:00Z' : 'T13:30:00Z'));
    return Array.from(
      { length: 78 },
      (_, n) => new Date(utc + n * 300000).toISOString() + ',35,39,34,38,' + (10.5 + n) + ',' + symbol,
    );
  }
  const dates = [];
  for (let t = Date.parse('2025-02-18'); dates.length < 35; t += 86400000) {
    const d = new Date(t);
    if (d.getUTCDay() % 6) dates.push(d.toISOString().slice(0, 10));
  }
  const csv = head + dates.flatMap((d) => bars(d)).join('\n');
  const mu = file('mu.csv', csv);
  const rows = dates.slice(1).map((d) => bars(d, 'NVDA'));
  rows[0].pop(); // Missing bar
  rows[1][34] = rows[1][35]; // Duplicate bar
  rows[2][0] = rows[2][0].replace('35,39', '35,30'); // Inverted high
  rows[3][1] = rows[3][1].replace('11.5', 'NaN');
  rows[4][0] = rows[4][0].replace(':00.000Z', ':01.000Z');
  const nvda = file('NVDA.csv', head + rows.flat().reverse().join('\r\n'));
  const result = await importBars([nvda, mu], allowed);
  assert(result.symbols.join() === 'MU,NVDA', '不依赖文件顺序');
  assert(result.days.join() === dates.slice(6).join(), '跨夏令时取交集');
  assert(result.excluded.join() === dates.slice(0, 6).join(), '完整剔除有问题的交易日');
  assert(result.split === 23, '按时间切分');
  assert(result.data.NVDA[0][0].join() === '35,39,34,38,10.5', '按时间排序，保留小数量');
  assert(result.data.MU.every((day) => day.length === 78), '每个交易日有 78 根 K 线');

  async function reject(inputs, pattern) {
    try {
      await importBars(inputs, allowed);
    } catch (e) {
      assert(pattern.test(e.message), e.message);
      return;
    }
    throw Error('应拒绝输入 ' + pattern);
  }
  await reject([], /请选择/);
  await reject([mu, mu], /多次/);
  await reject([file('../MU.csv', csv)], /白名单/);
  await reject([file('NVDA.csv', csv)], /代码/);
  await reject([{ ...mu, size: 33 * 1024 * 1024 }], /32 MiB/);
  await reject([file('MU.csv', csv.replace('Volume', 'Close'))], /列名/);
  await reject([file('MU.csv', csv.replace('Z,', ','))], /时区/);
  await reject([file('MU.csv', csv.replace('2025-02-18', '2025-02-31'))], /日期/);
  const last24 = dates.slice(-24).flatMap((d) => bars(d));
  for (const day of ['2025-03-08', '2025-07-03', '2025-07-04', '2050-03-23']) {
    await reject([file('MU.csv', head + last24.concat(bars(day)).join('\n'))], /24 个共同/);
  }
  (globalThis.print || console.log)('浏览器 CSV 导入检查通过');
})().catch((e) => {
  if (globalThis.quit) {
    print(e.message, e.stack);
    quit(1);
  }
  throw e;
});
