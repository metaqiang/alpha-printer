"""Offline, cutoff-bounded comparison with the locked opening-flow rule.

TZ=UTC0 /opt/anaconda3/bin/python -B -m experiments.horizons --output /tmp/ap5horizons.json

At 10:00, 10:30 or 11:30 ET, use only the first complete 30, 60 or 120
minute candle's open, close and TOTAL volume. Require >=1.25x mean volume
over the same interval on the previous 20 sessions. Go with the candle
direction, optionally requiring alignment or disagreement with the trailing
5/20-session close-to-close return as of yesterday. Select the strongest
volume ratio (then alphabetical symbol). No retry, no overnight holdings.
Only the locked reference uses individual five-minute closes for its signal.
Execution and risk marking still use the common five-minute engine.

The fixed six-stock pool is the only promotion test. All 13 stocks serve
as an unranked sensitivity check. Thresholds are practical materiality gates,
not statistical significance tests. No changes to the production model.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from experiments.screen5 import CODES, END, SPLIT, execute, grade, history, run

BASE = Path(__file__).resolve().parents[1]
HORIZONS = (30, 60, 120)
FILTERS = (0, 5, -5, 20, -20)
GATES = dict(net=0.01, sharpe=0.15, rate=0.01, score=0.02)
VOLUME_RATIO = 1.25
SESSIONS = 20


def prefix(root, days):
    """history() intentionally drops the first 20 sessions. Restore only those."""
    raw = []
    warm = None
    for symbol in CODES:
        frame = pd.read_csv(root / (symbol + '.csv'), nrows=SESSIONS * 78)
        dates = frame.timestamp.str[:10].to_numpy().reshape(SESSIONS, 78)
        if warm is None:
            warm = dates[:, 0]
        assert np.all(dates == warm[:, None])
        assert all(a < b for a, b in zip(warm, list(warm[1:]) + [days[0]]))
        raw.append(frame.iloc[:, 1:].to_numpy().reshape(SESSIONS, 78, 5))
    return np.stack(raw, axis=1)


def daily_filter(closes, lag):
    """Never use today's close. No trade until both lagged closes exist."""
    prior = np.arange(SESSIONS, len(closes)) - 1
    valid = prior >= lag
    momentum = np.zeros((len(prior), closes.shape[1]))
    yesterday = prior[valid]
    momentum[valid] = np.sign(closes[yesterday] - closes[yesterday - lag])
    return momentum


def screens(bars, minutes, locked=False):
    n = minutes // 5
    # The last sliding window includes today and is deliberately omitted.
    volume = bars[:, :, :n, 4].sum(axis=2)
    past = np.lib.stride_tricks.sliding_window_view(volume[:-1], SESSIONS, axis=0).mean(axis=-1)
    rv = volume[SESSIONS:] / past
    current = bars[SESSIONS:, :, :n]
    close = current[:, :, -1, 3]
    side = np.sign(close - current[:, :, 0, 0])
    eligible = rv >= VOLUME_RATIO
    if locked:
        assert minutes == 30
        weighted = (current[:, :, :, 3] * current[:, :, :, 4]).sum(axis=2) / volume[SESSIONS:]
        eligible &= side * (close - weighted) > 0
    return np.where(eligible, side * rv, 0.0)


def evaluate(days, bars, symbols, signed, minutes, lag):
    selected = [CODES.index(s) for s in sorted(symbols)]
    index = minutes // 5 - 1
    chosen = np.take(selected, np.abs(signed[:, selected]).argmax(axis=1))
    record = dict(minutes=minutes, lag=lag, step=index, symbols=sorted(symbols))
    for slip, dev, val in ((3, 'development', 'validation'), (6, 'devStress', 'stress')):
        orders = [
            execute(bars[k, j], np.sign(signed[k, j]), index, slip, delay=1) if signed[k, j] else None
            for k, j in enumerate(chosen)
        ]
        record[dev] = run(days, orders, slip, 0, SPLIT)
        record[val] = run(days, orders, slip, SPLIT, len(days))
    record['score'] = (2 * grade(record['validation']) + grade(record['stress'])) / 3
    return record


