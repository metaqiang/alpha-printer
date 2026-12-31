"""Fixed six-rule opening study. All decisions and trades end by 2025-09-30 ET.

TZ=UTC0 python3 -m experiments.opening_study --input /tmp/ap5bars --output /tmp/open.json
Add --top-four to choose stocks on development data, or --direction long for long only.
The first 20 sessions *inside* the study are warm-up. No later bars are parsed.
"""

import argparse
from bisect import bisect_left
from copy import copy
from datetime import datetime
from hashlib import sha256
import json
from math import floor, isfinite
import multiprocessing as mp
from pathlib import Path
from statistics import mean, median
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from engine import BARS, WARM, NAMES, Engine, Settings, Tape, metrics
from experiments.fortnight import select, score, tier
from strategies import weekly_stats

FIRST, SPLIT, LAST = '2021-10-01', '2023-10-01', '2025-09-30'
RULES = {f'{kind}{5*n}': (n, kind == 'reversal') for n in (1, 3, 6) for kind in ('momentum', 'reversal')}
ET = ZoneInfo('America/New_York')
POLICY = [
    '2021-10-01 至 2023-09-30 开发，前 20 个交易日预热。2023-10-01 至 2025-09-30 验证。按各股票完整共同交易日取交集。',
    '开盘 5、15、30 分钟总量至少为过去 20 个交易日同一时段均量的 1.5 倍。开盘区间方向取区间收盘相对首根开盘的方向，平盘剔除。',
    '区间结束后逐根扫描至 10:30 收盘。顺势取收盘沿开盘方向突破区间的股票。反转要求该根向同侧刺穿且收盘严格回到区间内部，反向开仓。',
    '仅做多先过滤空头。最早出现信号时选量比最高者，同量比按代码降序。每天仅尝试一次，超限价不追单。',
    '额外延迟 5 分钟入场。单边 3 或 6 bp，零固定佣金，另估行业费，假定有券并按 5% 年费计一天。整数股，0.20% 风险、20% 名义上限，止损 1.5%、止盈 2.5%。',
    '分段账户独立重置。年度从连续账户切片，保留实际风险状态，分年展示回撤从年初重新计峰值。空仓日和休市日零收益。',
    '可选前四股只按开发期单股 6 策略 × 2 成本 × 4 半年度的多空表现排名。盈利次数、中位净收益降序，平均回撤、代码升序。',
    '沿用 fortnight 的验证分档与主评分。基准至少 30 笔、正收益、回撤低于 6% 且未熔断，双倍同样达标者优先。同档按 14 日盈利占比、夏普、低回撤 55/25/20 加权。',
    '另列 14 日、30 日、夏普、低回撤 45/15/25/15 综合分作诊断。两种成本按 2 比 1 加权。多个候选共用历史，不能据此判断实盘收益。',
]


def read_bars(path, digest):
    days = {}
    digest.update(path.name.encode())
    with path.open(encoding='utf-8-sig') as source:
        if next(source).strip() != 'timestamp,open,high,low,close,volume':
            raise ValueError(f'{path.name} 列名不符')
        for line in source:
            day = line[:10]
            if day > LAST:
                break
            if day < FIRST:
                continue
            stamp, *fields = line.strip().split(',')
            ts = datetime.fromisoformat(stamp)
            rows = days.setdefault(day, [])
            op, hi, lo, close, vol = map(float, fields)
            if (
                ts.tzinfo is None
                or ts.astimezone(ET).utcoffset() != ts.utcoffset()
                or ts.hour * 60 + ts.minute != 570 + len(rows) * 5
                or ts.second
                or ts.microsecond
                or not all(map(isfinite, (op, hi, lo, close, vol)))
                or vol <= 0
                or not 0 < lo <= min(op, close) <= max(op, close) <= hi
            ):
                raise ValueError(f'{path.name} 无效行情 {stamp}')
            rows.append((ts, op, hi, lo, close, vol))
            digest.update(line.encode())
    if list(days) != sorted(days) or any(len(rows) != BARS for rows in days.values()):
        raise ValueError(f'{path.name} 需要完整、按时间排序的 5 分钟行情')
    return days


