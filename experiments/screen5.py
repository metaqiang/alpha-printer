"""V5 shortlist. No data after 2025-09-30 enter discovery, ranking or risk sizing.
Run from project root with python -m experiments.screen5 --input <13 files dir>.
Only the offline research script depends on numpy / pandas.
"""

import argparse
from pathlib import Path
import json
import math
import numpy as np
import pandas as pd
from engine import charge, Settings, hit
from strategies import weekly_stats

END = '2025-09-30'
SPLIT = 497
# Each row describes the information set at the close, not the fill bar.
# 09:35 is a common anchor excluding the auction bar.
SIGNALS = [
    'drive30',
    'drive60',
    'bounce30',
    'bounce60',
    'dip',
    'fade',
    'launch',
    'turn',
    'continuation',
    'latefade',
    'recovery',
    'retest',
]
CODES = 'AAPL AMAT AMD AMZN AVGO INTC META MSFT MU NFLX NVDA QCOM TSLA'.split()


def history(root):
    source = {}
    dates = None
    for sym in CODES:
        # 20 warmup sessions + 995 development and validation sessions.
        f = pd.read_csv(root / (sym + '.csv'), nrows=1015 * 78).iloc[20 * 78 :]
        stamps = f.timestamp.str.slice(0, 10).to_numpy().reshape(-1, 78)
        if dates is None:
            dates = stamps[:, 0]
        assert np.all(stamps == dates[:, None])
        assert dates[0] == '2021-10-01' and dates[SPLIT] == '2023-09-28' and dates[-1] == END
        source[sym] = f.iloc[:, 1:].to_numpy().reshape(-1, 78, 5)
    return list(dates), np.stack(list(source.values()), axis=1)


def signals(b, kind):
    op, h, l, c, v = np.moveaxis(b, -1, 0)
    start = op[:, :, 1]

    def ret(i):
        return c[:, :, i] / start - 1

    def change(i, j):
        return c[:, :, i] / c[:, :, j] - 1

    if kind in ('drive30', 'drive60', 'bounce30', 'bounce60'):
        i = 5 if kind.endswith('30') else 11
        r = ret(i)
        move = 1 if kind.startswith('drive') else -1
        score = np.where((np.abs(r) >= 0.005) & (r * change(i, i - 1) * move > 0), move * r, 0.0)
    elif kind in ('dip', 'fade'):
        i = 11
        r = ret(8)
        pull = change(i, 8)
        score = np.where(
            (np.abs(r) >= 0.005) & (pull * r < 0) & (ret(i) * r > 0), r if kind == 'dip' else -r, 0.0
        )
    elif kind in ('launch', 'turn'):
        i = 11
        a, b = ret(5), change(11, 5)
        good = (a * b > 0) if kind == 'launch' else (a * b < 0)
        score = np.where(good & (np.abs(a) >= 0.005), np.sign(b) * np.minimum(np.abs(a), np.abs(b)), 0.0)
    elif kind in ('continuation', 'latefade'):
        i = 53
        a, b = ret(29), change(i, 29)
        score = np.where(a * b > 0, np.sign(b) * np.minimum(np.abs(a), np.abs(b)), 0.0)
        if kind == 'latefade':
            score *= -1
    elif kind in ('recovery', 'retest'):
        i = 29
        avg = (v[:, :, :i] * c[:, :, :i]).sum(-1) / v[:, :, :i].sum(-1)
        r = ret(i)
        x = c[:, :, i] / avg - 1
        score = np.where(
            ((x * r > 0) if kind == 'recovery' else (x * r < 0)) & (r * change(i, 23) > 0), r, 0.0
        )
    return i, score


def execute(day, side, i, slip, delay=1):
    px = day[i, 3]
    entry = i + 1 + delay
    price = day[entry, 0] * (1 + side * slip / 1e4)
    if side * (price - px * (1 + side * 0.005)) > 0:
        return None
    stop, target = price * (1 - side * 0.015), price * (1 + side * 0.025)
    marks = []
    for k in range(entry, 76):
        outcome = hit(side, stop, target, (None, *day[k]))
        if outcome:
            close = outcome[0]
            break
        marks.append(side * (day[k, 3] - price))
    else:
        close = day[76, 0]
    return px, price, close * (1 - side * slip / 1e4), side, marks


