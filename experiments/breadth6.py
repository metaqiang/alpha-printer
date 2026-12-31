"""Opening-flow feature ablations. Reads only six names through 2025-09-30.

TZ=UTC0 python3 -B -m experiments.breadth6 --output /tmp/ap6breadth.json

Each rule changes one part of the fixed six-stock V5 opening signal. All
rankings use the first six completed bars only, with alphabetical tie-breaks.
No combinations, parameter searches, or historical confirmation runs.
"""

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from experiments import screen5 as base

ROOT = Path(__file__).resolve().parents[1]
SYMBOLS = tuple('AAPL AMD INTC MSFT NVDA TSLA'.split())
COLUMNS = ('development', 'devStress', 'validation', 'stress')
RULES = {
    'baseline': 'V5 locked opening-flow rule.',
    'breadth': 'At least half of the six stocks moved in the signal direction.',
    'relative': 'Beat the six-stock median return in the signal direction.',
    'rangeCap': 'Reject a high-low range exceeding twice the median percentage range.',
    'closeLocation': 'Close in the directional outer third of the 30-minute range.',
    'twoLegs': 'Both 15-minute legs moved in the intended direction.',
    'lastBar': 'No counter-move during the final five minutes.',
    'relativeRank': 'Weight relative volume by signed excess return scaled to percentage range.',
    'closeRank': 'Weight relative volume by directional close location in the opening range.',
}


def load(root):
    # screen5.history bounds the prices to the first 1015 sessions (including 20 warm-up).
    with patch.object(base, 'CODES', SYMBOLS):
        days, bars = base.history(root)
    warm = np.stack(
        [
            pd.read_csv(root / (symbol + '.csv'), nrows=20 * 78, usecols=['volume'])
            .volume.to_numpy()
            .reshape(20, 78)[:, :6]
            .sum(1)
            for symbol in SYMBOLS
        ],
        axis=1,
    )
    opening = np.concatenate((warm, bars[:, :, :6, 4].sum(axis=2)))
    lagged = np.lib.stride_tricks.sliding_window_view(opening[:-1], 20, axis=0).mean(-1)
    assert len(days) == 995 and days[-1] == base.END == '2025-09-30'
    assert np.all(lagged > 0)
    return days, bars, lagged


def signals(prefix, prior_volume):
    """Return signed ranking scores before orders. Input must physically stop at 10:00."""
    if prefix.shape[1:] != (len(SYMBOLS), 6, 5):
        raise ValueError('Only the synchronized opening half hour of the six stocks is accepted')
    o, h, l, c, v = np.moveaxis(prefix, -1, 0)
    first, last = o[:, :, 0], c[:, :, -1]
    high, low = h.max(axis=2), l.min(axis=2)
    spread = high - low
    width = spread / first
    volume = v.sum(axis=2)
    vwap = (c * v).sum(axis=2) / volume
    rv = volume / prior_volume
    returns = last / first - 1
    side = np.sign(last - first)
    valid = (rv >= 1.25) & ((last - vwap) * side > 0)
    original = np.where(valid, side * rv, 0.0)
    peers = (side[:, :, None] * side[:, None, :] > 0).sum(axis=2)
    excess = (returns - np.median(returns, axis=1, keepdims=True)) * side
    position = np.where(side > 0, last - low, high - last) / np.where(spread > 0, spread, 1.0)
    relative = np.clip(excess / np.where(width > 0, width, 1.0), -1.0, 1.0)
    middle = c[:, :, 2]
    return {
        'baseline': original,
        'breadth': original * (peers >= 3),
        'relative': original * (excess > 0),
        'rangeCap': original * (width <= 2 * np.median(width, axis=1, keepdims=True)),
        'closeLocation': original * (position >= 2 / 3),
        'twoLegs': original * ((middle - first) * side > 0) * ((last - middle) * side > 0),
        'lastBar': original * ((last - o[:, :, -1]) * side >= 0),
        'relativeRank': original * (1 + 0.5 * relative),
        'closeRank': original * (0.5 + position),
    }


def evaluate(days, bars, score):
    selected = np.abs(score).argmax(axis=1)
    result = {}
    for slip, dev, val in ((3, 'development', 'validation'), (6, 'devStress', 'stress')):
        orders = [
            base.execute(bars[i, j], np.sign(score[i, j]), 5, slip, delay=1) if score[i, j] else None
            for i, j in enumerate(selected)
        ]
        result[dev] = base.run(days, orders, slip, 0, base.SPLIT)
        result[val] = base.run(days, orders, slip, base.SPLIT, len(days))
    return result


def failures(result, ref):
    failed = []
    for label in COLUMNS:
        stats, prior = result[label], ref[label]
        if min(stats['first'], stats['second']) <= 0:
            failed.append(label + '.halves')
        if stats['count'] < 75:
            failed.append(label + '.count')
        if stats['mdd'] >= 0.06 or stats['mdd'] > prior['mdd'] + 0.005:
            failed.append(label + '.mdd')
        if label in ('development', 'devStress'):
            if stats['sharpe'] < prior['sharpe'] - 0.10:
                failed.append(label + '.sharpe')
        else:
            gain = stats['sharpe'] - prior['sharpe']
            if gain <= 0 or label == 'validation' and gain < 0.10:
                failed.append(label + '.sharpe')
            if stats['rate'] < prior['rate']:
                failed.append(label + '.rate')
    return failed


def study():
    target = json.loads((ROOT / 'experiments' / 'locked5.json').read_text())['selected']
    assert tuple(target['symbols']) == SYMBOLS
    days, bars, prior = load(ROOT / 'data' / 'market')
    scores = signals(bars[:, :, :6], prior)
    # Editing rows beyond a session cannot change its cross-sectional ranking.
    for name, shorter in signals(bars[: base.SPLIT, :, :6], prior[: base.SPLIT]).items():
        np.testing.assert_array_equal(scores[name][: base.SPLIT], shorter)
    rows = {name: evaluate(days, bars, score) for name, score in scores.items()}
    reference = rows['baseline']
    for label in COLUMNS:
        for key, expected in target[label].items():
            np.testing.assert_allclose(reference[label][key], expected, rtol=0, atol=1e-10)
    for name, row in rows.items():
        if name != 'baseline':
            row['failed'] = failures(row, reference)
            row['eligible'] = not row['failed']
    return dict(
        symbols=SYMBOLS,
        development=[days[0], days[base.SPLIT - 1]],
        validation=[days[base.SPLIT], days[-1]],
        rules=RULES,
        results=rows,
        eligible=[name for name, row in rows.items() if row.get('eligible')],
        liveApproved=False,
    )


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--output', type=Path, default=Path('/tmp/ap6breadth.json'))
    data = study()
    p.parse_args().output.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')
    print('Rule; Sharpe in dev/devStress/validation/stress; validation count/net/mdd/14d; failures')
    for name, row in data['results'].items():
        val = row['validation']
        print(
            name,
            *(round(row[key]['sharpe'], 4) for key in COLUMNS),
            val['count'],
            *(round(val[key], 5) for key in ('net', 'mdd', 'rate')),
            row.get('failed', [])
        )
