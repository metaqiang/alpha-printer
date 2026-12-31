"""Frozen protocol for a seven-calendar-day research objective.

Run python3 -m experiments.weekly --lock and inspect the validation-only result.
Run python3 -m experiments.weekly --confirm to open the reserved final fifth.
"""

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from engine import ROOT, WARM, Settings, metrics
from research import panel
from strategies import MODELS, DETAILS, make_engine, weekly_windows, weekly_stats

OUT = Path(__file__).with_suffix('.json')
POLICY = [
    '锁定候选前只比较历史样本中段。先要求至少 30 笔、基准净收益为正、5 分钟收盘最大回撤低于 6%。同时满足双倍滑点净收益为正的优先。',
    '在同一资格级内，优先 7 自然日盈利窗口比例，其次双倍滑点的该比例、净收益，最后按模型名打破平局。若全部不合格，仅列研究候选。',
    '每天滚动一日，计入无交易的完整 7 天窗口，缺少行情的日期按零收益。窗口高度重叠，不可作为独立试验次数。非重叠统计从每段第一个自然日开始。',
    '所有模型只做多，使用 5 万美元独立账户。每个区段单独重置，计入估计行业费和单边 3 bp，压力测试单边 6 bp，另加一根延迟测试。',
    '末段虽对本次选模保留，此前项目已有其他实验观察过同一时段。固定股票池与完整交易日筛选有偏。所有结果是历史样本频率，未通过实盘准入。',
]


def digest():
    return sha256((ROOT / 'strategies.py').read_bytes() + Path(__file__).read_bytes()).hexdigest()


def summary(model, t, a, b, slip=3, delay=0, short=False):
    e = make_engine(model, t, Settings(slip=slip, delay=delay, short=short), a, b).run()
    m = metrics(e)
    assert e.done and not e.position and not e.pending
    assert abs(m['pnl'] - sum(r['pnl'] for r in e.trades)) < 1e-6
    windows = weekly_windows(e.daily,window=7)
    wins = windows[::7]
    weekly = weekly_stats(e.daily,window=7)
    weekly['nonoverlap'] = dict(
        count=len(wins),
        positive=sum(w['ret'] > 0 for w in wins),
        rate=sum(w['ret'] > 0 for w in wins) / len(wins) if wins else None,
    )
    phases = []
    for seq in range(7):
        group = windows[seq::7]
        if not group:
            continue
        weekday = date.fromisoformat(group[0]['start']).isoweekday()
        positive = sum(w['ret'] > 0 for w in group)
        phases.append(
            dict(weekday=weekday, count=len(group), positive=positive, rate=positive / len(group))
        )
    weekly['phases'] = sorted(phases, key=lambda x: x['weekday'])
    return dict(**m, **weekly, slip=slip, delay=delay, short=short)


def tier(row):
    m = row['validation']
    if m['trades'] < 30 or m['total'] <= 0 or m['mdd'] >= 0.06 or m['halted']:
        return 0
    return 2 if row['validationStress']['total'] > 0 else 1


def select(models):
    def rank(row):
        return (
            tier(row),
            row['validation']['rate'] or 0,
            row['validationStress']['rate'] or 0,
            row['validation']['total'],
            row['model'],
        )

    return max(models, key=rank)


def brief(rec):
    return (
        rec['trades'],
        round(rec['total'] * 100, 3),
        round(rec['rate'] * 100, 2),
        round(rec['mdd'] * 100, 3),
        round(rec['sharpe'] or 0, 2),
    )


def lock(t, cut, short=False):
    models = []
    for model, name in MODELS.items():
        row = dict(
            model=model,
            name=name,
            details=DETAILS[model],
            development=summary(model, t, WARM, t.split, short=short),
            validation=summary(model, t, t.split, cut, short=short),
            validationStress=summary(model, t, t.split, cut, slip=6, short=short),
        )
        row['tier'] = tier(row)
        models.append(row)
        print(
            model,
            'dev val stress',
            *(brief(row[k]) for k in ('development', 'validation', 'validationStress')),
            flush=True
        )
    result = select(models)
    print('Validation winner', result['model'], 'tier', result['tier'], flush=True)
    return dict(
        phase='locked',
        key='archive',
        fingerprint=t.fingerprint,
        code=digest(),
        symbols=t.symbols,
        short=short,
        policy=[
            (
                p.replace('所有模型只做多', '所有模型允许模拟做空，按一天 5% 年费估算借券成本，假设有券')
                if short
                else p
            )
            for p in POLICY
        ],
        selected=result['model'],
        tier=result['tier'],
        models=models,
        liveApproved=False,
    )


def confirm(t, cut, report):
    if (
        report['code'] != digest()
        or report['fingerprint'] != t.fingerprint
        or report['selected'] != select(report['models'])['model']
        or report['phase'] != 'locked'
    ):
        raise ValueError('确认前请核对冻结的验证结果、代码与行情指纹')
    short = report['short']
    for row in report['models']:
        model = row['model']
        row.update(
            confirmation=summary(model, t, cut, len(t.days), short=short),
            stress=summary(model, t, cut, len(t.days), slip=6, short=short),
            delayed=summary(model, t, cut, len(t.days), slip=6, delay=1, short=short),
            outOfSample=summary(model, t, t.split, len(t.days), short=short),
        )
        print(
            model,
            'confirm stress delay full',
            *(brief(row[k]) for k in ('confirmation', 'stress', 'delayed', 'outOfSample')),
            flush=True
        )
    report['phase'] = 'confirmed'
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--lock', action='store_true')
    action.add_argument('--confirm', action='store_true')
    args = parser.parse_args()
    t = panel('archive')
    cut = WARM + int((len(t.days) - WARM) * 0.80)
    if args.lock:
        result = lock(t, cut)
        result['longShort'] = lock(t, cut, short=True)
    else:
        result = json.loads(OUT.read_text())
        confirm(t, cut, result)
        confirm(t, cut, result['longShort'])
    temp = OUT.with_suffix('.json.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    temp.replace(OUT)