def run(days, orders, slip, a, z):
    cfg = Settings(slip=slip, short=True, delay=1)
    peak = nav = 50000.0
    dd = mdd = 0.0
    daily = []
    pnls = []
    cut = (a + z) // 2
    half = nav
    shorts = 0
    for j in range(a, z):
        if j == cut:
            half = nav
        prev = nav
        trade = orders[j]
        if trade and mdd < 0.06:
            px, op, exit, direction, marks = trade
            unit = (
                px
                * 1.005
                * (0.015 + 2 * slip / 10000 + 0.00003 + (0.0001388888888888889 if direction < 0 else 0))
                + 0.000195
            )
            scale = 0.5 if dd >= 0.04 else 1.0
            size = math.floor(min((nav * 0.002 * scale - 0.02) / unit, nav * 0.2 * scale / (px * 1.005)))
            if size:
                fee = charge(op * size, size, direction < 0, cfg) + (
                    op * size * 5 / 36000 if direction < 0 else 0
                )
                for mark in marks:
                    mtm = prev + mark * size - fee
                    peak = max(peak, mtm)
                    mdd = max(mdd, 1 - mtm / peak)
                pnl = direction * (exit - op) * size - fee - charge(exit * size, size, direction > 0, cfg)
                shorts += int(direction < 0)
                nav += pnl
                pnls.append(pnl)
                peak = max(peak, nav)
                dd = 1 - nav / peak
                mdd = max(mdd, dd)
        daily.append(dict(day=days[j], ret=nav / prev - 1))
    x = np.array([d['ret'] for d in daily])
    return dict(
        net=nav / 50000 - 1,
        count=len(pnls),
        shorts=shorts,
        mdd=mdd,
        sharpe=float(x.mean() / x.std(ddof=1) * math.sqrt(252)) if x.std() else 0,
        first=half / 50000 - 1,
        second=nav / half - 1,
        rate=weekly_stats(daily)['rate'],
        month=weekly_stats(daily, 30)['rate'],
    )


def grade(m):
    return (
        0.45 * m['rate']
        + 0.15 * m['month']
        + 0.25 * (0.5 + max(-3, min(3, m['sharpe'])) / 6)
        + 0.15 * max(0, 1 - m['mdd'] / 0.06)
    )


def research(root):
    days, bars = history(root)
    results = []
    for name in SIGNALS:
        i, signed = signals(bars, name)
        for short in (True, False):
            signal = signed if short else np.maximum(0, signed)
            # Development: rank each name by a penalized half-sample objective.
            # Exclude the confirmation period even from the intermediate order cache.
            by_name = {}
            for j, s in enumerate(CODES):
                dev = [
                    execute(bars[k, j], np.sign(score), i, 3) if score else None
                    for k, score in enumerate(signal[:SPLIT, j])
                ]
                m = run(days, dev, 3, 0, SPLIT)
                if m['count'] >= 35:
                    by_name[s] = grade(m) - 2 * abs(m['first'] - m['second'])
            stocks = sorted(by_name, key=lambda s: -by_name[s])[:4]
            if len(stocks) != 4:
                continue
            idx = [CODES.index(s) for s in sorted(stocks)]
            picks = [max(idx, key=lambda j: (abs(row[j]), CODES[j])) for row in signal]

            def trades(slip):
                return [
                    execute(bars[k, j], np.sign(signal[k, j]), i, slip) if signal[k, j] else None
                    for k, j in enumerate(picks)
                ]

            order = trades(3)
            dev = run(days, order, 3, 0, SPLIT)
            val = run(days, order, 3, SPLIT, len(days))
            stress = run(days, trades(6), 6, SPLIT, len(days))
            ok = val['count'] >= 75 and val['net'] > 0 and val['mdd'] < 0.06
            tier = (
                int(ok)
                + int(ok and stress['net'] > 0 and stress['mdd'] < 0.06)
                + int(
                    ok
                    and stress['net'] > 0
                    and stress['mdd'] < 0.06
                    and min(val['first'], val['second']) > 0
                )
            )
            results.append(
                dict(
                    rule=name,
                    step=i,
                    short=short,
                    symbols=sorted(stocks),
                    development=dev,
                    validation=val,
                    stress=stress,
                    tier=tier,
                    score=(2 * grade(val) + grade(stress)) / 3,
                )
            )
    return sorted(results, key=lambda r: (-r['tier'], -r['score']))


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--input', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    results = research(args.input)
    args.output.write_text(json.dumps(results, indent=2, allow_nan=False) + '\n')
    for x in results:
        m = x['validation']
        print(
            x['tier'],
            x['rule'],
            int(x['short']),
            ','.join(x['symbols']),
            *[
                round(u, 3)
                for u in [
                    x['development']['net'],
                    m['net'],
                    m['rate'],
                    m['month'],
                    m['sharpe'],
                    m['mdd'],
                    x['stress']['net'],
                ]
            ]
        )
