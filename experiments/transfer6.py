"""Normalize exploratory public-strategy adaptations. Use only the first 995 sessions.
The two combinations were designed after observing individual experiments.
"""

from hashlib import sha256
from pathlib import Path
from math import isclose, sqrt
import json
from engine import WARM, BARS, metrics, ROOT
from opening_flow import FlowSettings, DEFAULT, risk_factor
from experiments.noise6 import NoiseFlow
from experiments.risk6 import read_prefix
from experiments.orb6 import Breakout
from strategies import weekly_stats
from backtests import _cagr

HERE = Path(__file__).parent
PERIODS = {'development': ('2021-10-01', '2023-09-27'), 'validation': ('2023-09-28', '2025-09-30')}
COSTS = {'base': 3, 'double': 6}
CLEAN = {'excluded': [], 'unverified': []}


class Fusion(NoiseFlow):
    variant = 'orb5'

    def sizing(self, bars, rv):
        scale, vol = risk_factor(bars, rv)
        s = next(iter(self.seen))
        progress = self.progress[s]
        if progress <= 1:
            return scale, vol
        discount = max(0.5, 1 / progress)
        if self.mode == 'unconfirmed':
            # Retain all trades, but reduce size only if ORB5 disagrees.
            if Breakout.permits(self, s):
                return scale, vol
        elif self.mode == 'doubleShock':
            # Require both an abnormally large move AND an unusually noisy path.
            d = self.start + self.index // BARS
            hist = [self.tape.data[s][day][:6] for day in self.tape.days[d - WARM : d]]
            previous = sqrt(sum(risk_factor(day, 1)[1] ** 2 for day in hist) / WARM)
            discount = max(discount, min(1.0, previous / max(1e-9, vol)))
        else:
            raise ValueError(self.mode)
        return scale * discount, vol


def canonical(row, period):
    net = row.get('net', row.get('nett'))
    out = {k: row[k] for k in ['mdd', 'sharpe', 'trades', 'rate14', 'pauses']}
    return dict(net=net, cagr=_cagr(net, *PERIODS[period], CLEAN), **out)


def screen():
    names = ['orb6', 'closing6', 'learning6', 'noise6']
    files = {name: (HERE / f'{name}.json').read_bytes() for name in names}
    orb, close, learn, noise = [json.loads(files[n]) for n in names]
    tape = read_prefix(ROOT / 'data/market')
    assert tape.days[-1] == PERIODS['validation'][1]
    rows = {}
    for period, (start, end) in PERIODS.items():
        a, b = tape.days.index(start), tape.days.index(end) + 1
        for fee, slip in COSTS.items():
            key = period + str(slip)

            def add(name, row):
                mapped = canonical(row, period)
                if name == 'control' and key in rows.get(name, {}):
                    assert all(isclose(v, rows[name][key][k], abs_tol=1e-8) for k, v in mapped.items())
                rows.setdefault(name, {})[key] = mapped

            for name, v in noise[period].items():
                add(name, v[fee])
            for name, v in orb['results'].items():
                add(name, v[period][fee])
            for name, v in learn['methods'].items():
                add(name, v[key])
            phase = period if slip == 3 else ('stress' if period == 'validation' else 'devStress')
            for name, v in close['results'].items():
                add('late_' + name, v[phase])
            for mode in ('unconfirmed', 'doubleShock'):
                engine = Fusion(
                    tape, FlowSettings(symbols=DEFAULT, short=True, delay=1, slip=slip), a, b, mode
                ).run()
                m = metrics(engine)
                add(
                    mode,
                    dict(
                        **m, net=m['total'], pauses=engine.pauses, rate14=weekly_stats(engine.daily)['rate']
                    ),
                )
    baseline = rows.pop('control')
    eligible = []
    tests = {}
    for name, r in rows.items():
        reasons = []
        deltas = []
        for key, v in r.items():
            ref = baseline[key]
            delta = v['sharpe'] - ref['sharpe']
            deltas.append(delta)
            if v['mdd'] >= 0.12 or v['pauses'] or v['trades'] < 75:
                reasons.append(key + '.risk_sample')
            if v['cagr'] < (0.10 if key.endswith('3') else 0):
                reasons.append(key + '.return')
            if delta < (0.05 if key == 'validation3' else 0):
                reasons.append(key + '.sharpe')
            if key.startswith('validation'):
                if v['rate14'] < ref['rate14'] - 0.01:
                    reasons.append(key + '.14days')
                if v['mdd'] > ref['mdd']:
                    reasons.append(key + '.drawdown')
            if key == 'validation6' and v['net'] < ref['net']:
                reasons.append(key + '.cost')
        tests[name] = dict(failed=reasons, weakest_delta=min(deltas))
        if not reasons:
            eligible.append(name)
    eligible.sort(key=lambda n: (-tests[n]['weakest_delta'], n))
    return dict(
        trainingEnd=tape.days[-1],
        prefixInputs={k: sha256(v).hexdigest() for k, v in files.items()},
        exploratory=True,
        liveApproved=False,
        baseline=baseline,
        variants=rows,
        tests=tests,
        eligible=eligible,
        selected=eligible[0] if eligible else None,
        releaseChecks=[
            'Five-year CAGR >= 10%, drawdown < 12%, higher Sharpe and all full years >= 10%',
            'Last year net no lower than incumbent, full double-cost CAGR no lower',
        ],
    )


if __name__ == '__main__':
    out = screen()
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
    print(out['eligible'])
    for name, v in out['variants'].items():
        print(
            name,
            [(round(r['cagr'] * 100, 2), round(r['sharpe'], 3)) for r in v.values()],
            len(out['tests'][name]['failed']),
        )
