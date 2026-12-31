"""Verify the paper release against the frozen six-stock study; no model search."""

import json
from hashlib import sha256
from pathlib import Path
import csv
import backtests
import opening_flow as flow
from experiments.recovery6 import path_hash

HERE = Path(__file__).parent
COSTS = {'base': (3, 1, 0), 'double': (6, 1, 0), 'adverse': (6, 2, 1)}


def verify():
    frozen = (HERE / 'confirm_transfer6.json').read_bytes()
    old = json.loads(frozen)
    baseline = json.loads((HERE / 'recovery6.json').read_text())
    assert flow.panel().fingerprint == old['data'] == flow.SNAPSHOT
    assert old['selected'] == 'unconfirmed' and flow.FUSION == 'openingFlowFusion'
    report = dict(
        model=flow.FUSION,
        name=flow.NAMES_BY_MODEL[flow.FUSION],
        studySha256=sha256(frozen).hexdigest(),
        data=flow.SNAPSHOT,
        decision='近五年净年化、夏普与回撤共同改善。末年和更早时期仅作风险披露，不作模拟准入条件。',
        liveApproved=False,
    )
    for stage in ('full', 'confirmation', 'development', 'validation'):
        group = report[stage] = {}
        for case, (slip, delay, fee) in COSTS.items():
            prior = old[stage][case]
            st = prior['stats']
            req = dict(key=flow.KEY, stress=False)
            if case != 'base':
                req['config'] = dict(slip=slip, delay=delay, commission=fee)
            if stage != 'full':
                req.update(start=st['start'], end=st['end'])
            row = backtests.replay_v7(req)
            assert row['model'] == flow.FUSION
            assert path_hash(row['trades']) == prior['pathSha256']
            assert row['years'] == prior['years'] and row['targets'] == prior['targets']
            assert row['stats'] == st and row['weekly']['rate'] == prior['weekly']['rate']
            discounted = [t for t in row['trades'] if t['extensionFactor'] < 1]
            assert all(0.5 <= t['extensionFactor'] <= 1 for t in row['trades'])
            assert all(not t['openingConfirmed'] for t in discounted)
            counts = dict(
                discounted=len(discounted), confirmed=sum(t['openingConfirmed'] for t in row['trades'])
            )
            group[case] = dict(
                **prior, **counts, config=row['config'], sides=row['sides'], rate30=row['month']['rate']
            )
            if stage == 'full' and case == 'base':
                assert len(discounted) == 108
                print('Verified default', st, counts, flush=True)
            print(stage, case, 'matched', st['trades'], flush=True)
    stats = report['full']['base']['stats']
    ref = baseline['full']['base']['stats']
    assert stats['cagr'] > ref['cagr'] and stats['mdd'] < ref['mdd'] and stats['sharpe'] > ref['sharpe']
    return report


def export(report, path):
    columns = ['year', 'start', 'end', 'days', 'trades', 'total', 'pnl', 'mdd', 'sharpe']
    with path.open('x', encoding='utf-8-sig', newline='') as file:
        writer = csv.writer(file)
        writer.writerow(
            '策略,成本情景,年份,起始交易日,末交易日,交易日数,平仓笔数,净收益率,净盈亏USD,年内最大回撤,年化夏普'.split(
                ','
            )
        )
        for case, label in [
            ('base', '单边3bp 延迟5分钟'),
            ('double', '单边6bp 延迟5分钟'),
            ('adverse', '单边6bp 延迟10分钟 每单1美元'),
        ]:
            for year in report['full'][case]['years']:
                writer.writerow(
                    [report['name'], label]
                    + [
                        (
                            f'{year[k]:.4%}'
                            if k in ('total', 'mdd')
                            else (
                                f'{year[k]:.4f}'
                                if k == 'sharpe'
                                else round(year[k], 2) if k == 'pnl' else year[k]
                            )
                        )
                        for k in columns
                    ]
                )


if __name__ == '__main__':
    result = verify()
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
    target = HERE.parent / 'Alpha-Printer-Annual-7.csv'
    if not target.exists():
        export(result, target)
