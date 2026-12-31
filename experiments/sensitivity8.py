"""Exact follow-up comparisons after exploratory screening on the same five years.

Each row starts afresh. The public paper strategy is never mutated. The alternate
rules below are research-only and unavailable through the HTTP API.
"""

from pathlib import Path
from math import inf

from engine import WARM, metrics
from experiments.release7 import COSTS
from experiments.release8 import save
from experiments.recovery6 import path_hash
import opening_flow as flow


class VolumeFirst(flow.RelativeFlow):
    rank = flow.FixedOpeningFlow.rank


class OldBudget(flow.RelativeFlow):
    sizing = staticmethod(flow.risk_factor)


class NoDiscount(flow.RelativeFlow):
    def adjustment(self, symbol, refs):
        return {**super().adjustment(symbol, refs), 'extensionFactor': 1.0}


class LeaderOnly(flow.RelativeFlow):
    def observations(self, refs):
        state = super().observations(refs)
        highest = max(state[s]['rv'] for s in self.universe)
        for s in self.universe:
            if state[s]['rv'] < highest:
                state[s]['direction'] = 0
        return state


def versions():
    yield 'v7', flow.FusionFlow, {}
    yield 'v8', flow.RelativeFlow, {}
    yield 'noRelativePriority', VolumeFirst, {}
    yield 'leaderOnly', LeaderOnly, {}
    yield 'v7Budget', OldBudget, {}
    yield 'noBandDiscount', NoDiscount, {}
    yield 'noPeerMean', flow.RelativeFlow, dict(peer_mean=inf)
    yield 'noPeerMax', flow.RelativeFlow, dict(peer_max=inf)
    yield 'noPeerFilter', flow.RelativeFlow, dict(peer_mean=inf, peer_max=inf)
    yield 'noShortDispersion', flow.RelativeFlow, dict(short_dispersion=0)
    yield 'noShortDispersion3pct', flow.RelativeFlow, dict(short_dispersion=0, target_rate=0.03)
    yield 'v7VolumeThresholds', flow.RelativeFlow, dict(long_volume=1.25)
    yield 'v7Target', flow.RelativeFlow, dict(target_rate=0.025)
    for attr, values in [
        ('long_volume', [1.1, 1.2]),
        ('short_volume', [1.2, 1.3]),
        ('short_dispersion', [0.004, 0.0045, 0.0055, 0.006]),
        ('peer_mean', [1.2, 1.3]),
        ('peer_max', [1.9, 2.1]),
        ('target_rate', [0.03, 0.04, 0.06]),
    ]:
        for value in values:
            yield f'{attr}={value}', flow.RelativeFlow, {attr: value}


def replay(tape, cls=flow.RelativeFlow, overrides=None, symbols=flow.DEFAULT, **config):
    setup = dict(short=True, delay=1, symbols=symbols)
    setup.update(config)
    cfg = flow.FlowSettings(**setup)
    engine = cls(tape, cfg, WARM)
    engine.quotes = False
    for name, value in (overrides or {}).items():
        assert hasattr(engine, name)
        setattr(engine, name, value)
    engine.run()
    assert engine.done and not engine.position and not engine.pending and len(engine.daily) == 1244
    m = metrics(engine)
    return dict(
        cagr=(1 + m['total']) ** 0.2 - 1,
        mdd=m['mdd'],
        sharpe=m['sharpe'],
        trades=m['trades'],
        pauses=engine.pauses,
        pathSha256=path_hash(engine.trades),
    )


def study():
    full = flow.panel()
    assert full.fingerprint == flow.SNAPSHOT
    tape = flow.OpeningPanel({s: full.data[s] for s in flow.DEFAULT})
    assert tape.days == full.days
    results = dict(data=flow.SNAPSHOT, model=flow.RELATIVE, selection=True, variants={}, scenarios={})
    for key, cls, overrides in versions():
        cases = results['variants'][key] = {}
        for cost, (slip, delay, commission) in COSTS.items():
            cases[cost] = replay(tape, cls, overrides, slip=slip, delay=delay, commission=commission)
        print(key, *(f"{r['cagr']:.2%}/{r['mdd']:.2%}" for r in cases.values()), flush=True)
    other = dict(
        longOnly={'short': False},
        expanded={'symbols': full.symbols},
        oneMoreBar={'delay': 2},
        tripleSlippage={'slip': 9},
        highBorrow={'borrow': 25},
        lowerRisk={'risk': 0.8},
    )
    for s in flow.DEFAULT:
        other['omit_' + s] = dict(symbols=tuple(x for x in flow.DEFAULT if x != s))
    for key, cfg in other.items():
        result = replay(full if key == 'expanded' else tape, **cfg)
        results['scenarios'][key] = dict(config=cfg, **result)
        print(key, f"{result['cagr']:.2%}/{result['mdd']:.2%}", flush=True)
    return results


if __name__ == '__main__':
    save(Path(__file__).with_suffix('.json'), study())
