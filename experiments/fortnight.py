"""Validation-first 14-calendar-day benchmark using the production Engine.

Run python3 -m experiments.fortnight --key recent --lock [--include-long].
Freeze that file before running the same command with --confirm in place of --lock.
"""

import argparse
from math import sqrt
from statistics import mean, stdev
import multiprocessing as mp
import os
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from engine import ROOT, WARM, Settings, metrics
from research import DATASETS, panel
from strategies import MODELS, DETAILS, WINDOW, make_engine, weekly_windows, weekly_stats

OUT = Path(__file__).with_suffix('.json')
POLICY = [
    '只在验证段排名。基准需至少 30 笔、净收益为正、最大回撤低于 6% 且未熔断。双倍滑点也满足这些条件的优先。均未达标则仅列研究候选。',
    '同档按综合分排名，14 自然日盈利占比占 55%，年化夏普占 25%，低回撤占 20%。前两项按基准与双倍滑点 2 比 1 加权，回撤取两者中较差值。',
    '从首日开始每天滑动一次，复合 14 个自然日的含费净收益。计入零收益窗口，缺行情日期按零收益。窗口相互重叠，另列 14 种起始偏移的非重叠统计。',
    '每段从 5 万美元独立起算，入场均额外延迟 5 分钟。估计行业费，零固定佣金，单边滑点含半价差 3 bp，双倍为 6 bp。极端情景为 12 bp 及每单 1 美元。',
    '验证段与末段合并的回测包含选模期。此前实验已使用旧样本末段，固定股票池及完整交易日筛选有偏。历史盈利比例无法保证未来表现，未通过实盘准入。',
]


def digest():
    return sha256((ROOT / 'strategies.py').read_bytes() + Path(__file__).read_bytes()).hexdigest()


def frequency(rows):
    wins = sum(w['ret'] > 0 for w in rows)
    return dict(count=len(rows), positive=wins, rate=wins / len(rows) if rows else None)


def annual(e):
    """Slice an uninterrupted NAV path. Rebase peaks each January, never reset holdings."""
    result = []
    start_nav = e.cfg.capital
    for year in sorted(set(r['day'][:4] for r in e.daily)):
        days = [r for r in e.daily if r['day'].startswith(year)]
        returns = [r['ret'] for r in days]
        sd = stdev(returns) if len(returns) > 1 else 0
        peak, mdd = start_nav, 0.0
        for stamp, nav, _ in e.curve:
            if stamp.startswith(year):
                peak = max(nav, peak)
                mdd = max(mdd, 1 - nav / peak)
        result.append(
            dict(
                year=int(year),
                start=days[0]['day'],
                end=days[-1]['day'],
                days=len(days),
                trades=sum(t['exited'].startswith(year) for t in e.trades),
                pnl=days[-1]['nav'] - start_nav,
                total=days[-1]['nav'] / start_nav - 1,
                mdd=mdd,
                sharpe=mean(returns) / sd * sqrt(252) if sd else None,
                **weekly_stats(days)
            )
        )
        start_nav = days[-1]['nav']
    return result


def summary(model, tape, start, end, slip=3, short=True, commission=0, years=False):
    cfg = Settings(slip=slip, short=short, delay=1, commission=commission)
    e = make_engine(model, tape, cfg, start, end)
    if hasattr(e, 'quotes'):
        e.quotes = False
    e.run()
    m = metrics(e)
    if not e.done or e.position or e.pending or abs(m['pnl'] - sum(r['pnl'] for r in e.trades)) > 1e-5:
        raise ArithmeticError('账户未结清或净值与交易明细不符')
    if years:
        m['years'] = annual(e)
    windows = weekly_windows(e.daily)
    phases = []
    for offset in range(min(WINDOW, len(windows))):
        rows = windows[offset::WINDOW]
        weekday = date.fromisoformat(rows[0]['start']).isoweekday()
        phases.append(dict(offset=offset, weekday=weekday, **frequency(rows)))
    return dict(
        **m,
        **weekly_stats(e.daily),
        nonoverlap=frequency(windows[::WINDOW]),
        phases=phases,
        slip=slip,
        delay=cfg.delay,
        short=short,
        commission=commission,
        shorts=sum(r['side'] < 0 for r in e.trades),
        rejects=len(e.rejections)
    )


def eligible(m):
    return (
        m['trades'] >= 30
        and m['total'] > 0
        and m['mdd'] < 0.06
        and not m['halted']
        and m['rate'] is not None
    )


def tier(row):
    return (2 if eligible(row['validationStress']) else 1) if eligible(row['validation']) else 0


def score(row):
    """Bound each component to 0..1. Missing Sharpe gets no credit."""
    base, stress = row['validation'], row['validationStress']

    def quality(m):
        s = m['sharpe']
        adjusted = 0.0 if s is None else 0.5 + min(3, max(-3, s)) / 6
        return 0.55 * (m['rate'] or 0) + 0.25 * adjusted

    worst = max(base['mdd'], stress['mdd'])
    return (2 * quality(base) + quality(stress)) / 3 + 0.20 * max(0, 1 - worst / 0.06)


