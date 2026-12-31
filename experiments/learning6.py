"""Predict a size discount from lagged risk or settled stock trades.

Inspired by Moreira & Muir, Volatility-Managed Portfolios (2017),
https://www.nber.org/papers/w22208 . This is a different intraday adaptation.
No future features, no full-sample normalization or randomized train/test split.
"""

from collections import deque
import json
from math import log, sqrt, floor, isclose
from pathlib import Path
import numpy as np
from engine import WARM, ROOT, metrics
from opening_flow import OpeningFlow, FlowSettings, DEFAULT
from experiments.risk6 import read_prefix
from backtests import _cagr
from strategies import weekly_stats

HERE = Path(__file__).parent
MODES = ('control', 'variance', 'shock', 'ridge', 'ridgeAndVariance')
CLEAN = {'excluded': [], 'unverified': []}


def inputs(history, prior, p):
    # Deliberately pass only six current bars per symbol plus settled sessions.
    assert all(len(x) == 6 for x in history.values()) and len(prior) == 20
    seq = history[p['symbol']]
    side = p['side']
    width = max(x[2] for x in seq) - min(x[3] for x in seq)
    first, last = seq[0][1], seq[-1][4]
    day = sqrt(sum(log(x[4] / x[1]) ** 2 for x in seq))
    move = log(last / first) * side
    high = max(x[2] for x in seq)
    low = min(x[3] for x in seq)
    gap = log(first / prior[-1][-1][4]) * side
    peer = [log(x[-1][4] / x[0][1]) * side for k, x in history.items() if k != p['symbol']]
    rv = p['rv']

    # Same-session price variation, including jumps from one close to the next.
    def variation(bars):
        path = [bars[0][1], *[x[4] for x in bars]]
        return sum(log(a / b) ** 2 for a, b in zip(path, path[1:]))

    variance = [variation(b) for b in prior]
    recent = sum(variance[-5:]) / 5
    normal = sum(variance) / 20
    ratio = sqrt(recent / max(normal, 1e-12))
    opening = sqrt(sum(variation(x[:6]) for x in prior) / 20)
    opening_shock = p['openingVolatility'] / max(opening, 1e-9)
    row = [
        side,
        log(rv / 1.5),
        move / 0.015 - 0.5,
        gap / 0.02,
        day / 0.015 - 1,
        side * (2 * last - high - low) / max(width, 1e-9),
        np.mean(peer) / 0.01,
        ratio - 1,
        opening_shock - 1,
        np.mean(np.sign(peer)),
    ]
    return np.clip(row, -2, 2), ratio, opening_shock


def forecast(previous, x):
    if len(previous) < 60:
        return 0.0
    a = np.array([r[1] for r in previous])
    y = np.array([r[2] for r in previous])
    avg = a.mean(axis=0)
    a -= avg
    # Strong fixed shrinkage: each prediction only uses previous closed labels.
    beta = np.linalg.solve(a.T @ a + 60 * np.eye(a.shape[1]), a.T @ (y - y.mean()))
    return float(y.mean() + (x - avg) @ beta)


class Sizer(OpeningFlow):
    quotes = False

    def _scan(self, i, refs):
        if i != 5:
            return
        super()._scan(i, refs)
        if not self.pending:
            return
        p = self.pending
        d = self.start + self.index // 78
        dates = self.tape.days[d - WARM : d]
        assert self.day == self.tape.days[d] and dates[-1] < self.day
        prior = [self.tape.data[p['symbol']][k] for k in dates]
        x, ratio, shock = inputs(self.history, prior, p)
        if self.labels:
            assert self.labels[-1][0] < self.day
        edge = forecast(self.labels, x) if self.mode.startswith('ridge') else 0.0
        # A prediction can only cut size. It cannot flip direction or add leverage.
        risk = max(0.5, 1 / max(1, ratio))
        uncertainty = max(0.5, 1 + min(0, edge) / 0.01)
        scale = {
            'control': 1.0,
            'variance': risk,
            'shock': max(0.5, 1 / max(1, shock)),
            'ridge': uncertainty,
            'ridgeAndVariance': sqrt(risk * uncertainty),
        }[self.mode]
        self.features = x
        if scale < 1:
            self.reductions += 1
            p['qty'] = floor(p['qty'] * scale)
            p['riskBudget'] *= scale
            if p['qty'] < 1:
                self.pending = None
                self.cancel_trial()

    def _exit(self, quote, stamp, reason):
        super()._exit(quote, stamp, reason)
        trade = self.trades[-1]
        label = trade['pnl'] / (trade['qty'] * trade['entry'])
        self.labels.append((self.day, self.features, float(np.clip(label, -0.03, 0.03))))


def evaluate(tape, mode, slip):
    labels = deque(maxlen=252)
    results = {}
    for segment, left, right in [
        ('development', WARM, WARM + 497),
        ('validation', WARM + 497, len(tape.days)),
    ]:
        cfg = FlowSettings(short=True, symbols=DEFAULT, delay=1, slip=slip)
        e = Sizer(tape, cfg, left, right)
        e.mode = mode
        e.labels = labels
        e.reductions = 0
        initial = len(labels)
        e.run()
        m = metrics(e)
        results[segment] = dict(
            net=m['total'],
            cagr=_cagr(m['total'], m['start'], m['end'], CLEAN),
            mdd=m['mdd'],
            sharpe=m['sharpe'],
            trades=m['trades'],
            pauses=e.pauses,
            rate14=weekly_stats(e.daily)['rate'],
            reduced=e.reductions,
            priorLabels=initial,
        )
    return results


def study():
    tape = read_prefix(ROOT / 'data/market')
    rows = {}
    for mode in MODES:
        rows[mode] = {}
        for slip in (3, 6):
            stats = evaluate(tape, mode, slip)
            for segment, values in stats.items():
                rows[mode][segment + str(slip)] = values
                if mode == 'control':
                    frozen = json.loads((HERE / 'recovery6.json').read_text())[segment][
                        'base' if slip == 3 else 'double'
                    ]
                    for field in ('cagr', 'mdd', 'sharpe', 'trades'):
                        assert isclose(values[field], frozen['stats'][field], abs_tol=1e-9)
        print(mode, [(round(row['cagr'] * 100, 2), round(row['sharpe'], 3)) for row in rows[mode].values()])
    return dict(end=tape.days[-1], symbols=DEFAULT, methods=rows, liveApproved=False)


if __name__ == '__main__':
    Path(__file__).with_suffix('.json').write_text(json.dumps(study(), indent=2, allow_nan=False) + '\n')
