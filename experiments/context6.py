"""Screen additional context, then freeze exactly one challenger before cross-era checks.

The same return is never used to compute both a 10:00 signal and its outcome.
Only the six original single stocks can enter the execution simulator.
"""

import argparse
import csv
from hashlib import sha256, md5
import json
from pathlib import Path

import numpy as np
import pandas as pd

from engine import ROOT
from experiments import breadth6, risk6
from data.recent_source.expand import MANIFEST_SHA256

INPUTS = ('SPY', 'QQQ')
RULES = {
    'broad': 'Require SPY and QQQ to agree with the 30-minute move.',
    'relativeNasdaq': 'Require a directional excess return over QQQ.',
    'residual': 'Require a directional excess return over both SPY and QQQ.',
    'marketVolume': 'Require SPY or QQQ volume above the previous 20 opening sessions.',
    'overnight': 'Require the equity to retain its direction versus the last session close.',
    'marketDay': 'Require SPY or QQQ agreement measured from their previous session close.',
    'typicalGap': 'Exclude gaps greater than the past 20-session mean intraday range.',
    'rangeExpansion': 'Require current opening range above its previous 20-session mean.',
}
SECTIONS = ('development', 'validation', 'devStress', 'stress')


def indices(folder, dates):
    manifest = (folder / 'MANIFEST_1m.csv').read_bytes()
    assert sha256(manifest).hexdigest() == MANIFEST_SHA256
    table = {r['id']: r for r in csv.DictReader(manifest.decode().splitlines())}
    first = (
        pd.to_datetime(dates).tz_localize('America/New_York') + pd.Timedelta(hours=9, minutes=30)
    ).tz_convert('UTC')
    end = first[-1] + pd.Timedelta(hours=6, minutes=30)
    panel = []
    hashes = {}
    for s in INPUTS:
        file = folder / (s + '.parquet')
        if not file.exists():
            file = folder / table[s]['file']
        raw = file.read_bytes()
        if md5(raw, usedforsecurity=False).hexdigest() != table[s]['md5']:
            raise ValueError(s)
        hashes[s] = sha256(raw).hexdigest()
        f = pd.read_parquet(
            file,
            columns=['ts', 'open', 'close', 'volume', 'session'],
            filters=[('ts', '>=', first[0]), ('ts', '<', end)],
        )
        f = f.loc[f.session == 'rth'].set_index('ts')
        if f.index.has_duplicates or not f.index.is_monotonic_increasing:
            raise ValueError(s)
        times = pd.DatetimeIndex([day + pd.Timedelta(minutes=m) for day in first for m in range(30)])
        volume = f.volume.reindex(times).to_numpy().reshape(len(first), 30)
        # Today's closing price is used only as tomorrow's lagged variable.
        values = np.column_stack(
            [
                f.open.reindex(first),
                f.close.reindex(first + pd.Timedelta(minutes=29)),
                volume.sum(1),
                f.close.reindex(first + pd.Timedelta(minutes=389)),
            ]
        )
        # Missing minutes disqualify the affected current and lagged volume factors.
        # Independent open/close inputs use their own exact timestamps.
        hashes[s + '_missing_minutes'] = int(np.isnan(volume).sum())
        if not np.isfinite(values[:, [0, 1, 3]]).all() or np.nanmin(values) <= 0 or np.nanmin(volume) <= 0:
            raise ValueError(s + ' incomplete market references')
        panel.append(values)
    return np.stack(panel, axis=1), hashes


def prior(x):
    return np.lib.stride_tricks.sliding_window_view(x[:-1], 20, axis=0).mean(-1)


