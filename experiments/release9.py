"""Continuous ten-year backtest, cross-checks and optional minute replay input."""

import argparse
import csv
from hashlib import sha256
import json
from math import isclose, prod, sqrt
from pathlib import Path
from statistics import mean, stdev

import backtests
import long_history
import opening_flow as flow
from engine import BARS, ROOT
from experiments.recovery6 import path_hash


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def study(plans=None):
    t = long_history.panel()
    row = backtests.run(dict(key=flow.KEY, stress=True))
    stats, days, trades = row['stats'], row['days'], row['trades']
    assert row['start'] == long_history.START and row['end'] == '2026-09-30'
    assert len(days) == 2491 and len(row['points']) == 1 + len(days) * BARS
    assert not row['coverage']['excluded'] and not row['coverage']['unverified']
    assert not stats['pauses'] and not stats['halted']
    assert len(trades) + len(row['rejections']) == len(row['signals'])
    assert all(x['at'][:10] not in t.skipped for x in row['signals'])
    assert len({tr['opened'][:10] for tr in trades}) == len(trades)
    initial = row['config']['capital']
    pnl = {}
    for tr in trades:
        day = tr['opened'][:10]
        assert tr['exited'][:10] == day and tr['opened'].endswith('10:05')
        assert tr['qty'] > 0 and tr['side'] * (tr['entry'] - tr['limit']) <= 0
        pnl[day] = (tr['exit'] - tr['entry']) * tr['side'] * tr['qty'] - tr['entry_fee'] - tr['exit_fee']
        assert isclose(pnl[day], tr['pnl'], abs_tol=1e-6)
    nav = peak = initial
    returns = []
    for d in days:
        p = pnl.get(d['day'], 0)
        returns.append(p / nav)
        nav += p
        assert isclose(nav, d['nav'], abs_tol=1e-6)
    assert isclose(nav / initial, prod(1 + y['total'] for y in row['years']), abs_tol=1e-10)
    assert isclose(mean(returns) / stdev(returns) * sqrt(252), stats['sharpe'], abs_tol=1e-9)
    worst = 0
    peak_stamp = row['points'][0][0]
    for stamp, value, _ in row['points']:
        if value > peak:
            peak, peak_stamp = value, stamp
        dd = 1 - value / peak
        if dd > worst:
            worst = dd
            episode = dict(peakAt=peak_stamp, peak=peak, troughAt=stamp, trough=value)
    assert isclose(worst, stats['mdd'], abs_tol=1e-8)
    episode['recoveredAt'] = next((s for s, v, _ in row['points']
                                    if s > episode['troughAt'] and v >= episode['peak']), None)
    info = backtests.minute_plans(row)
    steps = info['steps']
    if plans:
        save(plans, info)
    path = ROOT / 'output' / 'Alpha-Printer-Daily-9.csv'
    path.parent.mkdir(exist_ok=True)
    by_day = {x['opened'][:10]: x for x in trades}
    signals = {x['signal'][:10] for x in row['signals']}
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['交易日', '期初净值', '日末净值', '净盈亏', '状态', '标的', '方向', '股数', '进场', '进价', '退出', '出价', '退出原因'])
        for d in days:
            date = d['day']
            state = ('成交' if date in by_day else '限价未成交' if date in signals
                     else '基准缺失' if date in t.skipped else '无信号')
            tr = by_day.get(date, {})
            w.writerow([date, *[f'{d[k]:.4f}' for k in ('openNav', 'nav', 'pnl')], state, tr.get('symbol'),
                        {1: '多', -1: '空'}.get(tr.get('side')),
                        *[tr.get(k) for k in ('qty', 'opened', 'entry', 'exited', 'exit', 'reason')]])
    report = dict(model=row['model'], name=flow.NAME, data=t.fingerprint, selection=True, liveApproved=False,
                  config=row['config'], steps=steps, stats=stats, ending=nav, signals=len(signals),
                  rejected=len(row['rejections']), skipped=sorted(t.skipped), pathSha256=path_hash(trades),
                  curveSha256=sha256(path.read_bytes()).hexdigest(), years=row['years'], sides=row['sides'],
                  targets=row['targets'], episode=episode, scenarios=row['scenarios'],
                  firstTrade=trades[0], worstDay=min(days, key=lambda x: x['ret'])['day'],
                  worstDailyReturn=min(returns))
    save(ROOT / 'experiments' / 'release9.json', report)
    print(stats, episode, nav, len(signals), len(t.skipped), flush=True)
    for s in row['scenarios']:
        print(s['label'], s['cagr'], s['mdd'], s['pauses'])
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plans', type=Path)
    study(parser.parse_args().plans)
