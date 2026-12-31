"""Auditable subset of post-selection experiments, same local data, one account per test."""

from engine import ROOT, WARM, metrics
from experiments.release9 import save
from experiments.recovery6 import path_hash
from backtests import _cagr, _coverage
from long_history import panel
from opening_flow import FlowSettings, RelativeFlow, RangeFlow, DEFAULT


def simulate(tape, cls=RangeFlow, first=WARM, last=None, symbols=DEFAULT, params=None, **settings):
    cfg = FlowSettings(**dict({'short': True, 'delay': 1, 'symbols': symbols}, **settings))
    e = cls(tape, cfg, first, last)
    e.quotes = False
    for name, v in (params or {}).items():
        assert hasattr(e, name)
        setattr(e, name, v)
    e.run()
    stats = metrics(e)
    start, end = stats['start'], stats['end']
    assert e.done and not e.position and not e.pending and len(e.daily) == e.end - first
    stats.update(cagr=_cagr(stats['total'], start, end, _coverage(tape, start, end)),
                 pauses=e.pauses, pathSha256=path_hash(e.trades))
    print(start, end, cls.__name__, params, settings, symbols, *(round(stats[k], 4)
          for k in ('cagr', 'mdd', 'sharpe', 'trades', 'pauses')), flush=True)
    return stats


def study():
    tape = panel()
    split = tape.days.index('2021-10-01')
    cases = {'full': {}, 'earlier': {'last': split}, 'recent': {'first': split}}
    report = dict(history=tape.fingerprint, selectedUsingHistory=True, periods={}, checks={})
    for key, interval in cases.items():
        group = report['periods'][key] = {}
        group['selected'] = simulate(tape, **interval)
        group['lateCost'] = simulate(tape, **interval, delay=2, slip=6, commission=1)
        group['previous'] = simulate(tape, RelativeFlow, **interval)
    for k, params in {
        'noRange': {'first_range': 0}, 'range0.8': {'first_range': .008},
        'range1.0': {'first_range': .01}, 'range1.1': {'first_range': .011},
        'noPullback': {'max_pullback': 1}, 'pullback0.4': {'max_pullback': .004},
        'pullback0.6': {'max_pullback': .006}, 'noQuarter': {'quarter': 1},
        'oldBrake': {'brake': .08, 'quarter': 1},
    }.items():
        report['checks'][k] = simulate(tape, params=params)
    for omit in DEFAULT:
        report['checks']['without' + omit] = simulate(tape, symbols=tuple(s for s in DEFAULT if s != omit))
    report['checks']['longOnly'] = simulate(tape, short=False)
    save(ROOT / 'experiments/robustness9.json', report)


if __name__ == '__main__':
    study()