def select(models):
    def rank(r):
        return (tier(r), score(r), r['validation']['rate'] or 0, r['validation']['total'], r['model'])

    return max(models, key=rank)


def brief(label, m):
    print(
        label,
        m['trades'],
        *(round(x * 100, 3) if x is not None else '-' for x in (m['total'], m['rate'], m['mdd'])),
        round(m['sharpe'] or 0, 2),
        flush=True
    )


def evaluate(job):
    key, model, start, end, short, slip, commission, years = job
    return summary(
        model, panel(key), start, end, slip=slip, short=short, commission=commission, years=years
    )


def batch(pool, key, models, short, stages):
    jobs = [
        (key, model, start, end, short, slip, fee, label == 'full')
        for model in models
        for label, (start, end, slip, fee) in stages.items()
    ]
    results = iter(pool.imap(evaluate, jobs) if pool else map(evaluate, jobs))
    for model in models:
        yield model, {label: next(results) for label in stages}


def lock(key, t, cut, short=True, pool=None):
    stages = dict(validation=(t.split, cut, 3, 0), validationStress=(t.split, cut, 6, 0))
    models = []
    for model, results in batch(pool, key, MODELS, short, stages):
        row = dict(model=model, name=MODELS[model], details=DETAILS[model], **results)
        row.update(tier=tier(row), score=score(row))
        models.append(row)
        brief(model, row['validation'])
    result = select(models)
    print(
        'Locked',
        key,
        'bidirectional' if short else 'long only',
        result['model'],
        result['tier'],
        flush=True,
    )
    direction = '允许模拟做空，假设有券，按年费 5% 计一天借券成本。' if short else '仅做多。'
    return dict(
        phase='locked',
        key=key,
        fingerprint=t.fingerprint,
        code=digest(),
        symbols=t.symbols,
        short=short,
        window=WINDOW,
        delay=1,
        policy=POLICY + [direction, DATASETS[key][2]],
        selected=result['model'],
        tier=result['tier'],
        models=models,
        liveApproved=False,
    )


def verify(t, key, report, short):
    if (
        report['phase'] != 'locked'
        or report['fingerprint'] != t.fingerprint
        or report['code'] != digest()
        or report['key'] != key
        or report['selected'] != select(report['models'])['model']
        or [r['model'] for r in report['models']] != list(MODELS)
        or report['short'] != short
        or report['window'] != WINDOW
        or report['delay'] != 1
    ):
        raise ValueError('请核对冻结记录、策略代码、交易方向及行情指纹')


def confirm(t, cut, report, pool=None):
    rows = {r['model']: r for r in report['models']}
    models = sorted(rows, key=lambda model: model != report['selected'])
    end = len(t.days)
    stages = dict(
        confirmation=(cut, end, 3, 0),
        stress=(cut, end, 6, 0),
        outOfSample=(t.split, end, 3, 0),
        full=(WARM, end, 3, 0),
    )
    for model, results in batch(pool, report['key'], models, report['short'], stages):
        rows[model].update(results)
        brief(model + ' confirmation', rows[model]['confirmation'])
        brief(model + ' full', rows[model]['full'])
    winner = rows[report['selected']]
    winner['extreme'] = summary(
        report['selected'], t, cut, end, slip=12, short=report['short'], commission=1
    )
    brief(report['selected'] + ' extreme', winner['extreme'])
    report['phase'] = 'confirmed'


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--lock', action='store_true')
    mode.add_argument('--confirm', action='store_true')
    parser.add_argument(
        '--key', choices=tuple(DATASETS), default='recent' if 'recent' in DATASETS else 'archive'
    )
    parser.add_argument('--include-long', action='store_true', help='Also lock long-only control')
    parser.add_argument('--output', type=Path, default=OUT)
    parser.add_argument('--workers', type=int, default=min(5, os.cpu_count() or 1))
    args = parser.parse_args()
    tape = panel(args.key)
    cut = WARM + int((len(tape.days) - WARM) * 0.80)
    # This CLI is single-threaded. POSIX fork shares the immutable preloaded
    # tape across workers. Platforms without fork load once per worker instead.
    ctx = mp.get_context('fork' if 'fork' in mp.get_all_start_methods() else 'spawn')
    pool = ctx.Pool(args.workers) if args.workers > 1 else None
    try:
        if args.lock:
            result = lock(args.key, tape, cut, pool=pool)
            if args.include_long:
                result['longOnly'] = lock(args.key, tape, cut, short=False, pool=pool)
        else:
            result = json.loads(args.output.read_text())
            verify(tape, args.key, result, True)
            if 'longOnly' in result:
                verify(tape, args.key, result['longOnly'], False)
            confirm(tape, cut, result, pool=pool)
            if 'longOnly' in result:
                confirm(tape, cut, result['longOnly'], pool=pool)
    finally:
        if pool:
            pool.close()
            pool.join()
    tmp = args.output.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    tmp.replace(args.output)