class OpeningTape(Tape):
    def __init__(self, folder):
        digest = sha256()
        files = sorted(folder.glob('*.csv'))
        if not files or any(p.stem not in NAMES for p in files):
            raise ValueError('输入目录须只含受支持美股的 CSV 文件')
        super().__init__({p.stem: read_bars(p, digest) for p in files})
        if len(files) != len(self.symbols) or self.days[0] != FIRST or self.days[-1] != LAST:
            raise ValueError('各股须覆盖研究期首尾')
        self.split = bisect_left(self.days, SPLIT)
        self.fingerprint = digest.hexdigest()

    def refs(self, d):
        if d not in self._refs:
            previous = self.days[d - WARM : d]
            self._refs[d] = {
                n: {
                    s: sum(sum(b[5] for b in data[day][:n]) for day in previous) / WARM
                    for s, data in self.data.items()
                }
                for n in (1, 3, 6)
            }
        return self._refs[d]


class Opening(Engine):
    def __init__(self, tape, cfg, start, end, rule):
        super().__init__(tape, cfg, start, end)
        self.rule = rule
        self.length, self.fade = RULES[rule]

    def _scan(self, i, refs):
        n = self.length
        if i == n - 1:
            self.ranges = {}
            for s, bars in self.history.items():
                rv = sum(b[5] for b in bars) / refs[n][s]
                move = bars[-1][4] - bars[0][1]
                if move and rv >= 1.5:
                    self.ranges[s] = (
                        rv,
                        1 if move > 0 else -1,
                        max(b[2] for b in bars),
                        min(b[3] for b in bars),
                    )
        if not n <= i <= 11 or self.seen or self.frozen or self.halted or self.daily_halt:
            return
        choices = []
        for s, (rv, side, hi, lo) in self.ranges.items():
            bar = self.history[s][-1]
            px = bar[4]
            if self.fade:
                pierced = bar[2] > hi if side == 1 else bar[3] < lo
                if not pierced or not lo < px < hi:
                    continue
                side = -side
            elif not (px > hi if side == 1 else px < lo):
                continue
            if s in self.universe and (side == 1 or self.cfg.short):
                choices.append((rv, s, side, px))
        if not choices:
            return
        rv, s, side, px = max(choices)
        self.seen.add(s)
        scale = 0.5 if self.dd >= 0.04 else 1.0
        unit = (
            px
            * 1.005
            * (0.015 + 2 * self.cfg.slip / 10000 + 0.00003 + (self.cfg.borrow / 36000 if side < 0 else 0))
            + 0.000195
        )
        budget = self.nav * self.cfg.risk / 100 * scale - 2 * self.cfg.commission - 0.02
        qty = floor(min(budget / unit, self.nav * 0.20 * scale / (px * 1.005)))
        if qty > 0:
            self.pending = dict(
                symbol=s,
                side=side,
                qty=qty,
                reference=px,
                limit=px * (1 + side * 0.005),
                fraction=0.015,
                rv=rv,
                signal=self.clock,
                due=self.index + 1 + self.cfg.delay,
                approved=not self.manual,
                model=self.rule,
            )

    def _enter(self, p, quote, stamp):
        super()._enter(p, quote, stamp)
        if self.position:
            self.position['target'] = self.position['entry'] * (1 + p['side'] * 0.025)
            self.events[-1]['reason'] = self.rule


def summarize(segment):
    m = metrics(segment)
    return dict(
        **m,
        **weekly_stats(segment.daily, 14),
        month=weekly_stats(segment.daily, 30),
        activity=m['active'] / m['days'],
        shorts=sum(t['side'] < 0 for t in segment.trades),
    )


def annual(e, october=False):
    """Return calendar years, or October through September. Never reset actual risk."""

    def key(stamp):
        return int(stamp[:4]) + int(october and stamp[5:7] >= '10')

    capital = e.cfg.capital
    results = []
    for year in sorted(set(key(d['day']) for d in e.daily)):
        daily = [d for d in e.daily if key(d['day']) == year]
        trades = [t for t in e.trades if key(t['exited']) == year]
        peak, mdd = capital, 0.0
        for stamp, nav, _ in e.curve:
            if key(stamp) == year:
                peak = max(peak, nav)
                mdd = max(mdd, 1 - nav / peak)
        segment = SimpleNamespace(
            daily=daily,
            trades=trades,
            cfg=Settings(capital=capital),
            nav=daily[-1]['nav'],
            maxdd=mdd,
            tape=SimpleNamespace(days=[r['day'] for r in daily]),
            start=0,
            end=len(daily),
            halted=False,
            fees=0,
            slippage=0,
        )
        result = summarize(segment)
        # Execution fees, impact and the circuit breaker are reported for the full path.
        for name in ('fees', 'impact', 'halted'):
            del result[name]
        results.append(dict(year=year, **result))
        capital = segment.nav
    return results


