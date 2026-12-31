"""One frozen extension, including adverse cost and the last research year."""

from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from backtests import annual_performance, _cagr, annual_targets, _calendar
from engine import WARM, metrics
from experiments.transfer6 import Fusion, CLEAN
from experiments.recovery6 import path_hash
from opening_flow import DEFAULT, FlowSettings, panel, SNAPSHOT
from strategies import weekly_stats

HERE = Path(__file__).parent


def confirm():
    raw = (HERE / 'transfer6.json').read_bytes()
    lock = json.loads(raw)
    assert lock['selected'] == 'unconfirmed'
    for name, digest in lock['prefixInputs'].items():
        assert sha256((HERE / f'{name}.json').read_bytes()).hexdigest() == digest
    control = json.loads((HERE / 'recovery6.json').read_text())
    t = panel()
    assert t.fingerprint == SNAPSHOT
    cut = t.days.index('2025-10-01')
    assert lock['trainingEnd'] == t.days[cut - 1]
    report = dict(
        selected=lock['selected'], locked=sha256(raw).hexdigest(), data=t.fingerprint, liveApproved=False
    )
    for stage, a, b in [
        ('development', WARM, t.split),
        ('validation', t.split, cut),
        ('confirmation', cut, len(t.days)),
        ('full', WARM, len(t.days)),
    ]:
        group = report[stage] = {}
        for name, slip, delay, commission in [('base', 3, 1, 0), ('double', 6, 1, 0), ('adverse', 6, 2, 1)]:
            cfg = FlowSettings(short=True, symbols=DEFAULT, delay=delay, slip=slip, commission=commission)
            e = Fusion(t, cfg, a, b, lock['selected']).run()
            stats = metrics(e)
            start, end = stats['start'], stats['end']
            stats.update(cagr=_cagr(stats['total'], start, end, CLEAN), pauses=e.pauses, probes=e.probes)
            if stage in ('development', 'validation') and name != 'adverse':
                row = lock['variants'][lock['selected']][stage + str(slip)]
                for k in ('cagr', 'sharpe', 'mdd', 'trades'):
                    assert isclose(row[k], stats[k], abs_tol=1e-9), (k, stage, row[k], stats[k])
            nav = cfg.capital
            days = []
            for day in e.daily:
                days.append(dict(**day, openNav=nav))
                nav = day['nav']
            weekly = weekly_stats(_calendar(e.daily, start, end))
            years = annual_performance(e)
            targets = annual_targets(days, start, end, CLEAN)
            group[name] = dict(
                stats=stats, years=years, weekly=weekly, targets=targets, pathSha256=path_hash(e.trades)
            )
            print(
                stage,
                name,
                *(round(stats[k], 5) for k in ('cagr', 'mdd', 'sharpe')),
                round(weekly['rate'], 4),
                targets['calendar']['met'],
                flush=True,
            )
    result = report['full']['base']
    report['gates'] = dict(
        cagr=result['stats']['cagr'] >= 0.1,
        drawdown=result['stats']['mdd'] < 0.12,
        sharpe=result['stats']['sharpe'] > control['full']['base']['stats']['sharpe'],
        calendar=result['targets']['calendar']['met'] == 4,
        finalYear=report['confirmation']['base']['stats']['total']
        >= control['confirmation']['base']['stats']['total'],
        stress=report['full']['double']['stats']['cagr'] >= control['full']['double']['stats']['cagr'],
    )
    report['replace'] = all(report['gates'].values())
    return report


if __name__ == '__main__':
    audit = confirm()
    Path(__file__).with_suffix('.json').write_text(json.dumps(audit, indent=2, allow_nan=False) + '\n')
    print(audit['gates'], audit['replace'])
