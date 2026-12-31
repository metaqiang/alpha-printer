"""Run the public backtest interface against the independent fixed-budget audit.

TZ=UTC0 python3 -B -m experiments.recovery6

Only recorded archive data and independent cash accounts are used. The 25 bp
case exercises the recovery mechanism and is excluded from model selection.
"""

from collections import Counter
from hashlib import sha256
import json
from math import isclose
from pathlib import Path

import backtests
import opening_flow as flow

HERE = Path(__file__).resolve().parent


def bar_index(stamp):
    minute = int(stamp[11:13]) * 60 + int(stamp[14:16]) - 570
    assert 0 <= minute < 390 and minute % 5 == 0
    return minute // 5


def path_hash(trades):
    rows = []
    for trade in trades:
        day = trade['opened'][:10]
        assert day == trade['exited'][:10]
        side, qty = trade['side'], trade['qty']
        # Match the independent audit's order of fee subtraction before
        # hashing. The engine subtracts the same two fees in reverse order.
        pnl = side * (trade['exit'] - trade['entry']) * qty - trade['entry_fee'] - trade['exit_fee']
        assert isclose(pnl, trade['pnl'], rel_tol=0, abs_tol=1e-9)
        rows.append(
            (day, trade['symbol'], side, qty, bar_index(trade['opened']), bar_index(trade['exited']), pnl)
        )
    return sha256(json.dumps(rows, separators=(',', ':')).encode()).hexdigest()


def check_match(period, result, ref):
    stats = result['stats']
    assert ref['haltedAt'] is None and not stats['halted'] and stats['pauses'] == stats['probes'] == 0
    assert result['pathSha256'] == ref['pathSha256']
    for k in ('start', 'end', 'days', 'trades'):
        assert stats[k] == ref[k], (k, stats[k], ref[k])
    fields = ['pnl', 'total', 'mdd', 'sharpe', 'fees', 'impact']
    # Both use exact year counts on whole-anniversary intervals. On partial
    # years the API counts anniversaries plus a fraction, the audit uses 365.25.
    if period in ('full', 'confirmation'):
        fields.append('cagr')
    for k in fields:
        assert isclose(stats[k], ref[k], rel_tol=0, abs_tol=1e-8), (k, stats[k], ref[k])
    assert result['weekly']['rate'] == ref['rate14'] and result['month']['rate'] == ref['rate30']
    assert result['rejections'] == ref['rejections']
    assert result['exits'] == ref['exits']
    short = next(side for side in result['sides'] if side['side'] == -1)
    assert short['trades'] == ref['shortTrades']
    assert isclose(short['pnl'], ref['shortPnl'], rel_tol=0, abs_tol=1e-8)
    assert result['targets']['calendar']['count'] == ref['fullCalendarYears']
    assert result['targets']['calendar']['met'] == ref['yearsWithNetAtLeast10Pct']
    for current, prior in zip(result['years'], ref['years'], strict=True):
        for k in ('year', 'start', 'end', 'days', 'trades'):
            assert current[k] == prior[k], (k, current[k], prior[k])
        for k in ('pnl', 'total', 'mdd', 'sharpe'):
            assert isclose(current[k], prior[k], rel_tol=0, abs_tol=1e-8), (k, current[k], prior[k])


def replay(start, end, slip, delay, commission):
    config = dict(
        capital=50000,
        risk=0.9,
        short=True,
        borrow=5,
        symbols=list(flow.DEFAULT),
        slip=slip,
        delay=delay,
        commission=commission,
    )
    run = backtests.replay_v6(
        dict(key=flow.KEY, model=flow.ADAPTIVE, start=start, end=end, config=config, stress=False)
    )
    assert run['config'] == config and run['start'] == start and run['end'] == end
    result = {k: run[k] for k in ('config', 'stats', 'years', 'targets', 'sides')}
    for k in ('weekly', 'month'):
        result[k] = {
            key: run[k][key]
            for key in (
                'window',
                'count',
                'positive',
                'flat',
                'negative',
                'rate',
                'median',
                'worst',
                'best',
            )
        }
    result.update(
        pathSha256=path_hash(run['trades']),
        rejections=len(run['rejections']),
        exits=dict(Counter(t['reason'] for t in run['trades'])),
        matched=None,
    )
    probes = [t for t in run['trades'] if t['probeScale'] is not None]
    assert len(probes) == result['stats']['probes']
    if probes:
        assert all(
            t['rv'] >= 1.5 and t['openingVolatility'] <= 0.025 and t['probeScale'] in (0.02, 0.1, 0.25)
            for t in probes
        )
        # Verify at least five skipped common full sessions before each
        # recovery fill. A rejected signal is never counted as a fill.
        offsets = {d['day']: i for i, d in enumerate(run['days'])}
        gaps = []
        for previous, current in zip(run['trades'], run['trades'][1:]):
            if current['probeScale'] is not None:
                gaps.append(offsets[current['opened'][:10]] - offsets[previous['exited'][:10]] - 1)
        assert len(gaps) == len(probes) and min(gaps) >= 5
        scale_counts = Counter(t['probeScale'] for t in probes)
        result['trial'] = dict(
            first=probes[0]['opened'],
            last=probes[-1]['opened'],
            minSkippedSessions=min(gaps),
            scaleCounts={str(scale): scale_counts[scale] for scale in (0.25, 0.1, 0.02)},
            pnl=sum(t['pnl'] for t in probes),
        )
    return result


def study():
    audit = (HERE / 'target_audit6.json').read_bytes()
    ref = json.loads(audit)
    assert ref['locked'] == sha256((HERE / 'locked6.json').read_bytes()).hexdigest()
    assert ref['data'] == flow.SNAPSHOT == flow.panel().fingerprint
    assert list(flow.DEFAULT) == ref['symbols']
    summary = dict(
        key=flow.KEY,
        model=flow.ADAPTIVE,
        symbols=ref['symbols'],
        limits=ref['limits'],
        data=ref['data'],
        locked=ref['locked'],
        auditSha256=sha256(audit).hexdigest(),
        autoResume=True,
        liveApproved=False,
        selection=False,
        costs=ref['costs'],
        method='六股多空，四段分别从五万美元起算。与不恢复对照核对成交路径、累计及逐年表现。复合年收益按 API 周年口径，非整年区间不与 365.25 日折算值直接比较。单边 25 bp 仅验证暂停与试单。',
    )
    for period, scenarios in ref['both'].items():
        rows = summary[period] = {}
        for name, prior in scenarios.items():
            costs = ref['costs'][name]
            row = rows[name] = replay(
                prior['start'],
                prior['end'],
                costs['slipBpPerSide'],
                costs['extraDelayMinutes'] // 5,
                costs['commissionUsdPerOrder'],
            )
            check_match(period, row, prior)
            row['matched'] = True
            print(
                period, name, 'matched', row['stats']['total'], row['targets']['rolling']['met'], flush=True
            )
    span = ref['both']['full']['base']
    failure = summary['failureTest'] = replay(span['start'], span['end'], 25, 1, 0)
    assert failure['stats']['pauses'] > 0 and failure['stats']['probes'] > 0
    print('failureTest', failure['stats'], failure['trial'])
    return summary


if __name__ == '__main__':
    (HERE / 'recovery6.json').write_text(
        json.dumps(study(), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
