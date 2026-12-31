"""Replay the selected paper rule and its predecessor on the identical five years.

The whole snapshot was used for selection, including its final year. The optional
minute check holds orders fixed, and never changes the strategy or the account.
"""

import argparse
from collections import Counter
import json
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

import backtests
from experiments.minute_audit8 import audit
from experiments.recovery6 import path_hash
from experiments.release7 import COSTS, export
import opening_flow as flow

HERE = Path(__file__).resolve().parent


def summary(row):
    trades = row['trades']
    assert all(t['opened'][:10] == t['exited'][:10] for t in trades)
    assert all(
        t['riskBudget'] <= day['openNav'] * 0.009 + 1e-8
        for day, t in zip((d for d in row['days'] if d['trades']), trades, strict=True)
    )
    return dict(
        **{k: row[k] for k in ('stats', 'config', 'years', 'targets', 'sides', 'symbols')},
        pathSha256=path_hash(trades),
        weekly={k: row['weekly'][k] for k in ('count', 'positive', 'flat', 'rate', 'worst')},
        rate30=row['month']['rate'],
        signals=len(row['signals']),
        rejections=len(row['rejections']),
        exits=dict(Counter(t['reason'] for t in trades)),
        discounted=sum(t['extensionFactor'] < 1 for t in trades),
        priority=sum(t['relativePriority'] for t in trades),
        maxExposure=max(
            t['entry'] * t['qty'] / d['openNav']
            for d, t in zip((d for d in row['days'] if d['trades']), trades, strict=True)
        ),
    )


def compare_days(old, new):
    import numpy as np
    from experiments.uncertainty6 import BLOCK, SAMPLES, SEED, paired

    assert [d['day'] for d in old] == [d['day'] for d in new]
    x, y = [np.array([d['ret'] for d in rows]) for rows in (old, new)]
    result = paired(x, y)
    advantage = np.log1p(y) - np.log1p(x)
    retained = np.argsort(advantage)[:-10]
    return dict(
        deltaSharpe=result['delta'],
        ci95=result['ci95'],
        seed=SEED,
        block=BLOCK,
        samples=SAMPLES,
        caveat='固定策略配对重抽日收益，未校正样本内筛选或重算仓位。下项把新版最占优的十个交易日双方收益同时置零。',
        cagrWithoutBestTenDifferences=[float(np.prod(1 + r[retained]) ** 0.2 - 1) for r in (x, y)],
    )


def study(source=None):
    previous = json.loads((HERE / 'release7.json').read_text())
    assert flow.panel().fingerprint == previous['data'] == flow.SNAPSHOT
    assert flow.RELATIVE == 'openingRelativeFlow'
    report = dict(
        model=flow.RELATIVE,
        name=flow.NAMES_BY_MODEL[flow.RELATIVE],
        data=flow.SNAPSHOT,
        liveApproved=False,
        selection='全部五年已参与反复筛选，末年单独起算只做诊断。',
        prior=previous['model'],
    )
    for period, interval in [('full', {}), ('lastYear', {'start': '2025-10-01'})]:
        group = report[period] = {}
        for case, (slip, delay, commission) in COSTS.items():
            config = dict(slip=slip, delay=delay, commission=commission)
            request = dict(key=flow.KEY, stress=False, config=config, **interval)
            row = backtests.replay_v8(request)
            assert row['model'] == flow.RELATIVE
            group[case] = summary(row)
            print(period, case, group[case]['stats'], flush=True)
            if period == 'full':
                old = backtests.replay_v7(request)
                ref = previous['full'][case]
                assert path_hash(old['trades']) == ref['pathSha256'] and old['stats'] == ref['stats']
                assert old['config'] == row['config']
                group[case]['paired'] = compare_days(old['days'], row['days'])
                assert row['stats']['cagr'] > old['stats']['cagr']
                assert row['stats']['mdd'] <= previous['full']['base']['stats']['mdd']
                if source and case == 'base':
                    minute = {}
                    for version, run in [('v7', old), ('v8', row)]:
                        item = minute[version] = audit(source, run['trades'])
                        assert item['originalMatched'] and isclose(
                            item['fiveMinute']['mdd'], run['stats']['mdd']
                        )
                    assert minute['v7']['sha256'] == minute['v8']['sha256']
                    save(HERE / 'minute_audit8.json', minute)
    return report


def save(path, report):
    path.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--source', type=Path, help='Local folder of authorized per-symbol minute parquet files'
    )
    result = study(parser.parse_args().source)
    annual = HERE.parent / 'Alpha-Printer-Annual-8.csv'
    with TemporaryDirectory() as tmp:
        candidate = Path(tmp) / annual.name
        export(result, candidate)
        if annual.exists():
            assert candidate.read_bytes() == annual.read_bytes(), 'Existing annual CSV differs'
        else:
            with annual.open('xb') as stream:
                stream.write(candidate.read_bytes())
    save(HERE / 'release8.json', result)