def evaluate(job):
    symbols, rule, short, slip, a, b, kind = job
    t = copy(TAPE)
    t.symbols = symbols
    e = Opening(t, Settings(short=short, delay=1, slip=slip), a, b, rule).run()
    if (
        not e.done
        or e.position
        or e.pending
        or abs(e.nav - e.cfg.capital - sum(r['pnl'] for r in e.trades)) > 1e-5
    ):
        raise ArithmeticError('交易未清或损益不符')
    if kind == 'screen':
        return dict(total=e.nav / e.cfg.capital - 1, mdd=e.maxdd)
    result = summarize(e)
    result.update(
        slip=slip,
        rejects=len(e.rejections),
        sides=[
            dict(
                side=k,
                count=sum(r['side'] == k for r in e.trades),
                pnl=sum(r['pnl'] for r in e.trades if r['side'] == k),
            )
            for k in [1, -1]
        ],
    )
    if kind.startswith('full'):
        result.update(years=annual(e), studyYears=annual(e, True))
    return result


def rank_stocks(run):
    edges = [WARM] + [bisect_left(TAPE.days, s) for s in ('2022-04-01', '2022-10-01', '2023-04-01', SPLIT)]
    jobs = [
        ((sym,), rule, True, slip, a, b, 'screen')
        for sym in TAPE.symbols
        for rule in RULES
        for slip in (3, 6)
        for a, b in zip(edges, edges[1:])
    ]
    if any(b <= a or TAPE.days[b - 1] >= SPLIT for a, b in zip(edges, edges[1:])):
        raise ValueError('开发区间不足')
    rows = run(jobs)
    rank = []
    for sym in TAPE.symbols:
        sample = [r for j, r in zip(jobs, rows) if j[0] == (sym,)]
        returns = [x['total'] for x in sample]
        rank.append(
            dict(
                symbol=sym,
                positive=sum(x > 0 for x in returns),
                median=median(returns),
                mdd=mean(x['mdd'] for x in sample),
            )
        )
    return sorted(rank, key=lambda x: (-x['positive'], -x['median'], x['mdd'], x['symbol']))


def joint(m):
    sharpe = (0.5 + max(-3, min(3, m['sharpe'])) / 6) if m['sharpe'] is not None else 0.0
    return 0.45 * m['rate'] + 0.15 * m['month']['rate'] + 0.25 * sharpe + 0.15 * max(0, 1 - m['mdd'] / 0.06)


def study(run, symbols, short):
    cut, end = TAPE.split, len(TAPE.days)
    sections = dict(
        development=(WARM, cut, 3),
        developmentStress=(WARM, cut, 6),
        validation=(cut, end, 3),
        validationStress=(cut, end, 6),
        full=(WARM, end, 3),
        fullStress=(WARM, end, 6),
    )
    jobs = [(symbols, rule, short, slip, a, b, k) for rule in RULES for k, (a, b, slip) in sections.items()]
    it = iter(run(jobs))
    models = []
    for rule in RULES:
        row = dict(model=rule, **{k: next(it) for k in sections})
        row.update(
            tier=tier(row),
            fortnightScore=score(row),
            jointScore=(2 * joint(row['validation']) + joint(row['validationStress'])) / 3,
        )
        models.append(row)
    best = select(models)
    return dict(short=short, selected=best['model'] if tier(best) else None, models=models)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--input', '--data', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--workers', type=int, default=6)
    p.add_argument('--direction', choices=('long', 'both', 'all'), default='all')
    p.add_argument('--top-four', action='store_true')
    args = p.parse_args()
    TAPE = OpeningTape(args.input)
    # Precompute only lagged references. A single-threaded run is portable to non-POSIX systems.
    for d in range(WARM, len(TAPE.days)):
        TAPE.refs(d)
    pool = (
        mp.get_context('fork').Pool(args.workers)
        if args.workers > 1 and 'fork' in mp.get_all_start_methods()
        else None
    )

    def run(jobs):
        return pool.map(evaluate, jobs, chunksize=2) if pool else list(map(evaluate, jobs))

    try:
        ranking = rank_stocks(run) if args.top_four else []
        symbols = tuple(x['symbol'] for x in ranking[:4]) or TAPE.symbols
        result = dict(
            policy=POLICY,
            universe=TAPE.symbols,
            symbols=symbols,
            excluded=TAPE.excluded,
            fingerprint=TAPE.fingerprint,
            ranking=ranking,
            liveApproved=False,
        )
        for k in ('long', 'both'):
            if args.direction in ('all', k):
                result[k] = study(run, symbols, k == 'both')
                print(k, result[k]['selected'], flush=True)
    finally:
        if pool:
            pool.close()
            pool.join()
    args.output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