def verify_reference(actual, locked):
    for field in ('development', 'devStress', 'validation', 'stress'):
        for metric, value in locked[field].items():
            if not np.isclose(actual[field][metric], value, rtol=0, atol=1e-10):
                raise ValueError(
                    f'Locked reference mismatch {field}.{metric}: {actual[field][metric]} vs {value}'
                )
    assert np.isclose(locked['score'], actual['score'], rtol=0, atol=1e-10)


def assess(row, benchmark):
    sections = ('development', 'devStress', 'validation', 'stress')
    failures = []
    for label in sections:
        data = row[label]
        if min(data['first'], data['second']) <= 0:
            failures.append(label + '.halves')
        if data['mdd'] >= 0.06:
            failures.append(label + '.halt')
    for label in ('validation', 'stress'):
        if row[label]['count'] < 75:
            failures.append(label + '.count')
        if row[label]['mdd'] > benchmark[label]['mdd']:
            failures.append(label + '.drawdown')
    diff = {k: row['validation'][k] - benchmark['validation'][k] for k in ('net', 'sharpe', 'rate')}
    diff['score'] = row['score'] - benchmark['score']
    failures.extend(k for k, limit in GATES.items() if diff[k] < limit)
    row.update(improvement=diff, failed=failures, eligible=not failures)


def study(root):
    frozen = json.loads((BASE / 'experiments' / 'locked5.json').read_text())
    locked = frozen['selected']
    assert frozen['selectionEnd'] == END == '2025-09-30'
    assert frozen['delay'] == 1 and frozen['stop'] == 0.015 and frozen['target'] == 0.025
    assert locked['short'] and locked['threshold'] == VOLUME_RATIO and locked['step'] == 5
    days, prices = history(root)
    assert days[-1] == END and len(days) == 995 and max(days) == END
    bars = np.concatenate([prefix(root, days), prices])
    symbols = locked['symbols']
    baseline = evaluate(days, prices, symbols, screens(bars, 30, locked=True), 30, 0)
    verify_reference(baseline, locked)
    close = bars[:, :, -1, 3]
    trend = {lag: daily_filter(close, lag) for lag in (5, 20)}
    comparisons = []
    for minutes in HORIZONS:
        opening = screens(bars, minutes)
        for lag in FILTERS:
            signed = opening
            if lag:
                signed = np.where(opening * trend[abs(lag)] * np.sign(lag) > 0, opening, 0.0)
            row = evaluate(days, prices, symbols, signed, minutes, lag)
            assess(row, baseline)
            row['all13Diagnostic'] = evaluate(days, prices, CODES, signed, minutes, lag)
            comparisons.append(row)
    comparisons.sort(key=lambda r: (-int(r['eligible']), -r['score']))
    return dict(
        development=[days[0], days[SPLIT - 1]],
        validation=[days[SPLIT], days[-1]],
        rules=__doc__,
        practicalThresholds=GATES,
        lagConvention='positive = trend, negative = countertrend',
        requirements='All four period/cost pairs must profit in each half without a halt. Validation at each cost requires >=75 trades and no higher drawdown than baseline.',
        baseline=baseline,
        comparisons=comparisons,
        eligibleCount=sum(row['eligible'] for row in comparisons),
        liveApproved=False,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='Compare complete opening candles before the locked cutoff.'
    )
    parser.add_argument('--output', type=Path, default=Path('/tmp/ap5horizons.json'))
    args = parser.parse_args()
    summary = study(BASE / 'data' / 'market')
    args.output.write_text(json.dumps(summary, indent=2, allow_nan=False) + '\n')
    print('minutes lag validation_net sharpe 14d_rate drawdown stress_net score failures')
    for r in [summary['baseline'], *summary['comparisons']]:
        v = r['validation']
        print(
            r['minutes'],
            r['lag'],
            *(
                round(x, 5)
                for x in (v['net'], v['sharpe'], v['rate'], v['mdd'], r['stress']['net'], r['score'])
            ),
            ','.join(r.get('failed', ['reference'])),
        )
    print('Eligible candidates', summary['eligibleCount'])