def scores(bars, indices):
    begin = bars[:, :, :6]
    opens = begin[20:, :, 0, 0]
    close = begin[20:, :, -1, 3]
    direction = np.sign(close - opens)
    move = close / opens - 1
    baseline = breadth6.signals(begin[20:], prior(begin[:, :, :, 4].sum(2)))['baseline']
    mkt = indices[20:, :, 1] / indices[20:, :, 0] - 1
    yesterday = bars[19:-1, :, -1, 3]
    compared = direction[:, :, None] * (move[:, :, None] - mkt[:, None, :])
    intensity = indices[20:, :, 2] / prior(indices[:, :, 2])
    market_day = indices[20:, :, 1] / indices[19:-1, :, 3] - 1
    typical = prior((bars[:, :, :, 1].max(2) - bars[:, :, :, 2].min(2)) / bars[:, :, 0, 0])
    ranges = (begin[:, :, :, 1].max(2) - begin[:, :, :, 2].min(2)) / begin[:, :, 0, 0]
    keep = {
        'broad': (direction[:, :, None] * mkt[:, None, :] > 0).all(2),
        'relativeNasdaq': compared[:, :, 1] > 0,
        'residual': (compared > 0).all(2),
        'marketVolume': np.isfinite(intensity).all(1, keepdims=True)
        & (intensity.max(1, keepdims=True) > 1),
        'overnight': direction * (close - yesterday) > 0,
        'marketDay': (direction[:, :, None] * market_day[:, None, :] > 0).any(2),
        'typicalGap': np.abs(opens / yesterday - 1) <= typical,
        'rangeExpansion': ranges[20:] > prior(ranges),
    }
    assert list(keep) == list(RULES)
    return {name: baseline * mask for name, mask in keep.items()}


def screen(folder):
    labels, series = [], []
    for s in breadth6.SYMBOLS:
        df = pd.read_csv(ROOT / 'data/market' / (s + '.csv'), nrows=1015 * 78)
        days = df.timestamp.str[:10].tolist()[::78]
        if not labels:
            labels = days
        assert days == labels and days[-1] == '2025-09-30'
        series.append(df.iloc[:, 1:].to_numpy().reshape(1015, 78, 5))
    bars = np.stack(series, axis=1)
    market, hashes = indices(folder, labels)
    features = scores(bars, market)
    truncated = scores(bars[:517], market[:517])
    altered = bars.copy()
    altered[-1, :, 6:] = 1
    checks = market.copy()
    checks[-1, :, -1] = 1
    after = scores(altered, checks)
    for name, x in features.items():
        np.testing.assert_array_equal(x[:497], truncated[name])
        np.testing.assert_array_equal(x, after[name])
    table = {k: breadth6.evaluate(labels[20:], bars[20:], v) for k, v in features.items()}
    return dict(inputs=hashes, rules=RULES, results=table)


def qualify(stat, original):
    failed = []
    for k in SECTIONS:
        a, b = stat[k], original[k]
        if min(a['first'], a['second']) <= 0 or a['count'] < 75 or a['mdd'] >= 0.06:
            failed.append(k + '.consistency')
        if k in ('development', 'devStress'):
            if a['sharpe'] < b['sharpe'] - 0.10:
                failed.append(k + '.sharpe')
        else:
            if a['sharpe'] < b['sharpe'] + (0.10 if k == 'validation' else 0):
                failed.append(k + '.sharpe')
            if a['rate'] < b['rate']:
                failed.append(k + '.14day')
            if a['mdd'] > b['mdd']:
                failed.append(k + '.mdd')
            if a['net'] < 0.9 * b['net']:
                failed.append(k + '.net')
    return failed


def study(folder):
    contexts = screen(folder)
    reference = json.loads((ROOT / 'experiments/locked5.json').read_text())['selected']
    rows = {}
    for table in (contexts['results'], breadth6.study()['results'], risk6.study()['results']):
        for name, item in table.items():
            if name == 'baseline':
                continue
            rows[name] = {k: item[k] for k in SECTIONS}
            rows[name]['failed'] = qualify(item, reference)
            rows[name]['score'] = (item['validation']['sharpe'] * 2 + item['stress']['sharpe']) / 3
    order = sorted(
        [name for name, row in rows.items() if not row['failed']], key=lambda k: -rows[k]['score']
    )
    return dict(
        end='2025-09-30',
        inputs=contexts['inputs'],
        marketRules=RULES,
        symbols=breadth6.SYMBOLS,
        candidates=rows,
        eligible=order,
        selected=order[0] if order else 'baseline',
        finalChecks=[
            'Full net return positive and higher Sharpe with no deeper drawdown',
            'Last year positive net and no higher drawdown',
            'Earlier era separately reported without re-selection',
        ],
        liveApproved=False,
    )


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    audit = study(args.source)
    args.output.write_text(json.dumps(audit, indent=2, allow_nan=False) + '\n')
    for name, row in audit['candidates'].items():
        print(name, *(round(row[k]['sharpe'], 3) for k in SECTIONS), len(row['failed']))
    print('Eligible', audit['eligible'], 'selected', audit['selected'])
